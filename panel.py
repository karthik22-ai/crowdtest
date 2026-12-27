"""The AI users meet after their visits, argue about what they found, and a judge rules on each problem.

They browse alone first, so nobody's visit is swayed. A vote counts only from someone who was on that screen.
"""
import asyncio
import logging
import re
from typing import Literal

import openai

from common import UNTRUSTED, RunError, Strict, journey, places

ROOM = 5
TOPICS = 12
log = logging.getLogger("uvicorn.error")


class Vote(Strict):
    issue: int
    stance: Literal["happened_to_me", "agree", "disagree", "did_not_see"]


class Opinion(Strict):
    message: str
    votes: list[Vote]
    new_problem: str
    new_step: int


class Reply(Strict):
    to: str
    message: str
    votes: list[Vote]
    new_problem: str
    new_step: int
    rating: int
    use_again: Literal["yes", "maybe", "no"]


class Ruling(Strict):
    issue: int
    ruling: Literal["confirmed", "doubtful", "preference"]
    severity: Literal["low", "medium", "high"]
    why: str


class Rulings(Strict):
    rulings: list[Ruling]


class Answer(Strict):
    answer: str
    steps: list[int]


class Verdict(Strict):
    ready: Literal["ready", "minor_fixes", "not_ready"]
    summary: str
    first: list[int]


MEMBER = UNTRUSTED + (
    "You are one of several people who each tried the same website alone, and you now meet to discuss it. Stay in character and speak in the first "
    "person, plainly, in at most three sentences. Speak only from your own visit, notes below. Vote on every numbered problem: happened_to_me; "
    "agree if you saw that screen and think it is a real fault; disagree if your visit shows it is wrong, a misunderstanding, or only a wish for "
    "something the site never offered; did_not_see if you were not there. Do not agree to be polite: a wrong problem wastes the owner's time. "
    "new_problem: a fault from your own visit that is not listed, or a fact you saw that contradicts what another screen or person showed, with both "
    "facts quoted; empty if none. new_step: the step of your visit that shows it, or 0. "
)
FIRST = "Say what mattered most to you and, if a listed problem looks wrong or worse than described, say so and why, with what you saw."
SECOND = (
    "You have now heard the others. Answer one of them by name in to: challenge, support or add a fact from your visit. Change your votes only if "
    "they gave you a good reason. rating: 1 to 5 for the website as you experienced it. use_again: whether you would use it again."
)
JUDGE = UNTRUSTED + (
    "You chair a group that tested a website. Rule on every numbered problem from the visit notes, the votes and the discussion. Facts from visits "
    "outweigh the number of votes. confirmed: the notes show a real fault or a real source of confusion, even if one person met it. doubtful: the "
    "notes contradict it, or it was a misreading, a side effect of another problem, or caused by the test itself, such as records testers added twice or the shared test account's name. preference: a wish or taste, not a "
    "fault. Some problems were tried again in a fresh browser: seen again is strong proof; not seen again counts against it unless the notes explain why it comes and goes. severity: high only if it stops people or could make them leave. why: one sentence naming the deciding fact."
)
CHAIR = UNTRUSTED + (
    "You give the group's final verdict on a website to its owner. ready: ready if nothing important is wrong, minor_fixes if people mostly manage, "
    "not_ready if important tasks fail. summary: three short plain sentences: what works, what fails, and what the group disagreed on if anything. "
    "first: numbers of up to three confirmed problems to fix first."
)


def rooms_of(users: list[dict]) -> list[list[dict]]:
    """Groups of about five. People with the same or neighbouring jobs sit together, because they saw the same screens."""
    order = list(dict.fromkeys(u.get("area", "") for u in users))
    users = sorted(users, key=lambda u: order.index(u.get("area", "")))
    k = max(1, round(len(users) / ROOM))
    return [users[len(users) * i // k:len(users) * (i + 1) // k] for i in range(k)]


def tidy(text: str, votes: list[Vote]) -> tuple[str, list[Vote]]:
    """The free model sometimes writes the rest of its answer inside the message. Keep the message, and read the votes from there."""
    parts = re.split(r"""['"]\s*,\s*['"](?:votes|new_problem|to|rating)['"]\s*:|<\|""", text, maxsplit=1)
    if len(parts) > 1 and not votes:
        votes = [Vote(issue=int(n), stance=s) for n, s in re.findall(r"""issue['"]\s*:\s*(\d+)\s*,\s*['"]stance['"]\s*:\s*['"](happened_to_me|agree|disagree|did_not_see)""", parts[1])]
    return re.sub(r"(\\n|\s)+$", "", parts[0]), votes


def witnesses(users: list[dict], issues: list[dict]) -> list[set]:
    """For each problem, who was on the screen where it was seen."""
    place = places(users)
    where = {(u["name"], s["n"]): place(s) for u in users for s in u["steps"]}
    been = {u["name"]: {place(s) for s in u["steps"]} for u in users}
    out = []
    for i in issues:
        spots = {where.get((e["user"], e["step"])) for e in i["evidence"]} - {None}
        out.append({n for n, p in been.items() if p & spots} | set(i["users"]))
    return out


def side(stance: str) -> str:
    return {"happened_to_me": "for", "agree": "for", "disagree": "against"}.get(stance, "")


def tally(issues: list[dict], seen: list[set], first: dict, last: dict) -> list[dict]:
    """Count the final votes of people who were there. Returns who changed their mind."""
    changed = []
    for n, issue in enumerate(issues, 1):
        votes = {"for": [], "against": []}
        for name in {**first, **last}:
            a, b = side(first.get(name, {}).get(n, "")), side(last.get(name, first.get(name, {})).get(n, ""))
            if name in seen[n - 1] and b:
                votes[b].append(name)
                if a and a != b:
                    changed.append({"name": name, "issue": issue["title"], "now": b})
        issue["votes"] = {k: sorted(v) for k, v in votes.items()}
    return changed


async def discuss(brain, users: list[dict], issues: list[dict], emit) -> dict:
    seen, covered, rooms = witnesses(users, issues), [0] * len(issues), []
    first, last, messages, raised = {}, {}, [], []
    taken = {u["name"]: {s["n"] for s in u["steps"]} for u in users}
    for people in rooms_of(users):
        names = {u["name"] for u in people}
        topics = sorted(sorted((n for n in range(len(issues)) if seen[n] & names), key=lambda n: (covered[n], n))[:TOPICS])
        for n in topics:
            covered[n] += 1
        rooms.append({"people": people, "topics": topics})

    def say(room, name, turn, text, to=""):
        messages.append({"room": room, "name": name, "turn": turn, "to": to, "text": text})
        emit("Discussion", state="working", messages=messages)

    def raise_new(u, o):
        text = tidy(o.new_problem, [])[0]
        if len(text) > 10:  # without a step of its own, point to where that visit ended
            raised.append({"name": u["name"], "step": o.new_step if o.new_step in taken[u["name"]] else max(taken[u["name"]]), "text": text})

    async def ask(u, extra, schema, listing):
        who = f"\n\nWho you are: {u['name']}. {u['description']}\nYou were asked to: {u['task']}\nHow it ended: {u['outcome']}. {u['words']}\n\nYour visit:\n{journey(u)[:9000]}"
        try:
            return await brain.ask(brain.settings.user_model, [{"role": "system", "content": MEMBER + (FIRST if schema is Opinion else SECOND) + who}, {"role": "user", "content": listing + extra}], schema, "low")
        except (RunError, openai.APIError) as e:
            log.warning("%s missed a turn in the discussion: %s", u["name"], type(e).__name__)
            return None

    async def meet(number, room):
        listing = "Problems on the table:\n" + ("\n".join(f"{n + 1}. {issues[n]['title']}: {issues[n]['what_happened']}" for n in room["topics"]) or "None were found. Say whether that matches your visit.")
        allowed = {n + 1 for n in room["topics"]}

        async def open_with(u):
            if o := await ask(u, "", Opinion, listing):
                text, votes = tidy(o.message, o.votes)
                first[u["name"]] = {v.issue: v.stance for v in votes if v.issue in allowed}
                raise_new(u, o)
                say(number, u["name"], 1, text)

        await asyncio.gather(*(open_with(u) for u in room["people"]))
        heard = [m for m in messages if m["room"] == number]
        names = {u["name"].lower(): u["name"] for u in room["people"]}

        async def answer(u):
            others = "\n".join(f"{m['name']}: {m['text']}" for m in heard if m["name"] != u["name"])
            if not others:
                return
            if r := await ask(u, f"\n\nYour earlier votes: {first.get(u['name'], {})}\n\nThe others said:\n{others}", Reply, listing):
                text, votes = tidy(r.message, r.votes)
                last[u["name"]] = {**first.get(u["name"], {}), **{v.issue: v.stance for v in votes if v.issue in allowed}}
                raise_new(u, r)
                to = names.get(r.to.strip().lower(), "")
                u["rating"], u["use_again"] = min(5, max(1, r.rating)), r.use_again
                say(number, u["name"], 2, text, "" if to == u["name"] else to)

        await asyncio.gather(*(answer(u) for u in room["people"]))

    await asyncio.gather(*(meet(n, r) for n, r in enumerate(rooms, 1)))
    changed = tally(issues, seen, first, last)
    emit("Discussion", state="done")
    return {"rooms": [{"people": [u["name"] for u in r["people"]], "topics": [issues[n]["title"] for n in r["topics"]]} for r in rooms],
            "messages": sorted(messages, key=lambda m: (m["room"], m["turn"])), "changed": changed, "raised": raised}


def tried_again(issue: dict) -> str:
    c = issue.get("check")
    return f"\n  Tried again in a fresh browser: {c['result'].replace('_', ' ')}. {c['note']}"[:400] if c else ""


async def rule(brain, users: list[dict], issues: list[dict], talk: dict):
    """The judge decides on each problem, twelve at a time. Nothing is deleted: doubtful ones are shown apart."""
    steps = {(u["name"], s["n"]): s for u in users for s in u["steps"]}

    async def part(start):
        lines, titles = [], set()
        for n, i in enumerate(issues[start:start + 12], start + 1):
            titles.add(i["title"])
            notes = "\n".join(f"  {e['user']} step {e['step']}: {s['thought']} {s['problem']} | did: {s['did']}"[:420] for e in i["evidence"][:5] if (s := steps.get((e["user"], e["step"]))))
            v = i.get("votes", {"for": [], "against": []})
            lines.append(f"{n}. [{i['severity']}] {i['title']}: {i['what_happened']}\n  For: {', '.join(v['for']) or 'nobody'}. Against: {', '.join(v['against']) or 'nobody'}.{tried_again(i)}\n{notes}")
        rooms = {n for n, r in enumerate(talk["rooms"], 1) if titles & set(r["topics"])}
        chat = "\n".join(f"{m['name']}{' to ' + m['to'] if m['to'] else ''}: {m['text']}" for m in talk["messages"] if m["room"] in rooms)[:14000]
        try:
            return (await brain.ask(brain.settings.lead_model, [{"role": "system", "content": JUDGE}, {"role": "user", "content": "\n\n".join(lines) + f"\n\nDiscussion:\n{chat}"}], Rulings, "low")).rulings
        except (RunError, openai.APIError):
            return []  # these stay in the report without a ruling

    for r in [r for p in await asyncio.gather(*(part(s) for s in range(0, len(issues), 12))) for r in p]:
        if 1 <= r.issue <= len(issues):
            issues[r.issue - 1].update(ruling=r.ruling, why=r.why, severity="low" if r.ruling == "preference" else r.severity)


async def verdict(brain, users: list[dict], issues: list[dict], talk: dict) -> dict | None:
    results = "\n".join(f"{u['name']}: {u['task']} -> {u['outcome']}; rating {u.get('rating', 'none')}" for u in users)
    listing = "\n".join(f"{n}. [{i['severity']}, {i.get('ruling') or 'not ruled'}] {i['title']}: {i['what_happened']}{tried_again(i)}" for n, i in enumerate(issues, 1)) or "None"
    chat = "\n".join(f"{m['name']}: {m['text']}" for m in talk["messages"])[:12000]
    try:
        v = await brain.ask(brain.settings.lead_model, [{"role": "system", "content": CHAIR}, {"role": "user", "content": f"Results:\n{results}\n\nProblems:\n{listing}\n\nDiscussion:\n{chat}"}], Verdict, "low")
    except (RunError, openai.APIError):
        return None
    first = [issues[n - 1]["title"] for n in dict.fromkeys(v.first) if 1 <= n <= len(issues) and issues[n - 1].get("ruling") in ("confirmed", "", None) and (issues[n - 1].get("check") or {}).get("result") != "not_seen"]
    return {"ready": v.ready, "summary": v.summary, "first": first[:3]}


INTERVIEW = UNTRUSTED + (
    "You tried a website and its owner now asks you about it. Stay in character and answer in the first person, plainly, in at most four sentences. Speak only from "
    "your own visit and what was said in your group, both below. If you did not see or try something, say so plainly instead of guessing. You may give your opinion, as an opinion. "
    "steps: up to three step numbers of your visit that show what you mean, or an empty list."
)


async def interview(brain, report: dict, user: dict, question: str, past: list[dict]) -> dict:
    """The owner asks one visitor something. Steps that do not exist are dropped, so every link leads somewhere."""
    talk = report.get("discussion") or {"rooms": [], "messages": []}
    room = next((n for n, r in enumerate(talk["rooms"], 1) if user["name"] in r["people"]), 0)
    said = "\n".join(f"{m['name']}: {m['text']}" for m in talk["messages"] if m["room"] == room)[:5000] or "There was no discussion."
    who = (f"\n\nWho you are: {user['name']}. {user['description']}\nYou were asked to: {user.get('task') or report['goal']}\nHow it ended: {user['outcome']}. {user['words']}"
           f"\n\nYour visit:\n{journey(user)[:12000]}\n\nYour group's discussion:\n{said}")
    before = "".join(f"The owner asked: {p['question']}\nYou answered: {p['answer']}\n\n" for p in past[-6:])
    a = await brain.ask(brain.settings.user_model, [{"role": "system", "content": INTERVIEW + who}, {"role": "user", "content": f"{before}The owner asks: {question}"}], Answer, "low")
    real = {s["n"] for s in user["steps"]}
    return {"question": question, "answer": tidy(a.answer, [])[0], "steps": [n for n in dict.fromkeys(a.steps) if n in real][:3]}
