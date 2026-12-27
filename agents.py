"""The CrowdTest swarm: scout -> director -> AI users (parallel, real browsers) -> analyst -> discussion -> checkers -> judge -> fix advisor -> comparer.

Plain code keeps users on the tested site, blocks payment and delete buttons,
confirms success from the page itself, and drops any issue without real evidence.
"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import openai
from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright
from pydantic import ValidationError

import access
import panel
from common import LEAVE, LOCKED, PAY, RISKY, UNTRUSTED, RunError, Strict, heading, host, journey, places
from coverage import CONTROL, Coverage, address, plain
from eyes import OBSERVE, VIEW, changes, describe, fresh, observe, picture, same_remark, settle

MIN_PEOPLE, MAX_PEOPLE = 3, 100
MAX_STEPS = 25
LOOK_AROUND = 5  # turns to try other things once a job in a whole-app test is over
EXPLORE = 8  # the same, for people sent to something nobody has tried
STUCK = 3  # steps that show a person nothing new before they move on
CHECK_TURNS = 10
MOST_CHECKS = 12  # problems repeated in a fresh browser; the most serious go first
BROWSERS_AT_ONCE = 20  # windows of one Chrome; more would only wait for the free AI limit
ANSWER_LIMIT = 75  # seconds for one answer; after that the model is asked again without long thinking
CALLS_PER_MINUTE = 36  # NVIDIA's free tier is reported to allow about 40
TEST_PASSWORD = "Test-Pass-1234"


def identity(name: str, stamp: str = "") -> str:
    """Made-up details. Each person has their own email, so sign-up forms do not reject the second one."""
    mail = re.sub(r"[^a-z0-9]", "", name.lower()) + (f".{stamp}" if stamp else "")
    return f"Name: {re.sub(r'[^A-Za-z]', '', name) or 'Alex'} Tester. Email: {mail}.tester@example.com. Phone: 07700 900123. Password: {TEST_PASSWORD}. Address: 1 Example Street, Testville."


CARD = re.compile(r"\b(card number|cvv|cvc|security code|expiry|iban|sort code|account number)\b|^cc-", re.I)
KEY_NAMES = {"down": "ArrowDown", "up": "ArrowUp", "left": "ArrowLeft", "right": "ArrowRight", "esc": "Escape", "return": "Enter", " ": "Space"}
KEYS = {"Tab", "Shift+Tab", "Enter", "Space", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"}


log = logging.getLogger("uvicorn.error")


class Persona(Strict):
    name: str
    description: str
    device: Literal["desktop", "mobile"]
    keyboard_only: bool


class Cast(Strict):
    users: list[Persona]


class Job(Strict):
    area: str
    task: str
    done_when: str


class Plan(Strict):
    jobs: list[Job]


class Action(Strict):
    do: Literal["click", "type", "select", "key", "scroll_down", "scroll_up", "back", "wait", "finished", "give_up"]
    target: int
    text: str


class Step(Strict):
    thought: str
    problem: str
    severity: Literal["none", "low", "medium", "high"]
    actions: list[Action]


class KeyAction(Action):
    do: Literal["tab_to", "key", "type", "wait", "finished", "give_up"]


class KeyStep(Step):
    actions: list[KeyAction]


class Reality(Strict):
    job: int
    why: str
    possible: bool


class Realities(Strict):
    jobs: list[Reality]


class Check(Strict):
    thought: str
    result: Literal["looking", "seen", "not_seen", "cannot_tell"]
    proof: str
    actions: list[Action]


class KeyCheck(Check):
    actions: list[KeyAction]


class Evidence(Strict):
    user: str
    step: int


class Issue(Strict):
    title: str
    severity: Literal["low", "medium", "high"]
    what_happened: str
    evidence: list[Evidence]


class Issues(Strict):
    issues: list[Issue]


class Fix(Strict):
    issue: int
    fix: str


class Fixes(Strict):
    fixes: list[Fix]


class Match(Strict):
    old: int
    new: int


class Matches(Strict):
    matches: list[Match]


class Groups(Strict):
    groups: list[list[int]]


DIRECTOR = UNTRUSTED + (
    "You cast different people to try a website. Given its first page and the goal, choose people likely to use it and likely to struggle "
    "in different ways: vary age, confidence, patience, budget, language level and motive. If the owner describes their customers, base most "
    "people on that. Put about half on mobile and mark the requested number as keyboard_only, on desktop. name: a different short first name "
    "for each. description: two sentences to 'you' covering their situation, patience, and what they care about or distrust."
)
PLANNER = UNTRUSTED + (
    "You plan a test of a whole web app. From the map of its screens, list the separate things people use it for, most important first, and write one "
    "realistic job for each. area: the feature, in two to four words. task: what the person wants to get done, in their words, with any made-up dates or amounts "
    "they need, but no name, email or password for them: they have their own. Do not name buttons or explain how. Between them the jobs must need every form and every button on the map that does something, including small "
    "ones such as exporting or requesting, and include finding, changing and checking information. If one figure appears on several screens, make one job "
    "about relying on it. done_when: how the person would know it truly worked. Never copy an answer, name or number from the map into it, because the map may be wrong. Never plan paying, deleting, logging out, changing a password or "
    "contacting real people. Use only features the map shows. A page that describes, sells or pictures a product is not the product: buttons there that switch example pictures or sample answers "
    "are illustrations, so never plan a job that needs the real feature behind them. For such a site, plan what a visitor truly does there: understand the offer, work out the price, compare, find an answer, use a calculator, get started."
)
REALIST = UNTRUSTED + (
    "You check a test plan before people spend time on it. For each numbered job, decide from the map alone whether a visitor could really finish it with the controls on the mapped screens. "
    "possible is false when the site only describes, advertises or pictures that feature, or shows it with fixed example data; when it needs an account and nobody is signed in, unless creating the account is the job; when it needs "
    "a file, payment, email or message the visitor does not have; or when no mapped control leads to it. why: one short sentence naming the control that makes it possible, or what is missing. Judge every job."
)
USER = UNTRUSTED + (
    "You are a person trying a website, not an assistant. Stay in character. You know only what is on screen now and what you remember. "
    "Each turn you get the text of the whole page, split into what is on screen and what is further up or down, the numbered controls on all of it, and usually a picture of the screen. You can use any numbered control "
    "straight away, wherever it is, so there is no need to scroll to find or read things; scroll only to look at a picture further down. The picture and the text show the same page: if they disagree, believe the picture, and never "
    "say something is missing while either one shows it. After each turn you are told exactly what your actions changed, including further down the page. If nothing changed, the same action will not help again. "
    "Labels such as 'pale text 1.6:1' are measured: text below about 3:1 is hard to read. "
    "Reply with: thought, one or two first-person sentences on what you expect or feel. problem: anything on this screen that confuses, "
    "blocks, misleads or worries you, said specifically with the words shown; empty if nothing new. Compare with earlier pages, for example "
    "changed prices, lost form entries or contradictions. Notice what is missing too: personal details requested without a reason, costs that "
    "appear late, choices you cannot undo, and at the end whether you know what happens next. Report each problem once. That something is further down, or not shown yet, is not a problem. Neither is where you are now or what you plan to do next; report only faults of the website. An example or picture of a product on a marketing page is not the product itself. severity: none if problem is empty; high if "
    "it blocks you or could make you leave. actions: 1 to 6 actions in order. click, type and select need a target number; type and select put the "
    "value in text. When something fails, do not repeat it unchanged: think about what the site might not like, such as the format, spaces "
    "or length of an entry, and try it differently, as a real person would. Notes like 'did not work' describe your own attempt, not the site. Use target 0 and empty text when not needed. key puts one of Tab, Shift+Tab, Enter, Space, Escape or an arrow key in text, and "
    "target is how many times to press it. You can fill several fields in one turn. scroll_down with a control's number brings that control into view. When something is loading, use wait with target as the number of seconds, up to 10. finished: the goal is clearly complete. give_up: this person "
    "would really leave. You cannot open emails or text messages, so if the site says it sent one, take that as done. Before you use finished, check on screen that what you did was really saved or shown correctly; if it was not, that is a problem."
)
KEYBOARD = (
    " You cannot use a mouse. tab_to with a control's number presses Tab until that control has focus and tells you how many presses it took; use it instead of pressing Tab over and over. Then press the focused control with Enter or Space. type goes into the focused field, so target is 0. "
    "After Tab you are told what focus moved through, and the control marked HAS FOCUS is where you are; "
    "a control marked 'not reachable by keyboard' cannot be used by you. For one marked 'then arrow keys', Tab to its group and press an arrow key. If something you need stays unreachable, say so as a high problem and give_up."
)
CHECKER = UNTRUSTED + (
    "You check one reported problem on a website by trying it again yourself in a fresh browser. The report may be wrong: a misreading, a slow page or a "
    "one-off. Do what the report describes, using the route the first person took as a guide, then judge only from what is on your own screen and the notes on what your actions did. "
    "result: looking while you still need to act; seen when your own attempt shows the same problem; not_seen when you did the same thing on the "
    "same screen and it worked properly or the fault is not there; cannot_tell when you could not get there or the test itself got in the way. Records other testers added are "
    "not the problem. proof: once you decide, one sentence with the words or facts you saw; empty while looking. actions: 1 to 6 actions in order while looking, else empty. "
    "click, type and select need a target number; type and select put the value in text. key puts one of Tab, Shift+Tab, Enter, Space, Escape or an arrow key in text, and target is how many "
    "times to press it. Use target 0 and empty text when not needed. After an action that should change something, look at the result before you decide. If the problem is that two screens disagree, open both and compare with what you remember seeing. "
    "Decide as soon as you have seen enough; one clear attempt, or two for a button that does nothing, is enough. "
    "You get the text of the whole page and usually a picture of the screen, so do not scroll to find things. After each turn you are told exactly what your actions changed. Use wait with target as seconds when something is loading. Trust what the picture shows: if it shows the thing working, the report is wrong."
)
ANALYST = UNTRUSTED + (
    "You lead a usability study. Merge the journeys and automatic checks into distinct problems with the website. Combine duplicates, but keep "
    "different causes separate. Ignore trouble caused by the test itself: the visitors have no inbox or phone, so a message they did not receive is not a problem, and actions CrowdTest refused are not problems. When people are signed in they share one borrowed test account, so its owner's name, and records or duplicates that testers added themselves, are not problems. Do not invent problems. A note such as 'click did not work: Timeout' is the test tool's own trouble, not the website's. Look across visits too: when two screens of the site disagree about the same fact, count or balance, that is a problem. Needing to scroll, or text cut short in these notes, is not a problem. Neither is an example or picture of the product on a marketing page that does not act like the real product, or a feature that needs an account the visitor did not have; report instead if the page misled people about it. Report every distinct problem somebody noted, even if only one person met it or it is minor, such as late costs, harsh terms, unclear button wording or something hard to find. title: plain, specific, under 12 words. "
    "severity: high if it stops people or could make them leave, medium if it slows or misleads them, low if minor. what_happened: one or two "
    "sentences on what people met, quoting the site's words. evidence: every user name and step number that shows it, exactly as given."
)
RAISED = (
    " This time you get the problems already listed and remarks people raised while discussing. Return only problems that are new and real, combining "
    "remarks about the same thing. Leave out anything already listed, wishes, and guesses. Return an empty list if nothing is new."
)
MERGER = (
    "Separate analysts listed problems with one website. Group the numbers that describe the same underlying problem in the same place. Return "
    "only groups with two or more numbers. Keep different causes apart, even on the same page."
)
COMPARER = (
    "Two usability reports describe the same website before and after changes. Match each old problem to a new one only when both describe the "
    "same underlying problem in the same place. Return old and new numbers for each match. Leave out old problems with no match. Never match "
    "on severity or topic alone."
)
ADVISOR = UNTRUSTED + (
    "You suggest website fixes. For each numbered issue give one concrete change to the wording, layout or flow, in at most two sentences. "
    "Offer replacement wording where words are the problem. Never invent prices, times or facts about the business: write a placeholder such as "
    "[full price] instead. Do not promise results."
)

# On a phone page wider than the screen, the automation tool can aim at the wrong spot. This checks nothing covers the control, then taps it.
TAP = """e=>{e.scrollIntoView({block:'center',inline:'center'});const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,t=document.elementFromPoint(x,y);
 if(!t||!(e.contains(t)||t.contains(e)||[...(e.labels||[])].some(l=>l.contains(t))))return false;
 e.focus();for(const n of ['pointerdown','mousedown','pointerup','mouseup'])e.dispatchEvent(new (n[0]==='p'?PointerEvent:MouseEvent)(n,{bubbles:true,cancelable:true,button:0,clientX:x,clientY:y}));e.click();return true}"""
LOOK = "e=>{const s=getComputedStyle(e);return [s.backgroundColor,s.color,s.borderColor,s.fontWeight].join()}"

# On a Mac, arrow keys in a dropdown open a system menu that automated browsers cannot use. This does what the menu would.
ARROW_IN_DROPDOWN = """key=>{const e=document.activeElement;if(e?.tagName!=='SELECT'||e.multiple)return '';
 const step=/Down|Right/.test(key)?1:-1;let i=e.selectedIndex+step;while(e.options[i]?.disabled)i+=step;
 if(e.options[i]){e.selectedIndex=i;for(const t of ['input','change'])e.dispatchEvent(new Event(t,{bubbles:true}))}return e.selectedOptions[0]?.text||''}"""


def clean_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = ("http://" if re.match(r"(localhost|127\.)", url) else "https://") + url
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username:
        raise RunError("Enter a full website address, such as https://example.com.")
    return url


def moved(path: str, old: str, new: str) -> str:
    """Where a page of the tested site is when the same site is opened from another address."""
    a, b = urlsplit(old).path or "/", urlsplit(new).path or "/"
    if path == a:
        return b
    folder = a.rsplit("/", 1)[0] + "/"
    return b.rsplit("/", 1)[0] + "/" + path[len(folder):] if path.startswith(folder) else path


class Brain:
    """All model calls, paced to stay inside the free tier's limit."""

    def __init__(self, client, settings):
        self.client, self.settings, self.gate, self.next = client, settings, asyncio.Lock(), 0.0
        self.pictures, self.blind_until = {"seen": 0, "failed": 0}, 0.0

    async def see(self, model, messages, schema, effort, shot: Path):
        """Ask with a picture of the screen. If the provider cannot take pictures now, ask with the text alone and try pictures again later."""
        if time.monotonic() >= self.blind_until:
            try:
                answer = await self.ask(model, [*messages, {"role": "user", "content": [{"type": "text", "text": "This is the screen now."}, picture(shot)]}], schema, effort, retries=1)
                self.pictures["seen"] += 1
                return answer
            except openai.RateLimitError:
                pass  # busy, which says nothing about pictures
            except (openai.APIStatusError, RunError) as e:
                log.warning("No answer with a picture: %s", str(e)[:160])
                self.blind_until = time.monotonic() + 90
        self.pictures["failed"] += 1
        return await self.ask(model, messages, schema, effort)

    async def ask(self, model, messages, schema, effort, retries=None):
        spec = schema.model_json_schema()
        messages = [{**messages[0], "content": messages[0]["content"] + "\nReply with one JSON object matching this schema and nothing else:\n" + json.dumps(spec)}, *messages[1:]]
        client = self.client.with_options(max_retries=retries) if retries is not None and hasattr(self.client, "with_options") else self.client
        for _ in range(2):
            async with self.gate:
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + 60 / CALLS_PER_MINUTE
            try:
                res = await asyncio.wait_for(client.chat.completions.create(
                    model=model, max_tokens=16000, messages=messages, extra_body=self.settings.provider.effort.get(effort),
                    response_format={"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": spec, "strict": True}}), ANSWER_LIMIT * (1 if effort != "none" and issubclass(schema, (Step, Check)) else 2))
            except (asyncio.TimeoutError, openai.APITimeoutError):
                log.warning("No %s answer in time", schema.__name__)
                effort = "none"
                continue
            choice = res.choices[0] if res.choices else None
            reason = choice.finish_reason if choice else "no answer"
            if reason == "stop":
                try:
                    return schema.model_validate_json(re.sub(r"^```(?:json)?\s*|\s*```$", "", (choice.message.content or "").strip()))
                except ValidationError:
                    reason = "wrong format"
            log.warning("Unusable %s answer: %s", schema.__name__, reason)
            if reason == "length":  # it thought for too long, so ask for a direct answer
                effort = "none"
        raise RunError("The free model did not return a usable answer after two tries. Try again shortly.")


NAMES = ("Sam Robin Kim Lee Noor Alex Ines Tom Priya Omar Grace Yuki Ben Rosa Finn Amara Jude Lena Marco Tess Ada Bilal Cleo Dev Elif Farid Greta Hana Ivan Joan "
         "Kofi Lola Mina Nils Olga Pablo Quinn Rafi Sofia Theo Uma Viktor Wren Xena Yara Zane Aino Bram Chloe Diego Emeka Freya Goran Heidi Idris Jana Kai Leila "
         "Milo Nadia Otto Petra Rosie Stefan Talia Umar Vera Will Ximena Yosef Zara Anton Bea Carlos Dina Edgar Fatima Gus Holly Igor Jaya Karl Lucia Mateo Nina "
         "Oscar Paula Ravi Selma Tariq Una Vince Wanda Yusuf Zoe").split()


def fix_cast(cast: list[Persona], count: int = 5, taken: set[str] = frozenset()) -> list[Persona]:
    """Guarantee the mix of people whatever the director returned. A repeated name is replaced, so the person is kept."""
    names, users = {n.lower() for n in taken}, []
    spare = (n for n in NAMES + [f"Guest{i}" for i in range(1000)] if n.lower() not in names)
    plain = Persona(name="", description="You are a first-time visitor with average patience.", device="desktop", keyboard_only=False)
    for p in (cast + [plain] * count)[:count]:
        name = re.sub(r"[^\w-]", "", p.name.split(" ")[0])[:20]
        while not name or name.lower() in names:
            name = next(spare)
        names.add(name.lower())
        users.append(p.model_copy(update={"name": name}))
    wanted = max(1, count // 10)
    keyboard = sorted(range(count), key=lambda i: (not users[i].keyboard_only, -i))[:wanted]
    for i, u in enumerate(users):
        u.keyboard_only = i in keyboard
        if u.keyboard_only:
            u.device = "desktop"
    phones = sum(u.device == "mobile" for u in users)
    for u in [u for u in users if not u.keyboard_only and u.device != "mobile"][: max(0, count * 2 // 5 - phones)]:
        u.device = "mobile"
    return users


class Visitor:
    """One AI user in its own private browser window."""

    def __init__(self, swarm, persona: Persona, job: Job | None = None):
        self.s, self.p, self.job = swarm, persona, job
        self.steps, self.checks, self.history, self.links = [], {}, [], {}
        self.faults, self.boxes, self.now = {}, [], 1
        self.controls, self.screen = [], None
        self.page_before, self.seen, self.result, self.opening = None, set(), "", ""

    async def on_dialog(self, d):
        """Message boxes would otherwise vanish unseen."""
        self.boxes.append(f'the site showed a message box: "{d.message[:200]}"')
        await (d.dismiss() if d.type == "prompt" or RISKY.search(d.message) else d.accept())

    def on_response(self, r):
        if (r.status >= 500 or r.status in (404, 405, 410)) and host(r.url) == host(self.s.url) and r.request.resource_type in ("document", "xhr", "fetch"):
            self.faults.setdefault(f"A request to {urlsplit(r.url).path} failed with error {r.status}", self.now)

    def on_error(self, e):
        self.faults.setdefault(f"Script error: {str(e.error).splitlines()[0][:160]}", self.now)

    async def act(self, a: Action) -> str:
        page = self.page
        if a.do == "scroll_down" or a.do == "scroll_up":
            if a.target and not self.p.keyboard_only and await (el := page.locator(f'[data-ct="{a.target}"]')).count() == 1:
                await el.scroll_into_view_if_needed(timeout=3000)
                return f'scrolled to "{(await el.get_attribute("data-ct-name") or "")[:50]}"'
            await page.mouse.wheel(0, 600 if a.do == "scroll_down" else -600)
            return a.do.replace("scroll_", "scrolled ")
        if a.do == "back":
            await page.go_back(timeout=8000)
            return "went back"
        if a.do == "wait":
            seconds = min(max(a.target, 2), 10)
            await page.wait_for_timeout(seconds * 1000)
            return f"waited {seconds} seconds"
        if a.do == "tab_to":
            return await self.tab_to(a.target)
        if a.do == "key":
            a = a.model_copy(update={"text": KEY_NAMES.get(a.text.strip().lower(), a.text.strip()) or "Tab"})  # a missing key name nearly always means moving on
            if a.text not in KEYS:
                return f"'{a.text}' is not an allowed key; use one of {', '.join(sorted(KEYS))}"
            path = []
            for _ in range(min(max(a.target, 1), 10)):
                info = await self.focused()
                if a.text in ("Enter", "Space") and (refused := self.block(info)):
                    return refused
                if a.text.startswith("Arrow") and (chosen := await page.evaluate(ARROW_IN_DROPDOWN, a.text)):
                    path.append(chosen)
                    continue
                await page.keyboard.press(a.text)
                if "Tab" in a.text:
                    path.append(await self.focused() or "nothing")
            if a.text.startswith("Arrow") and path:
                return f'pressed {a.text}; the dropdown now shows "{path[-1]}"'
            return f"pressed {a.text}" + (f"; focus moved through: {' > '.join(path)}" if path else "")
        if self.p.keyboard_only:
            if a.do != "type":
                return f"you cannot {a.do} without a mouse"
            el = page.locator(":focus")
        else:
            el = page.locator(f'[data-ct="{a.target}"]')
        if self.p.keyboard_only and not await page.evaluate("()=>!!document.activeElement?.matches('input,textarea,select,[contenteditable]')"):
            return "nothing that takes text has focus yet; press Tab to reach a field first"
        if await el.count() != 1:
            return f"control {a.target} is not on screen"
        shown = (await el.get_attribute("data-ct-name") or "").strip()
        label = await el.evaluate("e=>[e.getAttribute('data-ct-name'),e.innerText,e.value&&/submit|button/.test(e.type)?e.value:'',e.getAttribute('aria-label'),e.labels&&e.labels[0]&&e.labels[0].innerText,e.name,e.autocomplete].filter(Boolean).join(' ').replace(/\\s+/g,' ').slice(0,300)")
        shown = shown or label.strip() or "a control with no label"
        if a.do == "select" and not await el.evaluate("e=>e.tagName==='SELECT'"):
            a = a.model_copy(update={"do": "click"})  # choosing an option that is a button or a radio button
        if a.do == "click":
            if refused := self.block(label):
                return refused
            phone = self.p.device == "mobile"
            if not phone:
                await el.hover(timeout=4000)
            before = await el.evaluate(LOOK)
            try:
                await el.click(timeout=1500 if phone else 4000)
            except BrowserError as e:
                if not phone or "intercepts pointer events" not in str(e) and "outside of the viewport" not in str(e) or not await el.evaluate(TAP):
                    raise
            await page.wait_for_timeout(250)
            try:
                changed = await el.count() == 1 and await el.evaluate(LOOK, timeout=500) != before
            except BrowserError:
                changed = False  # the click opened another page
            return f'clicked "{shown[:50].strip()}"' + (" and it now looks different, as if selected" if changed else "")
        if CARD.search(label) or (await el.get_attribute("autocomplete") or "").startswith("cc-"):
            return "blocked: CrowdTest never enters payment details"
        if a.do == "type" and await el.evaluate("e=>e.tagName==='SELECT'"):  # typing in a dropdown jumps to a matching option
            options = await el.evaluate("e=>[...e.options].map(o=>o.text)")
            match = next((o for o in options if a.text.strip() and o.lower().startswith(a.text.strip().lower())), None)
            if not match:
                return f'no option starts with "{a.text[:40]}"'
            a = a.model_copy(update={"do": "select", "text": match})
        if a.do == "select":
            await el.select_option(label=a.text, timeout=4000)
            return f'chose "{a.text}"'
        secret = await el.get_attribute("type") == "password"
        await el.fill(TEST_PASSWORD if secret else a.text[:300], timeout=4000)
        return f'typed {"the test password" if secret else repr(a.text[:60] + "..." * (len(a.text) > 60))} into "{shown[:40].strip()}"'

    async def tab_to(self, target: int) -> str:
        """Really presses Tab, one key at a time, so an order that traps or skips people still shows."""
        el = self.page.locator(f'[data-ct="{target}"]')
        if await el.count() != 1:
            return f"control {target} is not on this page"
        group = "()=>{const a=document.activeElement,t=document.querySelector('[data-ct=\"%d\"]');return a!==t&&a?.type==='radio'&&t.type==='radio'&&a.name===t.name&&a.form===t.form}" % target
        label, passed = (await el.get_attribute("data-ct-name") or "a control with no label")[:60], []
        for presses in range(1, 81):
            await self.page.keyboard.press("Tab")
            at = await self.page.evaluate("document.activeElement?.getAttribute('data-ct')||''")
            if at == str(target):
                return f'pressed Tab {presses} time{"s" * (presses > 1)}; focus is now on "{label}"'
            if await self.page.evaluate(group):  # Tab stops once per group of radio buttons; arrow keys reach the rest
                for _ in range(30):
                    await self.page.keyboard.press("ArrowDown")
                    if not await self.page.evaluate(group):
                        return f'pressed Tab {presses} times and then arrow keys; "{label}" is now chosen'
            if at and passed.count(at) >= 1 and at == passed[0]:
                break  # all the way round
            passed += [at] if at else []
        return f'pressed Tab {presses} times and never reached "{label}"'

    def block(self, label: str) -> str:
        """What to say instead of pressing a control that could cost money, lose data or lock others out."""
        if PAY.search(label):
            self.stopped = True
            return f'stopped before "{label[:40].strip()}": CrowdTest never presses payment or delete buttons'
        if RISKY.search(label) or (self.s.access and LOCKED.search(label)):
            return f'CrowdTest refused to press "{label[:40].strip()}", which is not the site\'s fault. Carry on without it'
        return ""

    async def focused(self) -> str:
        return await self.page.evaluate("""()=>{const e=document.activeElement;if(!e||e===document.body)return '';return (e.getAttribute('aria-label')||(e.labels&&e.labels[0]&&e.labels[0].innerText)||e.innerText||e.id||e.tagName).trim().replace(/\\s+/g,' ').slice(0,60)}""")

    async def succeeded(self) -> bool:
        want = self.s.success.lower()
        return bool(want) and want in (await self.page.evaluate("document.body.innerText")).lower()

    async def look(self, number: int) -> dict:
        """A page that freezes must not hold up everyone else, so looking at it has a time limit."""
        try:
            return await asyncio.wait_for(self.take_in(number), 60)
        except asyncio.TimeoutError:
            raise BrowserError("The page stopped responding") from None

    async def take_in(self, number: int) -> dict:
        await settle(self.page)
        self.page = self.ctx.pages[-1]  # follow links that open a new tab
        if host(self.page.url) != host(self.s.url):
            await self.page.goto(self.last_url)
        self.last_url, self.now = self.page.url, number
        o = await observe(self.page)
        self.result = changes(self.page_before, o) if self.page_before else ""
        self.page_before, self.controls = o, o["controls"]
        if self.s.coverage:
            self.screen = self.s.coverage.arrive(self.p.name, self.page.url, heading(o), self.screen)
        for c in o["checks"]:
            self.checks.setdefault(c, number)
        for label, href in o["links"]:
            self.links.setdefault(href.split("#")[0], (label, number))
        shot = f"{self.p.name}-{number}.jpg"
        await self.page.screenshot(path=self.s.folder / shot, type="jpeg", quality=65)
        self.s.emit(self.p.name, shot=shot, step=number, url=self.page.url)
        return {**o, "shot": shot}

    async def attempt(self, a: Action) -> list[str]:
        """Do one action and say what happened, including any message box."""
        pressing = a.do in ("click", "type", "select") or (a.do == "key" and a.text.strip() in ("Enter", "Space"))
        if self.p.keyboard_only or a.do == "key":
            label = await self.focused() if pressing else ""
        else:
            label = next((m[2] for c in self.controls if c.startswith(f"[{a.target}] ") and (m := CONTROL.match(c))), "") if pressing else ""
        try:
            notes = [await asyncio.wait_for(self.act(a), 45)]
            if self.s.coverage and label and not notes[0].startswith(("CrowdTest", "stopped", "blocked", "control ")):
                self.s.coverage.use(self.p.name, self.screen, label)
            await self.page.wait_for_timeout(350)
        except asyncio.TimeoutError:
            notes = [f"{a.do} did not work: the page stopped responding"]
        except BrowserError as e:
            why = "something on the page covers it" if "intercepts pointer events" in str(e) else "it could not be used in time" if "Timeout" in str(e) else str(e).splitlines()[0][:90]
            notes = [f"{a.do} did not work: {why}"]
        notes += self.boxes
        self.boxes = []
        return notes

    async def open(self, browser):
        """A private window on the site's first page."""
        mobile = self.p.device == "mobile"
        self.ctx = await browser.new_context(viewport={"width": 390, "height": 760} if mobile else {"width": 1200, "height": 760}, is_mobile=mobile, has_touch=mobile, accept_downloads=False,
                                             storage_state=self.s.access and self.s.access["state"])
        await access.restore(self.ctx, self.s.access)
        for event, handler in (("dialog", self.on_dialog), ("response", self.on_response), ("weberror", self.on_error)):
            self.ctx.on(event, handler)
        self.ctx.set_default_timeout(8000)
        home = host(self.s.url)

        async def guard(route):
            r = route.request
            if r.is_navigation_request() and not r.frame.parent_frame and host(r.url) != home:
                await route.abort()
            else:
                await route.continue_()

        await self.ctx.route("**/*", guard)
        self.page, self.last_url, self.stopped = await self.ctx.new_page(), self.s.url, False
        try:
            await self.page.goto(self.s.url, wait_until="domcontentloaded", timeout=20000)
        except BrowserError:
            await self.ctx.close()
            raise

    async def run(self, browser) -> dict:
        outcome, words, mobile = "ran_out", "", self.p.device == "mobile"
        try:
            await self.open(browser)
        except BrowserError as e:
            raise RunError("The website could not be opened. Check the address and that the site is running.") from e
        try:
            o, system = await self.look(1), USER + (KEYBOARD if self.p.keyboard_only else "")
            system += f"\n\nWho you are: {self.p.name}. {self.p.description} You are on a {'phone' if mobile else 'computer'}.\nYour goal: {self.task}"
            if self.job:
                system += f"\nIt has worked when: {self.job.done_when}\nUse finished as soon as that is so, or give_up if it cannot be done. You then get a few more turns to look around."
            system += f"\nToday is {time.strftime('%A %-d %B %Y')}. Use only these made-up details in forms: {identity(self.p.name, self.s.stamp)}"
            if not self.s.access:
                system += "\nYou have no account here. Do not create one unless your goal needs it."
            if self.s.access:
                system += "\nYou are already signed in with a borrowed test account, so the app shows its owner's name instead of yours. Other people use the same account now, so things you did not add may appear; that is normal."
            schema, wrong, repeats = (KeyStep if self.p.keyboard_only else Step), 0, 0
            new, last_url = fresh(o, self.seen), self.last_url
            over, until, places_left = None, 0, []  # over: how the job ended, after which the person looks around until a set step

            def finish_job(n, how, said):
                nonlocal over, until, places_left, repeats
                over, repeats = (how, said), 0
                places_left = self.s.coverage.claim() if self.s.coverage else []
                until = min(MAX_STEPS, n + (EXPLORE if places_left else LOOK_AROUND))
                self.opening = self.s.coverage.sent_to if places_left and address(self.s.coverage.sent_to) != address(self.page.url) else ""

            for n in range(1, MAX_STEPS + 1):
                if self.s.stopping:
                    outcome, words = "cut_short", "The test was stopped before this visit ended."
                    break
                memory = "\n".join(self.history[-20:]) or "You have just arrived."
                if over:
                    memory += (f"\nYour job is {'done' if over[0] == 'claimed' else 'over: leave it, since you could not get it to work'}. You have {until + 1 - n} turns left to look around. "
                               + (f"Nobody has tried these yet, so use each one the way this person might: {'; '.join(places_left)}. Check that each really does what it says. " if places_left else
                                  "Try what this person would naturally try next: other buttons on these screens, and a small mistake in a form. ")
                               + "Notice whether the same facts agree on other screens. Do not repeat your job.")
                elif repeats == STUCK:
                    memory += "\nYour last few steps showed you nothing new. Try something clearly different, or give_up."
                turn = f"What you remember:\n{memory}\n\nStep {n} of at most {MAX_STEPS}. On screen now:\n{describe(o, self.page.url)}"
                step = await self.s.brain.see(self.s.brain.settings.user_model, [{"role": "system", "content": system}, {"role": "user", "content": turn}], schema, "low", self.s.folder / o["shot"])
                self.s.emit(self.p.name, thought=step.thought)
                if VIEW.search(step.problem) or any(same_remark(step.problem, s["problem"]) for s in self.steps if s["problem"]):
                    step.severity = "none"  # about the size of the screen, or already noted
                done, end, acted = [], None, False
                for a in step.actions[:6]:
                    if a.do == "finished" and self.s.success and wrong < 2:
                        wrong += 1
                        done.append("thought it was finished, but the site has not confirmed it yet")
                        break
                    if a.do == "finished" and done:
                        break  # look at the result of the other actions before deciding it worked
                    if a.do in ("finished", "give_up") and self.job and not over:
                        done.append("finished the job" if a.do == "finished" else "gave up on the job")
                        finish_job(n, "claimed" if a.do == "finished" else "gave_up", step.thought)
                        break
                    if a.do in ("finished", "give_up"):
                        end = a.do
                        break
                    before = self.page.url
                    done += await self.attempt(a)
                    acted = True
                    if self.stopped or self.page.url != before or len(self.ctx.pages) > 1:
                        break
                record = dict(n=n, shot=o["shot"], page=o["title"], thought=step.thought, problem=step.problem if step.severity != "none" else "",
                              severity=step.severity, did="; ".join(done) or end or "nothing")
                record["path"] = urlsplit(self.last_url).path
                record["heading"] = heading(o)
                self.steps.append(record)
                tries = sum(s["did"] == record["did"] and s["path"] == record["path"] for s in self.steps)
                if new:
                    repeats = max(0, repeats - 1)
                elif self.last_url == last_url or tries > 1:
                    repeats += 1
                last_url = self.last_url
                self.history.append(f"Step {n} on '{o['title']}': saw \"{' / '.join(o['text'].splitlines())[:260]}\". I {record['did']}." + (f" Problem noted: {record['problem']}" if record["problem"] else "")
                                    + (f" That is {tries} times you have done exactly this here." if tries > 1 else ""))
                if self.opening and not (end or self.stopped):
                    try:
                        await self.page.goto(self.opening, wait_until="domcontentloaded", timeout=15000)
                        self.history.append("Then you opened the page with the things nobody has tried yet.")
                    except BrowserError:
                        pass  # they can still look around where they are
                    self.opening = ""
                if over and (end or self.stopped or n >= until or repeats >= STUCK):
                    break
                if self.job and not over and repeats >= STUCK:
                    self.history.append("Your last steps led nowhere, so you leave this job.")
                    record["did"] += "; moved on, because the last steps led nowhere"
                    finish_job(n, "gave_up", step.problem or "I kept trying and got nowhere.")
                    if n >= until:
                        break
                elif repeats >= STUCK * 2:
                    outcome, words = "gave_up", step.problem or "I kept trying and got nowhere."
                    break
                if end:
                    outcome, words = ("claimed" if end == "finished" else "gave_up"), step.thought
                    break
                if self.stopped:
                    outcome, words = "stopped", done[-1]
                    break
                await self.page.wait_for_load_state("domcontentloaded")
                shown = self.last_url
                o = await self.look(n + 1)
                if acted:
                    record["result"] = f"Opened {address(self.last_url)}" if address(self.last_url) != address(shown) else self.result
                    self.history.append(f"What that did: {record['result']}")
                new = fresh(o, self.seen)
                if await self.succeeded():
                    # One last look, so problems on the confirmation page are not missed.
                    last = await self.s.brain.ask(self.s.brain.settings.user_model, [{"role": "system", "content": system}, {"role": "user", "content": f"What you remember:\n" + "\n".join(self.history[-12:]) + f"\n\nYou reached the end. Give your verdict on this last screen, then use finished.\n{describe(o, self.page.url)}"}], Step, "none")
                    self.steps.append(dict(n=n + 1, shot=o["shot"], page=o["title"], path=urlsplit(self.last_url).path, heading=heading(o), thought=last.thought, problem=last.problem if last.severity != "none" else "", severity=last.severity, did="reached the goal"))
                    outcome, words = "success", last.thought
                    break
            if over:  # however the look around ended, this is how the job went
                outcome, words = over
            if self.s.success and outcome == "claimed":
                outcome, words = "gave_up", "Thought the task was finished, but the success text never appeared. " + words
        except BrowserError as e:
            if not self.steps:
                raise RunError("The website could not be opened. Check the address and that the site is running.") from e
            outcome, words = over or ("error", "The browser stopped responding on this page.")
        except (RunError, openai.APIError):
            if not self.steps:
                raise
            outcome, words = over or ("error", "The AI service stopped answering, so this visit ended early.")
        finally:
            await self.ctx.close()
        self.s.emit(self.p.name, state=outcome)
        last = len(self.steps)
        faults = [{"what": f, "step": min(n, last)} for f, n in self.faults.items()]
        return {**self.p.model_dump(), "task": self.task, "area": self.job.area if self.job else "", "outcome": outcome, "words": words, "steps": self.steps,
                "faults": faults, "checks": [{"what": c, "step": n} for c, n in self.checks.items()] + faults, "links": self.links}

    async def check(self, browser, issue: dict, route: str, spot: dict, note: str = "") -> dict:
        """Try to repeat one reported problem. Says not_seen only after really reaching the screen it was on."""
        out, reached = {"by": self.p.name, "result": "cannot_tell", "note": "", "shot": ""}, False
        end = lambda **kw: out.update(kw) or self.s.emit(self.p.name, state=out["result"], thought=out["note"]) or out
        try:
            await self.open(browser)
        except BrowserError:
            return end(note="The website could not be opened.")
        try:
            system = CHECKER + (KEYBOARD if self.p.keyboard_only else "") + f"\n\nYou are on a {'phone' if self.p.device == 'mobile' else 'computer'}. {note}\nUse only these made-up details in forms: {identity(self.p.name, self.s.stamp)}"
            if self.s.access:
                system += "\nYou are already signed in with a shared test account."
            system += f"\n\nThe reported problem: {issue['title']}\n{issue['what_happened']}\n\nWhat the first person did, ending where they noticed it:\n{route}"
            for n in range(1, CHECK_TURNS + 1):
                if self.s.stopping:
                    return end(note="The test was stopped before this was checked.")
                o = await self.look(n)
                reached = reached or (urlsplit(self.last_url).path == spot.get("path", urlsplit(self.last_url).path)
                                      and (not spot.get("heading") or plain(spot["heading"]) in {plain(h) for h in o["headings"]}))
                if self.history and n > 1:
                    self.history[-1] += f" Result: {self.result}"
                out["shot"] = o["shot"]
                errors = "".join(f"\nThe browser recorded: {f}" for f in self.faults)
                turn = "What you did so far:\n" + ("\n".join(self.history) or "Nothing yet.") + errors + f"\n\nTurn {n} of at most {CHECK_TURNS}. On screen now:\n{describe(o, self.page.url)}"
                step = await self.s.brain.see(self.s.brain.settings.user_model, [{"role": "system", "content": system}, {"role": "user", "content": turn}], KeyCheck if self.p.keyboard_only else Check, "low", self.s.folder / o["shot"])
                self.s.emit(self.p.name, thought=step.proof or step.thought)
                if step.result != "looking" and (step.result != "not_seen" or reached):
                    return end(result=step.result, note=step.proof or step.thought)
                if step.result == "not_seen":
                    self.history.append(f"Turn {n}: you decided too early. You have not reached the screen where it was reported yet.")
                    continue
                done = []
                for a in step.actions[:6]:
                    before = self.page.url
                    if a.do not in ("finished", "give_up"):
                        done += await self.attempt(a)
                    if self.stopped or self.page.url != before or len(self.ctx.pages) > 1:
                        break
                self.history.append(f"Turn {n} on '{heading(o) or o['title']}': saw \"{' / '.join(o['text'].splitlines())[:600]}\". I {'; '.join(done) or 'did nothing'}.")
                if self.stopped:
                    return end(note="Checking this would need a payment, so it was not finished.")
                await self.page.wait_for_load_state("domcontentloaded")
            return end(note="There was not enough time to repeat it.")
        except (BrowserError, RunError, openai.APIError) as e:
            log.warning("A check could not be finished: %s", type(e).__name__)
            return end(note="The check was interrupted, so it says nothing either way.")
        finally:
            await self.ctx.close()

    @property
    def task(self) -> str:
        return self.job.task if self.job else self.s.goal


FIRST_LOOK = Job(area="First look", task="Find out what this is, whether it suits you, what it costs and how you would begin.", done_when="You can say what it does, its price and the first step, from what the site shows.")
ENTRY = re.compile(r'password field|"(log|sign) ?in\b|"(sign up|create (an |your )?account|register)\b', re.I)
SEVERITY = {"high": 0, "medium": 1, "low": 2}


def faults_of(users: list[dict]) -> list[dict]:
    """Errors the site itself raised, counted by code, so they are listed even if the analyst overlooks them."""
    out = {}
    for u in users:
        for f in u.get("faults", []):
            out.setdefault(f["what"], []).append({"user": u["name"], "step": f["step"]})
    return [{"what": w, "seen": seen} for w, seen in sorted(out.items(), key=lambda x: -len(x[1]))]


def attach_evidence(found: list[Issue], users: list[dict]) -> list[dict]:
    """Keep only issues that point to a real step, and count people rather than trust the model's count."""
    steps = {(u["name"].lower(), s["n"]): (u["name"], s) for u in users for s in u["steps"]}
    out = []
    for i in found:
        refs = list(dict.fromkeys((e.user.lower(), e.step) for e in i.evidence if (e.user.lower(), e.step) in steps))
        if refs:
            out.append(dict(title=i.title, severity=i.severity, what_happened=i.what_happened, fix="", users=sorted({steps[r][0] for r in refs}),
                            evidence=[dict(user=steps[r][0], step=r[1], shot=steps[r][1]["shot"]) for r in refs]))
    return ranked(out)


def ranked(issues: list[dict]) -> list[dict]:
    return sorted(issues, key=lambda x: (x.get("ruling") in ("doubtful", "preference") or (x.get("check") or {}).get("result") == "not_seen", SEVERITY[x["severity"]], -len(x["users"])))


def merge(issues: list[dict], groups: list[list[int]]) -> list[dict]:
    """Join problems found by separate analysts, keeping all their evidence. A number is used once at most."""
    used, out = set(), []
    for g in groups:
        g = [n for n in dict.fromkeys(g) if 1 <= n <= len(issues) and n not in used]
        if len(g) > 1:
            used.update(g)
            same = ranked([issues[n - 1] for n in g])
            proof = {(e["user"], e["step"]): e for i in same for e in i["evidence"]}
            out.append({**same[0], "evidence": list(proof.values()), "users": sorted({e["user"] for e in proof.values()})})
    return ranked(out + [i for n, i in enumerate(issues, 1) if n not in used])


def compare(old: dict, issues: list[dict], users: list[dict], pairs: list[tuple[int, int]]) -> dict:
    """Say 'gone' only when somebody visited the same page again. Otherwise the problem was simply not checked."""
    matched = {o: n for o, n in pairs if 1 <= o <= len(old["issues"]) and 1 <= n <= len(issues)}
    place = places(old["users"])
    pages = {place(s) for u in users for s in u["steps"]}
    where = {(u["name"], s["n"]): place(s) for u in old["users"] for s in u["steps"]}
    out = {"baseline": old["id"], "before": score(old["users"]), "after": score(users), "still": [], "gone": [], "unchecked": [], "new": []}
    for n, i in enumerate(old["issues"], 1):
        seen_again = any(where.get((e["user"], e["step"])) in pages for e in i["evidence"])
        out["still" if n in matched else "gone" if seen_again else "unchecked"].append(i["title"])
    out["new"] = [i["title"] for n, i in enumerate(issues, 1) if n not in matched.values()]
    return out


def score(users: list[dict]) -> dict:
    return {"reached": sum(u["outcome"] in ("success", "claimed") for u in users), "of": len(users)}


def outline(found: list[dict]) -> str:
    """The map in as few words as possible: the free model is slow with long questions. A menu shown on most screens is listed once."""
    names = [list(dict.fromkeys(f'{m[1]} "{m[2][:60]}"' for c in f["controls"] if (m := CONTROL.match(c)) and m[2])) for f in found]
    menu = [c for c in dict.fromkeys(c for x in names for c in x) if len(found) > 2 and sum(c in x for x in names) > len(found) / 2]
    screens = [f"## Screen {n}: {f['heading'] or f['title']} ({urlsplit(f['url']).path})\n{f['text'][:1500]}\nControls: {'; '.join(c for c in x if c not in menu)[:1200] or 'only the menu'}" for n, (f, x) in enumerate(zip(found, names), 1)]
    return (f"On most screens: {'; '.join(menu)}\n\n" if menu else "") + "\n\n".join(screens)


async def start_browser(p):
    for options in ({"channel": "chrome"}, {}):
        try:
            return await p.chromium.launch(**options)
        except BrowserError:
            continue
    raise RunError("No browser was found. Install Google Chrome, then try again.")


class Swarm:
    stopping = False  # set to True to end every visit after its current step

    coverage = None  # which screens and controls were tried, in a whole-app test
    signed_in = False  # set to True when the person has signed in by hand
    open = False  # True while more people can still join

    def __init__(self, client, settings, url, goal, success, folder: Path, emit=lambda name, **kw: None, count=5, audience="", baseline=None, whole_app=False, login=None):
        self.count, self.audience, self.baseline, self.whole_app, self.login = count, audience.strip(), baseline, whole_app, login
        self.brain, self.url, self.goal, self.success, self.folder, self.emit = Brain(client, settings), clean_url(url), goal.strip(), success.strip(), folder, emit
        self.access, self.jobs, self.extra, self.first, self.door, self.dropped = None, [], 0, "", False, []
        self.stamp = re.sub(r"\D", "", Path(folder).name)[-6:] if folder else ""

    async def run(self) -> dict:
        visits = await self.browse()
        # Saved first, so a service failure during the analysis never loses the visits.
        (self.folder / "visits.json").write_text(json.dumps(visits, indent=1, ensure_ascii=False), encoding="utf-8")
        return await self.conclude(visits)

    def add(self, people: int) -> int:
        """Let more people join a running test. Returns how many were accepted."""
        people = max(0, min(people, MAX_PEOPLE - self.count - self.extra)) if self.open and not self.stopping else 0
        self.extra += people
        return people

    async def choose(self, count: int, taken: set[str]) -> list[Persona]:
        """Cast people in batches of 20, because one answer cannot hold a hundred of them."""
        async def batch(n, size):
            text = (f"Cast exactly {size} people, {max(1, size // 10)} of them keyboard_only." + (f" This is group {n} of several, so choose less obvious people." if n > 1 else "")
                    + f"\nGoal: {self.goal}\nCustomers, from the owner: {self.audience or 'not described'}\n\nFirst page:\n{self.first}")
            return (await self.brain.ask(self.brain.settings.lead_model, [{"role": "system", "content": DIRECTOR}, {"role": "user", "content": text}], Cast, "low")).users[:size]

        sizes = [min(20, count - i) for i in range(0, count, 20)]
        groups = await asyncio.gather(*(batch(n, size) for n, size in enumerate(sizes, 1)), return_exceptions=True)
        good = [g for g in groups if not isinstance(g, BaseException)]
        if not good and not taken:
            raise groups[0]
        return fix_cast([p for g in good for p in g], count, taken)

    async def sign_in(self, p, browser):
        if not self.login:
            return
        self.emit("Sign-in", state="yours" if self.login["how"] == "window" else "working")
        url = clean_url(self.login["url"] or self.url)
        if self.login["how"] == "window":
            self.access = await access.by_hand(p, url, lambda: self.signed_in or self.stopping, self.login.get("headless", False))
        else:
            self.access = await access.with_account(browser, url, self.login["username"], self.login["password"])
        if self.stopping:
            raise RunError("The test was stopped before it began.")
        self.login = None  # not needed again, so the password is dropped
        self.emit("Sign-in", state="done")

    async def prepare(self, browser):
        """Open the app once, map it if the whole app is being tested, and decide the jobs."""
        context = await browser.new_context(viewport={"width": 1200, "height": 760}, storage_state=self.access and self.access["state"])
        await access.restore(context, self.access)
        page = await context.new_page()
        try:
            await page.goto(self.url, wait_until="domcontentloaded", timeout=20000)
        except BrowserError as e:
            raise RunError("The website could not be opened. Check the address and that the site is running.") from e
        await settle(page)
        if self.access and (await page.locator(access.SECRET).count() or host(page.url) != host(self.url)):
            raise RunError("The app still asks for a sign-in at the address you gave. Check that address, and the test account.")
        self.first = describe(await observe(page), page.url)
        self.url = page.url if host(page.url) == host(self.url) else self.url
        if self.whole_app:
            self.emit("Scout", state="working", found=0)
            found = await access.survey(page, self.url, observe, settle, self.emit)
            self.door = not self.access and any(ENTRY.search(c) for f in found for c in f["controls"])
            self.emit("Scout", state="done", found=len(found), door=self.door)
            await self.plan(found)
            self.coverage = Coverage(found)
            self.emit("Scout", jobs=[j.model_dump() for j in self.jobs])
        await context.close()

    async def plan(self, found: list[dict]):
        """Write the jobs, then drop the ones nobody could finish, so no visit is spent on them.

        Direct answers: with reasoning on, the free model can think for minutes about a map this long."""
        text = outline(found)
        entry = "People are signed in." if self.access else "Nobody is signed in, and people have no account. At most one job may be to create an account; every other job must be possible without one." if self.door else "No sign-in was found."
        brain, model = self.brain, self.brain.settings.lead_model
        plan = await brain.ask(model, [{"role": "system", "content": PLANNER}, {"role": "user", "content": f"Write {min(12, max(3, self.count))} different jobs, or fewer only if the app has fewer things to do.\n{entry}\nWhat the owner cares about: {self.goal}\n\nMap:\n{text}"}], Plan, "none")
        jobs = plan.jobs[:12]
        if not jobs:
            raise RunError("The app could not be divided into jobs. Try testing one goal instead.")
        listing = "\n".join(f"{n}. {j.task} Done when: {j.done_when}" for n, j in enumerate(jobs, 1))
        try:
            views = (await brain.ask(model, [{"role": "system", "content": REALIST}, {"role": "user", "content": f"{entry}\n\nJobs:\n{listing}\n\nMap:\n{text}"}], Realities, "none")).jobs
        except (RunError, openai.APIError):
            views = []  # an unchecked plan is still a plan
        no = {v.job: v.why for v in views if not v.possible}
        self.jobs = [j for n, j in enumerate(jobs, 1) if n not in no]
        self.dropped = [{"task": j.task, "why": no[n]} for n, j in enumerate(jobs, 1) if n in no]
        if self.dropped and len(self.jobs) < 3:
            self.jobs.append(FIRST_LOOK)

    def job_for(self, person: Persona, given: list[tuple[Persona, Job]]) -> Job | None:
        """The job fewest people have, and where possible one that nobody has tried on this kind of device."""
        kind = lambda p: (p.device, p.keyboard_only)
        return min(self.jobs, key=lambda j: (sum(g is j for _, g in given), any(g is j and kind(p) == kind(person) for p, g in given)), default=None)

    async def browse(self) -> dict:
        started = time.time()
        async with async_playwright() as p:
            browser = await start_browser(p)
            await self.sign_in(p, browser)
            self.emit("Director", state="working")
            await self.prepare(browser)
            seats, pending, people, results, given = asyncio.Semaphore(BROWSERS_AT_ONCE), set(), [], {}, []

            async def visit(u, job):
                async with seats:
                    if self.stopping:
                        raise RunError("The test was stopped before anyone finished a step.")
                    self.emit(u.name, state="browsing")
                    return await Visitor(self, u, job).run(browser)

            async def seat(count):
                for u in await self.choose(count, {x.name for x in people}):
                    job = self.job_for(u, given)
                    given.append((u, job))
                    people.append(u)
                    self.emit(u.name, state="waiting", description=u.description, device=u.device, keyboard_only=u.keyboard_only, task=job.task if job else "")
                    pending.add(asyncio.create_task(visit(u, job), name=u.name))

            await seat(self.count)
            self.emit("Director", state="done")
            self.open = True
            while pending:
                if self.extra and not self.stopping:
                    more, self.extra = self.extra, 0
                    self.count += more
                    await seat(more)
                done, pending = await asyncio.wait(pending, timeout=1, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    results[t.get_name()] = t.exception() or t.result()
            self.open = False
            users = [r for u in people if isinstance(r := results[u.name], dict) and r["steps"]]
            if self.access:  # a signed-out check would call private pages missing
                for u in users:
                    del u["links"]
            else:
                await self.check_links(browser, users)
            await browser.close()
        failed = [r for r in results.values() if isinstance(r, BaseException)]
        for u in people:
            if isinstance(results[u.name], BaseException):
                self.emit(u.name, state="error")
        if not users or (len(users) < self.count / 2 and not self.stopping):  # too few visits for a fair report
            raise next(iter(failed), RunError("The test was stopped before anyone finished a step."))
        return dict(audience=self.audience, success=self.success, count=self.count, stopped=self.stopping, baseline=self.baseline["id"] if self.baseline else "",
                    whole_app=self.whole_app, signed_in=bool(self.access), jobs=[j.model_dump() for j in self.jobs], dropped=self.dropped, door=self.door, pictures=dict(self.brain.pictures), coverage=self.coverage and self.coverage.report(),
                    url=self.url, goal=self.goal, checked=bool(self.success), users=users, missing=len(people) - len(users), seconds=round(time.time() - started))

    async def check_links(self, browser, users: list[dict]):
        """Open links the visitors saw, signed out and at most 60, and note the ones that lead nowhere."""
        seen = {}
        for u in users:
            for href, (label, step) in u.pop("links").items():
                if host(href) == host(self.url) and not RISKY.search(label) and not LEAVE.search(label + href):
                    seen.setdefault(href, (label, []))[1].append((u, step))
        context, gate = await browser.new_context(), asyncio.Semaphore(4)

        async def check(href, label, places):
            async with gate:
                try:
                    status = (await context.request.get(href, timeout=8000)).status
                except BrowserError:
                    return  # slow or refused: not proof that the page is missing
            if status in (404, 410):
                for u, step in places:
                    u["checks"].append({"what": f'Link "{label or href}" leads to a missing page (error {status})', "step": step})

        await asyncio.gather(*(check(h, *v) for h, v in list(seen.items())[:60]))
        await context.close()

    async def analyse(self, users: list[dict]) -> tuple[list[dict], list[str]]:
        """Problems found in these visits, and the names of any visits that could not be read."""
        story = "\n\n".join(
            f"## {u['name']} ({u['device']}{', keyboard only' if u['keyboard_only'] else ''}); asked to: {u['task']}; outcome: {u['outcome']}. {u['words']}\n" + journey(u)
            + "".join(f"\nAutomatic check, step {c['step']}: {c['what']}" for c in u["checks"]) for u in users)
        try:
            found = await self.brain.ask(self.brain.settings.lead_model, [{"role": "system", "content": ANALYST}, {"role": "user", "content": f"Goal: {self.goal}\n\n{story}"}], Issues, "low")
            return attach_evidence(found.issues, users), []
        except RunError:
            if len(users) == 1:
                return [], [users[0]["name"]]
        half = len(users) // 2
        a, b = await asyncio.gather(self.analyse(users[:half]), self.analyse(users[half:]))
        return a[0] + b[0], a[1] + b[1]

    async def raised(self, remarks: list[dict], users: list[dict], issues: list[dict]) -> list[dict]:
        """Problems that only came out when people compared visits. Each still needs a real step behind it."""
        if not remarks:
            return []
        known = "\n".join(f"- {i['title']}: {i['what_happened']}" for i in issues) or "None"
        said = "\n".join(f"- {m['name']}, step {m['step']}: {m['text']}" for m in remarks)
        try:
            found = await self.brain.ask(self.brain.settings.lead_model, [{"role": "system", "content": ANALYST + RAISED}, {"role": "user", "content": f"Already listed:\n{known}\n\nRaised in discussion:\n{said}"}], Issues, "low")
        except (RunError, openai.APIError):
            return []
        return [{**i, "raised": True, "votes": {"for": i["users"], "against": []}} for i in attach_evidence(found.issues, users) if i["title"].lower() not in {x["title"].lower() for x in issues}]

    async def repeat(self, browser, users: list[dict], issue: dict, witness: str, name: str, note: str = "") -> dict:
        """One fresh attempt at a problem, on the same kind of device as the person who met it."""
        u = next(u for u in users if u["name"] == witness)
        at = min(e["step"] for e in issue["evidence"] if e["user"] == witness)
        spot = next(s for s in u["steps"] if s["n"] == at)
        route = "\n".join(f"On '{s.get('heading') or s['page']}': {s['did']}" for s in u["steps"] if s["n"] <= at + 1)[-3000:]
        route += f"\nThey said: {spot['problem'] or spot['thought']}"
        person = Persona(name=name, description=u["description"], device=u["device"], keyboard_only=u["keyboard_only"])
        async with self.seats:
            self.emit(name, state="checking", description=issue["title"], task=issue["title"], device=u["device"], check=True)
            return await Visitor(self, person).check(browser, issue, route, spot, note)

    async def double_check(self, users: list[dict], issues: list[dict], signed_in: bool, before: int = 0):
        """Repeat each problem in a fresh browser. The judge sees the results; nothing is dropped here."""
        if self.stopping or not issues or (signed_in and not self.access):  # finishing a saved test later has no sign-in left
            return
        self.emit("Checker", state="working")
        self.seats, self.coverage = asyncio.Semaphore(BROWSERS_AT_ONCE), None
        async with async_playwright() as p:
            browser = await start_browser(p)

            async def one(n, issue):
                issue["check"] = await self.repeat(browser, users, issue, issue["evidence"][0]["user"], f"Check-{n}")

            await asyncio.gather(*(one(n, i) for n, i in enumerate(ranked(issues)[:max(0, MOST_CHECKS - before)], before + 1)))
            await browser.close()
        self.emit("Checker", state="done")

    async def recheck(self, report: dict, picks: list[int], stamp: str) -> dict:
        """After a fix: only the people who met these problems try again, up to three for each."""
        issues = [report["issues"][n] for n in picks]
        users = [{**u, "steps": [{**s, "path": moved(s["path"], report["url"], self.url)} if "path" in s else s for s in u["steps"]]} for u in report["users"]]
        self.seats = asyncio.Semaphore(BROWSERS_AT_ONCE)
        async with async_playwright() as p:
            browser = await start_browser(p)
            await self.sign_in(p, browser)
            self.emit("Checker", state="working")
            note = "The owner may have fixed this since it was reported, so wording and layout can differ."
            todo = [(i, who, f"Again-{stamp}-{n}-{k}") for n, i in zip(picks, issues) for k, who in enumerate(i["users"][:3], 1)]
            found = await asyncio.gather(*(self.repeat(browser, users, i, who, name, note) for i, who, name in todo))
            await browser.close()
        for i in issues:
            tries = [{**f, "by": who} for (x, who, _), f in zip(todo, found) if x is i]
            results = {t["result"] for t in tries}
            i.setdefault("retests", []).append({"when": stamp, "url": self.url, "result": "still" if "seen" in results else "gone" if results == {"not_seen"} else "unsure", "tries": tries})
        self.emit("Checker", state="done")
        return report

    async def advise(self, issues: list[dict]):
        """Suggest a change for each problem. The free model sometimes answers for only a few, so the rest are asked for again."""
        async def some(part):
            listing = "\n".join(f"{n}. {i['title']}: {i['what_happened']}" for n, i in enumerate(part, 1))
            text = f"Goal of visitors: {self.goal}\nGive one fix for every one of these {len(part)} issues.\n\n{listing}"
            try:
                fixes = (await self.brain.ask(self.brain.settings.lead_model, [{"role": "system", "content": ADVISOR}, {"role": "user", "content": text}], Fixes, "none")).fixes
            except (RunError, openai.APIError):
                return  # the problems still stand without suggestions
            for f in fixes:
                if 1 <= f.issue <= len(part):
                    part[f.issue - 1]["fix"] = f.fix

        for size in (15, 5, 1):
            left = [i for i in issues if not i["fix"].strip()]
            await asyncio.gather(*(some(left[n:n + size]) for n in range(0, len(left), size)))

    async def conclude(self, visits: dict) -> dict:
        lead, started, users = self.brain.settings.lead_model, time.time(), visits["users"]
        for u in users:  # visits saved by an earlier version have no task of their own
            u.setdefault("task", self.goal)
        self.emit("Analyst", state="working")
        parts = await asyncio.gather(*(self.analyse(users[i:i + 5]) for i in range(0, len(users), 5)))
        issues, unread = [i for p in parts for i in p[0]], [n for p in parts for n in p[1]]
        if len(unread) > len(users) / 2:
            raise RunError("The free model could not read most of the visits. Try again shortly.")
        if len(issues) > 1 and len(users) > 5:
            listing = "\n".join(f"{n}. {i['title']}: {i['what_happened']}" for n, i in enumerate(issues, 1))
            try:
                same = await self.brain.ask(lead, [{"role": "system", "content": MERGER}, {"role": "user", "content": listing}], Groups, "low")
                issues = merge(issues, same.groups)
            except RunError:
                pass  # a repeated problem is better than no report
        self.emit("Analyst", state="done")
        self.emit("Discussion", state="working", messages=[])
        signed_in = visits.get("signed_in", False)
        talk, _ = await asyncio.gather(panel.discuss(self.brain, users, issues, self.emit), self.double_check(users, issues, signed_in))
        raised = await self.raised(talk["raised"], users, issues)
        await self.double_check(users, raised, signed_in, len(issues))
        issues += raised
        self.emit("Judge", state="working")
        await panel.rule(self.brain, users, issues, talk)
        issues = ranked(issues)

        self.emit("Fix advisor", state="working")
        final, _ = await asyncio.gather(panel.verdict(self.brain, users, issues, talk), self.advise(issues))
        self.emit("Judge", state="done")
        self.emit("Fix advisor", state="done")
        change = None
        if self.baseline:
            self.emit("Comparer", state="working")
            pairs = []
            if issues and self.baseline["issues"]:
                lists = "\n\n".join(f"{label} problems:\n" + "\n".join(f"{n}. {i['title']}: {i['what_happened']}" for n, i in enumerate(group, 1)) for label, group in (("Old", self.baseline["issues"]), ("New", issues)))
                pairs = [(m.old, m.new) for m in (await self.brain.ask(lead, [{"role": "system", "content": COMPARER}, {"role": "user", "content": lists}], Matches, "low")).matches]
            change = compare(self.baseline, issues, users, pairs)
            self.emit("Comparer", state="done")
        return {**visits, "issues": issues, "unread": unread, "change": change, "discussion": talk, "verdict": final, "faults": faults_of(users), "seconds": visits["seconds"] + round(time.time() - started)}


def explain(error: BaseException) -> str:
    if isinstance(error, RunError):
        return str(error)
    for kind, text in (
        ((openai.AuthenticationError, openai.PermissionDeniedError), "The provider rejected your API key. Check the key in the .env file."),
        (openai.NotFoundError, "This model is not available to your key. Choose another in .env."),
        (openai.RateLimitError, "The free limit was reached. Wait a few minutes and try again."),
        (openai.APIStatusError, "The free model service is having trouble. Try again in a few minutes."),
        (openai.APIConnectionError, "Could not reach the model provider. Check your internet connection."),
    ):
        if isinstance(error, kind):
            return text
    return "Something unexpected went wrong. The terminal running the app has the details."
