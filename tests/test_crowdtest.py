"""Offline tests: real Chrome on the demo site, with scripted replies instead of the model."""
import asyncio
import functools
import http.server
import json
import time
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient  # noqa: E402

import agents  # noqa: E402
import app as web  # noqa: E402
from agents import Action, Evidence, Issue, Persona, RunError, Swarm, attach_evidence, clean_url, compare, fix_cast, merge  # noqa: E402
from providers import PROVIDERS, Settings  # noqa: E402

SETTINGS = Settings(PROVIDERS["nvidia"], "test-key", "user", "lead")


@pytest.fixture(scope="module")
def site():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT / "demo"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/index.html"
    server.shutdown()


def act(do, target=0, text=""):
    return {"do": do, "target": target, "text": text}


class Script:
    """Books a repair with the mouse; the keyboard user tabs around and gives up."""

    def __init__(self):
        self.chat, self.prompts = SimpleNamespace(completions=self), []

    async def create(self, **kw):
        name, prompt = kw["response_format"]["json_schema"]["name"], kw["messages"][1]["content"]
        self.prompts.append(prompt)
        if name == "Cast":
            out = {"users": [dict(name=n, description="d", device="desktop", keyboard_only=n == "Kay") for n in ("Ana", "Bo", "Cy", "Di", "Kay")]}
        elif name in ("Step", "KeyStep"):
            out = {"thought": "ok", "problem": "", "severity": "none", "actions": self.steps(prompt.split("On screen now:")[-1], name == "KeyStep")}
        elif name == "Issues":
            out = {"issues": [dict(title="Real", severity="high", what_happened="x", evidence=[{"user": "Ana", "step": 1}]), dict(title="Invented", severity="high", what_happened="x", evidence=[{"user": "Zed", "step": 9}])]}
        elif name == "Plan":
            out = {"jobs": [dict(area=a, task=f"Try {a} now", done_when="It shows") for a in ("Shifts", "Team")]}
        elif name in ("Opinion", "Reply"):
            out = {"message": "I saw it", "votes": [{"issue": 1, "stance": "agree"}, {"issue": 50, "stance": "agree"}], "new_problem": "Home says 3 but Shifts says 5", "new_step": 1}
            if name == "Reply":
                out |= {"to": "Ana", "rating": 9, "use_again": "maybe"}
        elif name == "Rulings":
            out = {"rulings": [dict(issue=1, ruling="confirmed", severity="medium", why="Ana met it"), dict(issue=70, ruling="doubtful", severity="low", why="")]}
        elif name == "Verdict":
            out = {"ready": "minor_fixes", "summary": "Mostly works.", "first": [1, 1, 44]}
        elif name in ("Check", "KeyCheck"):
            out = {"thought": "looking", "result": "seen", "proof": "It happened to me too", "actions": []}
        elif name == "Answer":
            out = {"answer": "I could not find it.", "steps": [1, 1, 99]}
        elif name == "Matches":
            out = {"matches": [{"old": 1, "new": 1}, {"old": 99, "new": 1}]}
        elif name == "Groups":
            out = {"groups": [[n + 1 for n, line in enumerate(prompt.splitlines()) if "Real" in line]]}
        else:
            out = {"fixes": [{"issue": 1, "fix": "Do this"}]}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(out)))])

    @staticmethod
    def steps(screen, keyboard):
        num = lambda label: next(int(line[1:line.index("]")]) for line in screen.splitlines() if line.startswith("[") and label in line)
        if "You reached the end" in screen:
            return [act("finished")]
        if keyboard:
            return [act("key", 3, "Tab"), act("give_up")]
        if "Book a repair" in screen:
            return [act("select", num("Repair type"), "Full repair"), act("click", num("Wed 6")), act("click", num('"Confirm"'))]
        if "Create account" in screen:
            phone = "07700900123" if "Error 14" in screen else "07700 900123"
            return [act("type", num("Full name"), "Alex"), act("type", num('"Email"'), "a@example.com"), act("type", num("Phone"), phone), act("type", num("Password"), "ignored"), act("click", num("Continue"))]
        if "Proceed to portal" in screen or '"Portal"' in screen:
            return [act("click", num("ortal"))]
        return [act("click", 1)]


def test_full_visit_in_a_real_browser(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    script = Script()
    report = asyncio.run(Swarm(script, SETTINGS, site, "Book a full repair", "Request processed", tmp_path).run())
    outcomes = {u["name"]: u["outcome"] for u in report["users"]}
    assert outcomes == {"Ana": "success", "Bo": "success", "Cy": "success", "Di": "success", "Kay": "gave_up"}
    assert [i["title"] for i in report["issues"]] == ["Real"] and report["issues"][0]["fix"] == "Do this"
    assert all((tmp_path / s["shot"]).is_file() for u in report["users"] for s in u["steps"])
    talk = report["discussion"]
    assert len(talk["messages"]) == 10 and {m["to"] for m in talk["messages"] if m["turn"] == 2 and m["name"] != "Ana"} == {"Ana"}
    assert report["issues"][0]["ruling"] == "confirmed" and report["issues"][0]["severity"] == "medium" and report["issues"][0]["votes"]["for"]
    assert len(talk["raised"]) == 10
    assert report["verdict"]["first"] == ["Real"] and all(u["rating"] == 5 for u in report["users"])
    everything = "\n".join(script.prompts)
    for clue in ("no label, just an icon", "pale text 1.6:1", "Error 14", "not reachable by keyboard", '"Send me offers from Fernway and selected partners" ticked', "focus moved through"):
        assert clue in everything, clue
    assert "Test-Pass-1234\"" not in everything


def test_payment_delete_and_other_sites_are_blocked(site, tmp_path):
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            v = agents.Visitor(SimpleNamespace(url=site, folder=tmp_path, emit=lambda *a, **k: None, success="", access={}), Persona(name="A", description="", device="desktop", keyboard_only=False))
            v.page = await browser.new_page()
            v.stopped = False
            await v.page.set_content('<button data-ct="1" onclick="window.bad=1">Log out</button><button data-ct="2" onclick="window.bad=1">Delete shift</button>')
            v.s.access = {"state": {}}
            refused = [await v.act(Action(**act("click", n))) for n in (1, 2)]
            assert all("refused" in x for x in refused) and not v.stopped and not await v.page.evaluate("window.bad")
            await v.page.set_content('<button data-ct="1" onclick="window.hit=1">Pay £38</button><input data-ct="2" autocomplete="cc-number">')
            notes = [await v.act(Action(**act("type", 2, "4242"))), await v.act(Action(**act("click", 1)))]
            hit = await v.page.evaluate("window.hit||document.querySelector('input').value")
            await browser.close()
            return notes, hit, v.stopped

    notes, hit, stopped = asyncio.run(go())
    assert "payment details" in notes[0] and "never presses payment" in notes[1] and stopped and not hit
    assert agents.host("https://www.example.com/a") == agents.host("https://example.com") != agents.host("https://evil.com")


def test_cast_and_evidence_rules():
    p = lambda n, d="desktop", k=False: Persona(name=n, description="", device=d, keyboard_only=k)
    cast = fix_cast([p("Ana", k=True), p("Ana"), p("Bo", "mobile", True), p("../Cy")])
    assert len({u.name for u in cast}) == 5 and sum(u.keyboard_only for u in cast) == 1 and sum(u.device == "mobile" for u in cast) >= 2
    assert all("/" not in u.name for u in cast)
    users = [{"name": "Ana", "steps": [{"n": 1, "shot": "a.jpg"}]}]
    issue = lambda *ev: Issue(title="t", severity="low", what_happened="", evidence=[Evidence(user=u, step=s) for u, s in ev])
    assert [i["users"] for i in attach_evidence([issue(("ana", 1), ("ana", 1)), issue(("ana", 7))], users)] == [["Ana"]]


def test_web_checks():
    http = TestClient(web.app, base_url="http://localhost")
    body = {"url": "http://localhost/demo/", "goal": "Book a repair", "permission": True}
    assert http.post("/api/runs", json={**body, "permission": False}).status_code == 400
    assert http.post("/api/runs", json=body, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert http.get("/shots/20260101-000000/..%2F..%2F.env").status_code == 404
    with pytest.raises(RunError):
        clean_url("file:///etc/passwd")


def test_twenty_people_share_ten_browsers_and_can_be_stopped(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(agents, "MAX_STEPS", 2)
    monkeypatch.setattr(agents, "BROWSERS_AT_ONCE", 10)
    seen, busy, most = {}, set(), [0]

    def emit(name, **kw):
        seen.setdefault(name, {}).update(kw)
        if kw.get("state") == "browsing":
            busy.add(name)
            most[0] = max(most[0], len(busy))
        elif "state" in kw:
            busy.discard(name)
            if kw["state"] == "ran_out":
                swarm.stopping = True

    swarm = Swarm(Script(), SETTINGS, site, "Book a full repair", "Never shown", tmp_path, emit, count=20)
    report = asyncio.run(swarm.run())
    assert report["stopped"] and 1 <= len(report["users"]) < 20
    assert 1 < most[0] <= agents.BROWSERS_AT_ONCE
    assert sum(a.get("device") == "mobile" for a in seen.values()) >= 8 and sum(bool(a.get("keyboard_only")) for a in seen.values()) == 2


def test_service_failure_keeps_the_steps_already_taken(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)

    class Failing(Script):
        async def create(self, **kw):
            if "Step 2 of" in kw["messages"][1]["content"] and kw["response_format"]["json_schema"]["name"] == "Step":
                raise RunError("down")
            return await super().create(**kw)

    report = asyncio.run(Swarm(Failing(), SETTINGS, site, "Book a full repair", "", tmp_path).run())
    assert len(report["users"]) == 5 and sum(u["outcome"] == "error" and len(u["steps"]) == 1 for u in report["users"]) == 4


def test_comparison_separates_gone_from_not_checked():
    step = lambda page: {"n": 1, "page": page}
    issue = lambda title, user: {"title": title, "evidence": [{"user": user, "step": 1}]}
    old = {"id": "x", "users": [{"name": "A", "outcome": "gave_up", "steps": [step("Home")]}, {"name": "B", "outcome": "success", "steps": [step("Checkout")]}],
           "issues": [issue("menu", "A"), issue("pale", "A"), issue("fee", "B")]}
    new = [{"name": "C", "outcome": "success", "steps": [step("Home")]}]
    c = compare(old, [{"title": "menu again"}, {"title": "fresh"}], new, [(1, 1), (7, 2)])
    assert (c["still"], c["gone"], c["unchecked"], c["new"]) == (["menu"], ["pale"], ["fee"], ["fresh"])
    assert c["before"] == {"reached": 1, "of": 2} and c["after"] == {"reached": 1, "of": 1}


def test_comparison_on_a_site_with_one_title():
    step = lambda n, h: {"n": n, "page": "App", "heading": h}
    old = {"id": "x", "users": [{"name": "A", "outcome": "gave_up", "steps": [step(1, "Welcome"), step(2, "Payment")]}],
           "issues": [{"title": t, "evidence": [{"user": "A", "step": n}]} for n, t in ((1, "intro"), (2, "fee"))]}
    c = compare(old, [], [{"name": "B", "outcome": "gave_up", "steps": [step(1, "Welcome")]}], [])
    assert (c["gone"], c["unchecked"]) == (["intro"], ["fee"])


def test_reports_can_be_listed_compared_downloaded_and_deleted(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(web, "RUNS", tmp_path)
    first, second = "20260101-000000", "20260102-000000"
    for job, baseline in ((first, None), (second, "earlier")):
        (tmp_path / job).mkdir()
        if baseline:
            baseline = web.load_report(first)
        report = asyncio.run(Swarm(Script(), SETTINGS, site, "Book <b>now</b>", "Request processed", tmp_path / job, baseline=baseline).run())
        (tmp_path / job / "report.json").write_text(json.dumps({**report, "id": job}))
    http = TestClient(web.app, base_url="http://localhost")
    assert [r["id"] for r in http.get("/api/reports").json()] == [second, first]
    change = http.get(f"/api/reports/{second}").json()["change"]
    assert change["still"] == ["Real"] and not change["new"] and change["baseline"] == first
    page = http.get(f"/api/reports/{second}/download")
    assert "attachment" in page.headers["content-disposition"] and "data:image/jpeg;base64," in page.text
    assert "Book &lt;b&gt;now&lt;/b&gt;" in page.text and "Still there" in page.text
    assert http.delete(f"/api/reports/{first}", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert http.delete("/api/reports/..").status_code in (404, 405)
    assert http.delete(f"/api/reports/{first}").status_code == 200 and not (tmp_path / first).exists() and (tmp_path / second).exists()


@pytest.mark.parametrize("path, clues", [
    ("harbour/index.html", ["Accept all"]),
    ("fixed/index.html", ["Book a repair"]),
])
def test_other_demo_sites_open(site, path, clues):
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            page = await browser.new_page()
            await page.goto(site.replace("index.html", path))
            o = await page.evaluate(agents.OBSERVE)
            await browser.close()
            return o

    assert all(any(c in line for line in asyncio.run(go())["controls"]) for c in clues)


def test_keyboard_check_accepts_arrow_key_groups_only():
    html = """<div role=tablist><button role=tab tabindex=0>One</button><button role=tab tabindex=-1>Two</button></div>
      <div role=tablist><button role=tab tabindex=-1>Dead</button></div><button tabindex=-1>Plain</button>
      <div style="cursor:pointer">Loose</div><div style="cursor:pointer">Wrap <button>Inner</button></div>"""

    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            page = await browser.new_page()
            await page.set_content(html)
            o = await page.evaluate(agents.OBSERVE)
            await browser.close()
            return o

    o = asyncio.run(go())
    assert [c.split('"')[1] for c in o["checks"] if "keyboard" in c] == ["Dead", "Plain", "Loose"]
    assert any('"Two"' in line and "arrow keys" in line for line in o["controls"])


class BadAnalyst(Script):
    """Cannot answer about more than `limit` visits at once."""

    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    async def create(self, **kw):
        if kw["response_format"]["json_schema"]["name"] == "Issues" and kw["messages"][1]["content"].count("## ") > self.limit:
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content=""))])
        return await super().create(**kw)


def fake_visits(count):
    step = dict(n=1, shot="x.jpg", page="Home", thought="t", problem="", severity="none", did="d", path="/", heading="")
    users = [dict(name=n, description="d", device="desktop", keyboard_only=False, outcome="gave_up", words="", checks=[], steps=[step]) for n in (["Ana"] + agents.NAMES)[:count]]
    return dict(audience="", success="", count=count, stopped=False, baseline="", url="http://localhost/", goal="Book a repair", checked=False, users=users, missing=0, seconds=1)


def test_analysis_splits_when_the_answer_is_unusable(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    run = lambda limit: asyncio.run(Swarm(BadAnalyst(limit), SETTINGS, "http://localhost/", "Book a repair", "", tmp_path).conclude(fake_visits(10)))
    r = run(2)
    assert [i["title"] for i in r["issues"]] == ["Real"] and not r["unread"]
    with pytest.raises(RunError):
        run(0)


def test_merge_keeps_all_evidence():
    issue = lambda t, sev, user: dict(title=t, severity=sev, users=[user], evidence=[dict(user=user, step=1, shot="s")])
    out = merge([issue("a", "low", "A"), issue("b", "high", "B"), issue("c", "low", "C")], [[1, 2, 2, 99], [2, 3]])
    assert [(i["title"], i["severity"], i["users"]) for i in out] == [("b", "high", ["A", "B"]), ("c", "low", ["C"])]


def test_failed_analysis_can_be_finished_later(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(web, "RUNS", tmp_path)
    job, model = "20260103-000000", [BadAnalyst(0)]

    class Client:
        async def __aenter__(self):
            return model[0]

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr(web.providers, "load", lambda: SimpleNamespace(key="k", client=Client, provider=SETTINGS.provider, user_model="m", lead_model="m"))
    (tmp_path / job).mkdir()
    (tmp_path / job / "visits.json").write_text(json.dumps(fake_visits(5)))
    with TestClient(web.app, base_url="http://localhost") as http:
        def finish():
            assert http.post(f"/api/runs/{job}/finish").status_code == 200
            for _ in range(100):
                if (j := http.get(f"/api/runs/{job}").json())["state"] != "running":
                    return j
                time.sleep(0.05)

        assert http.get("/api/reports").json()[0]["unfinished"]
        failed = finish()
        assert failed["state"] == "failed" and "Make report" in failed["error"]
        model[0] = Script()
        assert finish()["state"] == "done"
        assert http.get("/api/reports").json()[0]["problems"] == 1
        assert http.post(f"/api/runs/{job}/finish").status_code == 409


def test_keyboard_user_can_use_a_dropdown():
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            page = await browser.new_page()
            await page.set_content("<select id=s onchange='window.c=(window.c||0)+1'><option>Choose<option disabled>No<option>Full repair<option>Brakes</select>")
            v = agents.Visitor(None, Persona(name="K", description="", device="desktop", keyboard_only=True))
            v.page = page
            said = [await v.act(Action(do="key", target=1, text="Tab")), await v.act(Action(do="key", target=1, text="ArrowDown"))]
            first = await page.evaluate("[s.value,window.c]")
            said.append(await v.act(Action(do="type", target=0, text="bra")))
            last = await page.evaluate("s.value")
            await browser.close()
            return said, first, last

    said, first, last = asyncio.run(go())
    assert first == ["Full repair", 1] and "Full repair" in said[1] and last == "Brakes"


def on_page(html, work, path=None):
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            page = await browser.new_page(viewport={"width": 800, "height": 500})
            await (page.goto(path) if path else page.set_content(html))
            v = agents.Visitor(SimpleNamespace(access=None), Persona(name="K", description="", device="desktop", keyboard_only=False))
            v.page = page
            out = await work(v, page)
            await browser.close()
            return out

    return asyncio.run(go())


def test_visitors_see_hints_and_remember_controls():
    async def work(v, page):
        first = (await page.evaluate(agents.OBSERVE))["controls"]
        await v.act(Action(do="scroll_down", target=0, text=""))
        await page.wait_for_timeout(300)
        second = (await page.evaluate(agents.OBSERVE))["controls"]
        date = next(line for line in second if "Date" in line)
        await v.act(Action(do="type", target=int(date[1:date.index("]")]), text="2027-01-08"))
        return first, second, date, await page.input_value("#d")

    first, second, date, value = on_page("<label for=d>Date</label><input id=d placeholder='DD/MM/YYYY'><div style='height:900px'></div><button>Far</button><button hidden>Ghost</button>", work)
    assert len(first) == 2 and 'grey hint "DD/MM/YYYY"' in first[0] and "further down the page" in first[1]
    assert "further up the page" in date and value == "2027-01-08"
    assert any("Far" in line for line in second) and not any("Ghost" in line for line in second)


def test_click_says_when_something_was_selected():
    async def work(v, page):
        await page.evaluate(agents.OBSERVE)
        return [await v.act(Action(do="click", target=n, text="")) for n in (1, 2)]

    said = on_page("<style>button{background:#eee}button:hover{background:#ccc}.on{background:#000!important}</style><button onclick=\"this.className='on'\">Six</button><button>Seven</button>", work)
    assert "as if selected" in said[0] and said[1] == 'clicked "Seven"'


def test_broken_links_are_found(site):
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            base = site.replace("index.html", "harbour/")
            user = {"checks": [], "links": {base + "cancellation.html": ("policy", 3), base + "menu.html": ("Menu", 1), base + "logout-missing": ("Log out", 1), "https://example.com/none": ("Other", 1)}}
            await Swarm(None, SETTINGS, site, "Look", "", None).check_links(browser, [user])
            await browser.close()
            return user

    assert asyncio.run(go()) == {"checks": [{"what": 'Link "policy" leads to a missing page (error 404)', "step": 3}]}


USER, SECRET = "dana@shiftwell.test", "demo-rota-2027"


def login(**changes):
    return {"how": "account", "url": "", "username": USER, "password": SECRET, **changes}


def app_swarm(site, folder, script, **kw):
    return Swarm(script, SETTINGS, site.replace("index.html", "app/index.html"), "Use every main feature", "", folder, whole_app=True, **kw)


class AppScript(Script):
    """Opens Shifts, breaks the export and the swap, then says it is finished."""

    @staticmethod
    def steps(screen, keyboard):
        num = lambda label: next(int(line[1:line.index("]")]) for line in screen.splitlines() if line.startswith("[") and label in line)
        if keyboard:  # finishing in the same turn as another action does not count, because its result was not seen
            return [act("finished")] if "HAS FOCUS" in screen else [act("key", 1, ""), act("finished")]
        if "Loading..." in screen:
            return [act("finished")]
        if "Export rota" in screen:
            return [act("click", num("Export rota")), act("click", num("Ask for a swap"))]
        if "# Shifts" in screen or "off screen" in screen:
            return [act("scroll_down")]
        return [act("click", num('"Shifts"'))]


def test_whole_app_behind_a_sign_in(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(agents, "LOOK_AROUND", 2)
    script, seen = AppScript(), {}
    swarm = app_swarm(site, tmp_path, script, login=login(), emit=lambda name, **kw: seen.setdefault(name, {}).update(kw))
    report = asyncio.run(swarm.run())
    assert report["whole_app"] and report["signed_in"] and seen["Scout"]["found"] == 5  # every screen, and not logged out on the way
    assert {u["area"] for u in report["users"]} == {"Shifts", "Team"} and [(u["name"], u["device"], u["outcome"], u["steps"][-1]["did"]) for u in report["users"] if u["outcome"] != "claimed"] == []
    assert all(len(u["steps"]) <= 7 and any(s["did"] == "finished the job" for s in u["steps"]) for u in report["users"])
    assert len(next(u for u in report["users"] if u["keyboard_only"])["steps"]) == 3 and "Your job is done" in "".join(script.prompts)
    faults = {f["what"]: len(f["seen"]) for f in report["faults"]}
    assert any("rotaExport" in f for f in faults) and any("swaps failed with error 404" in f for f in faults) and set(faults.values()) == {4}
    kept = "\n".join(script.prompts) + "".join(p.read_text() for p in tmp_path.glob("*.json")) + json.dumps(report) + json.dumps(seen)
    assert SECRET not in kept and swarm.login is None


def test_people_who_are_stuck_move_on_to_what_nobody_tried(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)

    class Stuck(AppScript):
        @staticmethod
        def steps(screen, keyboard):
            if keyboard:
                return [act("give_up")]
            return [act("scroll_up")]

    script = Stuck()
    report = asyncio.run(app_swarm(site, tmp_path, script, login=login()).run())
    for u in [u for u in report["users"] if not u["keyboard_only"]]:
        moved = [s["n"] for s in u["steps"] if "moved on" in s["did"]]
        assert moved == [4] and u["outcome"] == "gave_up" and len(u["steps"]) < 10
    told = [line for p in script.prompts for line in p.splitlines() if "Nobody has tried these yet" in line]
    assert any("Export rota" in t for t in told) and any('"Settings" screen' in t for t in told)
    cover = report["coverage"]
    assert [s["name"] for s in cover["screens"]][1].startswith("Shifts") and cover["tried"] == 0 < cover["of"]
    assert "Apply" in next(s for s in cover["screens"] if s["name"] == "Settings")["untried"] and not any("Log out" in s["untried"] or "Home" in s["untried"] for s in cover["screens"])


def test_stuck_on_one_goal_ends_the_visit(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)

    class Stuck(Script):
        @staticmethod
        def steps(screen, keyboard):
            return [act("key", 1, "Escape")]

    script = Stuck()
    report = asyncio.run(Swarm(script, SETTINGS, site, "Book a repair", "", tmp_path).run())
    assert {(u["outcome"], len(u["steps"])) for u in report["users"]} == {("gave_up", 7)} and "Try something clearly different" in "".join(script.prompts)


def test_coverage_counts_and_sends_people_to_gaps():
    found = [dict(title="App", heading=h, url=u, controls=[f'[{n}] {c}' for n, c in enumerate(['button "Home"', *cs], 1)]) for h, u, cs in (
        ("Home", "http://x/a", []), ("Shifts", "http://x/a", ['button "Export"', 'link "Help"', 'button "Delete all"', 'time field "Start" empty', 'button "Ask for a swap"']),
        ("Team", "http://x/a#/team", ['button "Export"', 'button "Old" (disabled)']))]
    c = agents.Coverage(found)
    assert [[x["label"] for x in s["controls"]] for s in c.screens] == [[], ["Export", "Start", "Ask for a swap"], ["Export"]]
    here = c.arrive("Ana", "http://x/a?q=1", "Shifts", None)
    assert c.arrive("Ana", "http://x/a", "Add a shift", here) is here  # scrolled, not moved
    c.use("Ana", here, "Export")
    assert c.arrive("Ana", "http://x/a#/team", "Someone", here)["name"] == "Team"  # its address is enough
    assert c.claim() == ['the "Home" screen']
    assert [c.claim(), c.claim()] == [['the "Shifts" screen', 'button "Ask for a swap" there', 'time field "Start" there'], ['the "Team" screen', 'button "Export" there']]
    assert (c.report()["tried"], c.report()["of"]) == (1, 4)


def checked(site, folder, replies, spot, device="desktop"):
    """Run one check with scripted answers: (result, actions)."""
    class Checks(Script):
        async def create(self, **kw):
            self.prompts.append(kw["messages"][1]["content"])
            result, actions = replies[min(len(self.prompts), len(replies)) - 1]
            out = {"thought": "t", "result": result, "proof": f"saw {result}", "actions": actions}
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(out)))])

    async def go():
        async with agents.async_playwright() as p:
            browser = await agents.start_browser(p)
            script = Checks()
            swarm = Swarm(script, SETTINGS, site, "g", "", folder)
            out = await agents.Visitor(swarm, Persona(name="Check-1", description="", device=device, keyboard_only=False)).check(browser, dict(title="T", what_happened="W"), "route", spot)
            await browser.close()
            return out, script.prompts

    return asyncio.run(go())


def test_a_problem_counts_as_not_seen_only_on_the_right_screen(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(agents, "CHECK_TURNS", 3)
    away, prompts = checked(site, tmp_path, [("not_seen", [])], {"path": "/elsewhere.html", "heading": ""})
    assert away["result"] == "cannot_tell" and len(prompts) == 3 and "decided too early" in prompts[1]
    here, prompts = checked(site, tmp_path, [("looking", [act("scroll_down")]), ("not_seen", [])], {"path": "/index.html", "heading": ""})
    assert here["result"] == "not_seen" and "scrolled down" in prompts[1] and "saw \"" in prompts[1] and (tmp_path / here["shot"]).is_file()


def test_every_problem_is_tried_again_and_the_judge_is_told(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    script = Script()
    swarm = Swarm(script, SETTINGS, site, "Book a full repair", "Request processed", tmp_path)
    report = asyncio.run(swarm.run())
    assert report["issues"][0]["check"]["result"] == "seen" and any("Tried again in a fresh browser: seen" in p for p in script.prompts)
    visits = {**json.loads((tmp_path / "visits.json").read_text()), "signed_in": True}
    late = asyncio.run(Swarm(Script(), SETTINGS, site, "Book a full repair", "", tmp_path).conclude(visits))
    assert "check" not in late["issues"][0]  # no sign-in left, so it is not claimed to be checked
    issue = lambda t, result: dict(title=t, severity="high", ruling="confirmed", users=["A"], check={"result": result})
    assert [i["title"] for i in agents.ranked([issue("a", "not_seen"), issue("b", "seen")])] == ["b", "a"]


def test_a_fix_at_another_address_can_be_recognised(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    old = "https://example.com/v1/shop/index.html"
    assert [agents.moved(p, old, "http://localhost:9/") for p in ("/v1/shop/index.html", "/v1/shop/a/b.html", "/other")] == ["/", "/a/b.html", "/other"]
    assert agents.moved("/team", "https://a.com", "https://b.com/app/") == "/app/team"

    class Fixed(Script):
        async def create(self, **kw):
            out = {"thought": "t", "result": "not_seen", "proof": "It works now", "actions": []}
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(out)))])

    report = {"url": old, "users": [{**fake_visits(1)["users"][0], "task": "t"}], "issues": [dict(title="T", what_happened="W", users=["Ana"], evidence=[dict(user="Ana", step=1)])]}
    report["users"][0]["steps"][0]["path"] = "/v1/shop/index.html"
    done = asyncio.run(Swarm(Fixed(), SETTINGS, site, "g", "", tmp_path).recheck(report, [0], "20260105-000000"))
    assert done["issues"][0]["retests"][0]["result"] == "gone" and done["users"][0]["steps"][0]["path"] == "/v1/shop/index.html"


def test_every_problem_gets_a_suggestion(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    issues = [dict(title=f"P{n}", what_happened="x", fix="") for n in range(7)]
    script = Script()  # answers only for the first problem in each list
    asyncio.run(Swarm(script, SETTINGS, "http://localhost/", "g", "", tmp_path).advise(issues))
    assert all(i["fix"] for i in issues) and len(script.prompts) == 7


def test_checking_a_fix_and_talking_to_people(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(web, "RUNS", tmp_path)
    job, script = "20260104-000000", Script()

    class Client:
        async def __aenter__(self):
            return script

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr(web.providers, "load", lambda: SimpleNamespace(key="k", client=Client, provider=SETTINGS.provider, user_model="m", lead_model="m"))
    (tmp_path / job).mkdir()
    report = asyncio.run(Swarm(script, SETTINGS, site, "Book a full repair", "Request processed", tmp_path / job).run())
    path = tmp_path / job / "report.json"
    path.write_text(json.dumps({**report, "id": job}))
    with TestClient(web.app, base_url="http://localhost") as http:
        url, body = f"/api/reports/{job}", {"problems": [0], "url": site, "permission": True}
        assert http.post(url + "/recheck", json={**body, "problems": [7]}).status_code == 400
        assert http.post(url + "/recheck", json={**body, "permission": False}).status_code == 400
        assert http.post(url + "/recheck", json=body, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        path.write_text(json.dumps({**report, "id": job, "signed_in": True}))
        assert "sign in" in http.post(url + "/recheck", json=body).json()["detail"]
        path.write_text(json.dumps({**report, "id": job}))
        assert http.post(url + "/recheck", json=body).status_code == 200
        assert http.delete(url).status_code == 409
        for _ in range(400):
            if (j := http.get(f"/api/runs/{job}").json())["state"] != "running":
                break
            time.sleep(0.05)
        assert j["state"] == "done" and j["recheck"]
        again = j["report"]["issues"][0]["retests"]
        assert [(t["result"], [x["by"] for x in t["tries"]]) for t in again] == [("still", ["Ana"])]
        assert (tmp_path / job / again[0]["tries"][0]["shot"]).is_file()

        assert http.post(url + "/ask", json={"name": "Nobody", "question": "Why?"}).status_code == 404
        said = http.post(url + "/ask", json={"name": "Ana", "question": "Why did you stop?"}).json()
        assert said == {"question": "Why did you stop?", "answer": "I could not find it.", "steps": [1]}
        http.post(url + "/ask", json={"name": "Ana", "question": "And then?"})
        assert "You answered: I could not find it." in script.prompts[-1] and len(http.get(url).json()["chats"]["Ana"]) == 2
        assert "chats" not in json.loads(path.read_text())
        page = http.get(url + "/download").text
        assert "Seen again in a fresh browser" in page and "Still there" in page


def test_failed_sign_in_never_repeats_the_password(site, tmp_path):
    for details in (dict(password="wrong-secret-9"), dict(password="wrong-secret-9", url=site)):
        with pytest.raises(RunError) as e:
            asyncio.run(app_swarm(site, tmp_path, Script(), login=login(**details)).run())
        assert "wrong-secret-9" not in str(e.value) and "sign in yourself" in str(e.value)


def test_signing_in_by_hand_keeps_every_kind_of_session(site):
    async def go():
        async with agents.async_playwright() as p:
            looks = []

            def ready():
                looks.append(1)
                return len(looks) > 1

            state = await agents.access.by_hand(p, site, ready, headless=True)
            state["session"] = {"token": "abc"}
            browser = await p.chromium.launch(channel="chrome")
            context = await browser.new_context(storage_state=state["state"])
            await agents.access.restore(context, state)
            page = await context.new_page()
            await page.goto(site)
            first = await page.evaluate("sessionStorage.token")
            await page.evaluate("sessionStorage.removeItem('token')")
            await page.reload()
            out = first, await page.evaluate("sessionStorage.token||null")
            await browser.close()
            return out

    assert asyncio.run(go()) == ("abc", None)


def test_people_can_join_a_running_test(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    joined = []

    def emit(name, **kw):
        if kw.get("step") == 1 and not joined:
            joined.append(swarm.add(4))

    swarm = Swarm(Script(), SETTINGS, site, "Book a full repair", "Request processed", tmp_path, emit)
    assert swarm.add(5) == 0  # nothing is running yet
    report = asyncio.run(swarm.run())
    assert joined == [4] and report["count"] == len(report["users"]) == 9 and len({u["name"] for u in report["users"]}) == 9
    assert len(report["discussion"]["rooms"]) == 2 and swarm.add(5) == 0


def test_a_hundred_people_get_different_names():
    cast = fix_cast([Persona(name="Ana", description="", device="desktop", keyboard_only=False)] * 100, 100, {"Bo"})
    assert len({p.name.lower() for p in cast} - {"bo"}) == 100 and sum(p.keyboard_only for p in cast) == 10 and sum(p.device == "mobile" for p in cast) >= 40


def test_votes_count_only_from_people_who_were_there():
    step = lambda page: {"n": 1, "page": page}
    users = [{"name": n, "steps": [step(p)]} for n, p in (("A", "Shifts"), ("B", "Shifts"), ("C", "Team"))]
    issues = [{"title": "t", "users": ["A"], "evidence": [{"user": "A", "step": 1}]}]
    seen = agents.panel.witnesses(users, issues)
    changed = agents.panel.tally(issues, seen, {"A": {1: "happened_to_me"}, "B": {1: "agree"}, "C": {1: "disagree"}}, {"B": {1: "disagree"}})
    assert seen == [{"A", "B"}] and issues[0]["votes"] == {"for": ["A"], "against": ["B"]} and changed == [{"name": "B", "issue": "t", "now": "against"}]
    rooms = agents.panel.rooms_of([{"name": i, "area": "xy"[i % 2]} for i in range(20)])
    assert [len(r) for r in rooms] == [5] * 4 and all(len({u["area"] for u in r}) == 1 for r in rooms)


def test_questioned_problems_are_kept_but_listed_last():
    issue = lambda t, sev, ruling: dict(title=t, severity=sev, ruling=ruling, users=["A"])
    assert [i["title"] for i in agents.ranked([issue("a", "high", "doubtful"), issue("b", "low", "confirmed")])] == ["b", "a"]


def test_problems_raised_in_discussion_need_evidence_and_no_repeats(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    users, remarks = fake_visits(5)["users"], [{"name": "Ana", "step": 1, "text": "Two totals differ"}]
    swarm = Swarm(Script(), SETTINGS, "http://localhost/", "Book a repair", "", tmp_path)
    new = asyncio.run(swarm.raised(remarks, users, []))
    assert [(i["title"], i["raised"], i["votes"]["for"]) for i in new] == [("Real", True, ["Ana"])]  # the invented one had no real step
    assert asyncio.run(swarm.raised(remarks, users, [{"title": "real", "what_happened": ""}])) == [] == asyncio.run(swarm.raised([], users, []))


def test_garbled_answers_are_cleaned():
    garbled = """It dropped my request.','votes':[{'issue':1,'stance':'happened_to_me'}]}<|close|>junk"""
    text, votes = agents.panel.tidy(garbled, [])
    assert text == "It dropped my request." and [(v.issue, v.stance) for v in votes] == [(1, "happened_to_me")]
    assert agents.panel.tidy("Plain, honest 'text'.", []) == ("Plain, honest 'text'.", [])


def test_phone_tap_works_when_the_page_is_too_wide():
    html = """<div style="width:460px;height:600px">wide</div><input id=t type=time><div style="height:150px"></div><button data-ct=1 onclick="window.hits=(window.hits||0)+1">Add shift</button>
      <div style="height:900px"></div><button data-ct=2 onclick="window.bad=1">Under</button><div style="position:fixed;inset:0;display:none" id=cover></div>"""

    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            context = await browser.new_context(viewport={"width": 390, "height": 760}, is_mobile=True, has_touch=True)
            page = await context.new_page()
            await page.set_content('<meta name="viewport" content="width=device-width,initial-scale=1">' + html)
            v = agents.Visitor(SimpleNamespace(access=None), Persona(name="A", description="", device="mobile", keyboard_only=False))
            v.page = page
            await page.fill("#t", "09:00")
            await page.mouse.wheel(0, 600)
            await page.wait_for_timeout(300)
            said = await v.act(Action(**act("click", 1)))
            await page.evaluate("document.querySelector('#cover').style.display='block'")
            with pytest.raises(agents.BrowserError):
                await v.act(Action(**act("click", 2)))
            out = said, await page.evaluate("[window.hits,window.bad||0]")
            await browser.close()
            return out

    said, hits = asyncio.run(go())
    assert "Add shift" in said and hits == [1, 0]


def test_message_boxes_are_reported(site):
    async def go():
        async with agents.async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome")
            context = await browser.new_context()
            v = agents.Visitor(SimpleNamespace(url=site), Persona(name="A", description="", device="desktop", keyboard_only=False))
            context.on("dialog", v.on_dialog)
            page = await context.new_page()
            answers = await page.evaluate("[confirm('Save the rota?'),confirm('Delete everything?')]")
            await browser.close()
            return answers, v.boxes

    answers, boxes = asyncio.run(go())
    assert answers == [True, False] and "Save the rota?" in boxes[0]


def test_start_form_rules():
    http = TestClient(web.app, base_url="http://localhost")
    body = {"url": "http://localhost/demo/", "goal": "Book a repair", "permission": True}
    for bad, clue in ((dict(count=2), "between 3"), (dict(count=101), "100"), (dict(goal=""), "try to do"), (dict(sign_in="account", username="x"), "password")):
        res = http.post("/api/runs", json={**body, **bad})
        assert res.status_code == 400 and clue in res.json()["detail"]
    assert http.post("/api/runs/none/people", json={"people": 5}).status_code == 409


PAGE = """<title>T</title><style>.off{position:absolute;left:-400px;width:300px}.tab{height:30px}</style>
 <nav class=off><button>Closed menu item</button></nav><div style="height:0;overflow:hidden"><p>Folded answer</p></div>
 <button class=tab onclick="pic.alt='Settings screen';out.textContent='Learning rate 0.0002'">Settings</button><button>Dead</button>
 <div><label>Email address</label><input></div><div style="height:1500px"></div><h2>Example</h2><img id=pic alt="Data screen" width=300 height=200 src="data:image/gif;base64,R0lGODlhAQABAAAAACw="><p id=out>12 rows checked</p>
 <iframe width=300 height=200 srcdoc="<title>How to add data</title><video></video>"></iframe><p style="opacity:0">Fades in later</p><p style="visibility:hidden">Secret</p>"""


def test_people_are_given_the_whole_page_and_told_what_changed():
    async def work(v, page):
        first = await agents.observe(page)
        number = lambda label: next(int(c[1:c.index("]")]) for c in first["controls"] if f'"{label}"' in c)
        said = [await v.act(Action(do="click", target=number("Settings"), text=""))]
        second = await agents.observe(page)
        said.append(await v.act(Action(do="click", target=number("Dead"), text="")))
        third = await agents.observe(page)
        said.append(await v.act(Action(do="type", target=number("Email address"), text="a@b.c")))
        said.append(await v.act(Action(do="scroll_down", target=0, text="")))
        await page.wait_for_timeout(300)
        return first, agents.changes(first, second), agents.changes(second, third), said, await agents.observe(page), third

    first, settings, dead, said, scrolled, third = on_page(PAGE, work)
    everything = agents.describe(first, "http://x/")
    assert "[picture: Data screen]" in first["down"] and "Fades in later" in first["down"] and 'video "How to add data": not playing' in first["down"]
    assert not any(x in everything for x in ("Closed menu", "Folded", "Secret"))
    assert "Learning rate 0.0002 (further down the page)" in settings and "Settings screen" in settings and "12 rows" in settings.split("Gone")[1]
    assert dead == "Nothing on the page changed" and said[2] == "typed 'a@b.c' into \"Email address\""
    assert "Learning" not in agents.changes(third, scrolled)  # scrolling is not a change to the page
    seen = set()
    assert agents.fresh(first, seen) and not agents.fresh(first, seen)


def test_nobody_judges_a_page_that_is_still_blank():
    async def work(v, page):
        await agents.settle(page)
        return (await agents.observe(page))["text"]

    assert on_page("<div id=a></div><script>setTimeout(()=>a.textContent='Hello',1500)</script>", work) == "Hello"


def test_remarks_about_the_screen_size_or_said_before_are_dropped():
    wrong = ["More content below is not visible yet; I cannot confirm it.", "No live form yet; content may be below the fold.", "The button [10] is off screen and I can't confirm."]
    right = ["The total changed from £30 to £38 with no reason.", "Sign In gives no error message.", "The delivery cost is shown only on the last page."]
    assert all(agents.VIEW.search(x) for x in wrong) and not any(agents.VIEW.search(x) for x in right)
    assert agents.same_remark("Settings button has focus but no settings fields are visible", "Settings button [17] clicked again but no settings fields are visible")
    assert not agents.same_remark("The export button does nothing", "The export price is hidden")


def test_keyboard_people_go_straight_to_a_control():
    async def work(v, page):
        v.p.keyboard_only = True
        o = await agents.observe(page)
        number = lambda label: next(int(c[1:c.index("]")]) for c in o["controls"] if f'"{label}"' in c)
        return [await v.act(agents.KeyAction(do="tab_to", target=number(x), text="")) for x in ("Three", "Skipped")]

    there, never = on_page("<button>One</button><button>Two</button><button>Three</button><button tabindex=-1>Skipped</button>", work)

    async def choose(v, page):
        v.p.keyboard_only = True
        o = await agents.observe(page)
        said = await v.act(agents.KeyAction(do="tab_to", target=next(int(c[1:c.index("]")]) for c in o["controls"] if '"500"' in c), text=""))
        return said, await page.evaluate("document.querySelector(':checked').value")

    said, value = on_page("<button>One</button>" + "".join(f"<label><input type=radio name=n value={n} {'checked' * (n == 200)}>{n}</label>" for n in (200, 300, 500)), choose)
    assert value == "500" and "arrow keys" in said
    assert there == 'pressed Tab 3 times; focus is now on "Three"' and "never reached" in never


def test_jobs_nobody_could_finish_are_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)

    class Planner(Script):
        async def create(self, **kw):
            if kw["response_format"]["json_schema"]["name"] == "Realities":
                self.prompts.append(kw["messages"][1]["content"])
                out = {"jobs": [dict(job=1, why="Only a picture", possible=False), dict(job=2, why="Team link", possible=True)]}
                return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(out)))])
            return await super().create(**kw)

    script = Planner()
    swarm = Swarm(script, SETTINGS, "http://localhost/", "g", "", tmp_path)
    swarm.door = True
    asyncio.run(swarm.plan([dict(title="t", heading="Home", url="http://localhost/", text="x", controls=['[1] button "Sign in"'])]))
    assert [j.area for j in swarm.jobs] == ["Team", "First look"] and swarm.dropped == [{"task": "Try Shifts now", "why": "Only a picture"}] and "Nobody is signed in" in script.prompts[-1]
    phone, desk = (Persona(name="A", description="", device=d, keyboard_only=False) for d in ("mobile", "desktop"))
    a, b = swarm.jobs
    assert swarm.job_for(phone, [(phone, a), (desk, b)]) is b and swarm.job_for(phone, [(phone, a)]) is b
    assert agents.identity("Ana", "0412") != agents.identity("Bo", "0412") and "ana.0412.tester@example.com" in agents.identity("Ana", "0412")


def test_pictures_are_sent_and_a_provider_without_them_still_works(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    (tmp_path / "a.jpg").write_bytes(b"x")
    calls = []

    class Model(Script):
        fail = False

        async def create(self, **kw):
            sent = len(kw["messages"]) == 3
            calls.append(sent)
            if sent and self.fail:
                raise agents.openai.InternalServerError("down", response=httpx.Response(503, request=httpx.Request("POST", "http://x")), body=None)
            return await super().create(**kw)

    async def go():
        model = Model()
        brain = agents.Brain(model, SETTINGS)
        ask = lambda: brain.see("m", [{"role": "system", "content": "s"}, {"role": "user", "content": "On screen now:\n[1] button \"x\""}], agents.Step, "low", tmp_path / "a.jpg")
        await ask()
        model.fail = True
        await ask()
        await ask()
        return brain.pictures

    assert asyncio.run(go()) == {"seen": 1, "failed": 2} and calls == [True, True, False, False]


def test_menus_and_animated_words_are_told_apart():
    html = """<h1><span style="opacity:.9">Most</span> <span>AI</span> <span>knows</span></h1><button onclick="m.hidden=false">Menu</button><div id=m hidden><a href="/pricing">Pricing</a></div>
      <label><input type=radio name=a>200</label><footer><a href="/pricing">Pricing</a></footer>"""

    async def work(v, page):
        first = await agents.observe(page)
        await page.evaluate("document.querySelector('span').style.color='#ddd'")
        faded = await agents.observe(page)
        number = lambda label: next(int(c[1:c.index("]")]) for c in first["controls"] if f'"{label}"' in c)
        await v.act(Action(do="click", target=number("Menu"), text=""))
        second = await agents.observe(page)
        await v.act(Action(do="select", target=next(int(c[1:c.index("]")]) for c in second["controls"] if '"200"' in c), text="200"))
        return first, agents.changes(first, faded), agents.changes(faded, second), agents.changes(second, await agents.observe(page))

    first, fade, menu, radio = on_page(html, work)
    assert "# Most AI knows" in first["text"] and fade == "Nothing on the page changed" and 'link "Pricing"' in menu and '"200" ticked' in radio


def test_an_endless_answer_or_a_frozen_page_cannot_hang_a_test(site, tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "CALLS_PER_MINUTE", 100000)
    monkeypatch.setattr(agents, "ANSWER_LIMIT", 0.2)
    efforts = []

    class Slow(Script):
        async def create(self, **kw):
            efforts.append(kw["extra_body"]["reasoning_effort"])
            if efforts[-1] != "none":
                await asyncio.sleep(60)
            return await super().create(**kw)

    ask = agents.Brain(Slow(), SETTINGS).ask("m", [{"role": "system", "content": "s"}, {"role": "user", "content": "On screen now:\n[1] button"}], agents.Step, "low")
    assert asyncio.run(ask).thought == "ok" and efforts == ["low", "none"]

    async def frozen():
        real, v = asyncio.wait_for, agents.Visitor(None, Persona(name="A", description="", device="desktop", keyboard_only=False))
        v.take_in = lambda n: asyncio.sleep(60)
        monkeypatch.setattr(agents.asyncio, "wait_for", lambda work, limit: real(work, 0.1))
        with pytest.raises(agents.BrowserError):
            await v.look(1)

    asyncio.run(frozen())


def test_the_computer_is_kept_awake_only_during_a_test(monkeypatch):
    events = []
    monkeypatch.setattr(web.shutil, "which", lambda name: "/x/" + name)
    monkeypatch.setattr(web.subprocess, "Popen", lambda args: events.append(args[:2]) or SimpleNamespace(terminate=lambda: events.append("released"), wait=lambda: None))

    async def job():
        events.append("ran")
        raise ValueError

    with pytest.raises(ValueError):
        asyncio.run(web.awake(job()))
    assert events == [["/x/caffeinate", "-i"], "ran", "released"]
