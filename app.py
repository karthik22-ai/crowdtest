"""Local web server for CrowdTest. See README.md for how to run it."""
import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

import providers
import panel
from agents import MAX_PEOPLE, MIN_PEOPLE, Brain, RunError, Swarm, clean_url, explain, score
from export import standalone

ROOT = Path(__file__).parent
RUNS = ROOT / "runs"
RUNS.mkdir(exist_ok=True)
app = FastAPI(title="CrowdTest")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
jobs: dict[str, dict] = {}
tasks: set[asyncio.Task] = set()
swarms: dict[str, Swarm] = {}


class Door(BaseModel):
    url: str = Field(max_length=2000)
    sign_in: Literal["none", "account", "window"] = "none"
    login_url: str = Field("", max_length=2000)
    username: str = Field("", max_length=200)
    password: SecretStr = SecretStr("")  # kept in memory for the sign-in only, never saved
    permission: bool

    def login(self) -> dict | None:
        if self.sign_in == "none":
            return None
        return {"how": self.sign_in, "url": self.login_url.strip(), "username": self.username, "password": self.password.get_secret_value()}

    def check(self):
        if self.sign_in == "account" and not (self.username.strip() and self.password.get_secret_value()):
            raise HTTPException(400, "Enter the test account's username and password, or choose another way to sign in.")
        if not self.permission:
            raise HTTPException(400, "Confirm that you own this site or have permission to test it.")
        try:
            clean_url(self.url)
            if self.login_url.strip():
                clean_url(self.login_url)
        except RunError as e:
            raise HTTPException(400, str(e)) from e


class Start(Door):
    goal: str = Field("", max_length=500)
    whole_app: bool = False
    success: str = Field("", max_length=200)
    count: int = 5
    audience: str = Field("", max_length=600)
    baseline: str = Field("", max_length=20)


class Again(Door):
    problems: list[int] = Field(min_length=1, max_length=20)


class Question(BaseModel):
    name: str = Field(max_length=60)
    question: str = Field(min_length=2, max_length=500)


class More(BaseModel):
    people: int = Field(ge=1, le=MAX_PEOPLE)


def same_origin(request: Request):
    """Other websites must not be able to start, stop or delete tests from the person's browser."""
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "Use the CrowdTest page for this.")


def load_report(job_id: str, name: str = "report.json") -> dict:
    path = RUNS / job_id / name
    if not re.fullmatch(r"\d{8}-\d{6}", job_id) or not path.is_file():
        raise HTTPException(404, "This report no longer exists.")
    report = json.loads(path.read_text(encoding="utf-8"))
    return {"change": None, "count": len(report["users"]), "audience": "", "success": "", "stopped": False, "unread": [], "whole_app": False, "signed_in": False, "jobs": [],
            "coverage": None, "discussion": None, "verdict": None, "faults": [], **report}


async def work(job_id: str, body: Start, settings: providers.Settings, baseline: dict | None, visits: dict | None = None):
    job, folder = jobs[job_id], RUNS / job_id

    def emit(name, **changes):
        job["agents"].setdefault(name, {}).update(changes)

    login = None if visits else body.login()
    try:
        async with settings.client() as client:
            swarm = Swarm(client, settings, body.url, body.goal, body.success, folder, emit, body.count, body.audience, baseline, body.whole_app, login)
            swarms[job_id] = swarm
            swarm.stopping = job["stopping"]
            report = await (swarm.conclude(visits) if visits else swarm.run())
        report["id"] = job_id
        (folder / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        job.update(state="done", report=report)
    except Exception as e:
        logging.getLogger("uvicorn.error").error("Run failed", exc_info=e)
        saved = " The visits are saved: choose Make report below to finish." if (folder / "visits.json").is_file() else ""
        job.update(state="failed", error=explain(e) + saved)
    finally:
        swarms.pop(job_id, None)


@app.post("/api/runs")
async def start(request: Request, body: Start):
    same_origin(request)
    if not MIN_PEOPLE <= body.count <= MAX_PEOPLE:
        raise HTTPException(400, f"Choose between {MIN_PEOPLE} and {MAX_PEOPLE} people.")
    if body.whole_app:
        body.goal, body.success = body.goal.strip() or "Use every main feature of the app", ""
    elif len(body.goal.strip()) < 5:
        raise HTTPException(400, "Say what people should try to do.")
    body.check()
    baseline = load_report(body.baseline) if body.baseline else None
    settings = ready()
    job_id = time.strftime("%Y%m%d-%H%M%S")
    (RUNS / job_id).mkdir()
    return launch(job_id, body, settings, baseline)


@app.post("/api/runs/{job_id}/finish")
async def finish(job_id: str, request: Request):
    """Make the report for a test whose visits were saved but whose analysis failed."""
    same_origin(request)
    visits = load_report(job_id, "visits.json")
    if (RUNS / job_id / "report.json").is_file():
        raise HTTPException(409, "This report is already finished.")
    settings = ready()
    try:
        baseline = load_report(visits["baseline"]) if visits["baseline"] else None
    except HTTPException:
        baseline = None  # the earlier report was deleted since
    body = Start(url=visits["url"], goal=visits["goal"], success=visits["success"], permission=True, count=visits["count"], audience=visits["audience"])
    return launch(job_id, body, settings, baseline, visits)


def ready() -> providers.Settings:
    if any(j["state"] == "running" for j in jobs.values()):
        raise HTTPException(409, "Another test is still running. Wait for it to finish.")
    try:
        settings = providers.load()
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not settings.key:
        raise HTTPException(400, f"Add your free {settings.provider.name} key to the .env file first. See README.md.")
    return settings


def launch(job_id: str, body: Start, settings, baseline, visits=None) -> dict:
    return begin(job_id, work(job_id, body, settings, baseline, visits))


async def awake(job):
    """A Mac that falls asleep freezes the test, so it is kept awake until the test ends. Closing the lid still puts it to sleep."""
    tool = shutil.which("caffeinate")
    keeper = subprocess.Popen([tool, "-i", "-w", str(os.getpid())]) if tool else None
    try:
        await job
    finally:
        if keeper:
            keeper.terminate()
            keeper.wait()


def begin(job_id: str, job, **about) -> dict:
    jobs[job_id] = {"id": job_id, "state": "running", "stopping": False, "agents": {}, "report": None, "error": None, **about}
    task = asyncio.create_task(awake(job))
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return {"id": job_id}


@app.post("/api/reports/{job_id}/recheck")
async def recheck(job_id: str, request: Request, body: Again):
    """Send only the people who met these problems back to the app, to see whether a fix worked."""
    same_origin(request)
    report = load_report(job_id)
    picks = list(dict.fromkeys(body.problems))
    if not all(0 <= n < len(report["issues"]) for n in picks):
        raise HTTPException(400, "This problem is not in the report.")
    body.check()
    if report["signed_in"] and body.sign_in == "none":
        raise HTTPException(400, "These problems were met while signed in, so choose how to sign in.")
    return begin(job_id, again(job_id, body, ready(), picks), recheck=True)


async def again(job_id: str, body: Again, settings: providers.Settings, picks: list[int]):
    job, folder = jobs[job_id], RUNS / job_id

    def emit(name, **changes):
        job["agents"].setdefault(name, {}).update(changes)

    try:
        async with settings.client() as client:
            report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
            swarm = Swarm(client, settings, body.url, report["goal"], "", folder, emit, login=body.login())
            swarms[job_id] = swarm
            swarm.stopping = job["stopping"]
            report = await swarm.recheck(report, picks, time.strftime("%Y%m%d-%H%M%S"))
        (folder / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        job.update(state="done", report=read(job_id))
    except Exception as e:
        logging.getLogger("uvicorn.error").error("Re-test failed", exc_info=e)
        job.update(state="failed", error=explain(e) + " The report itself is unchanged.")
    finally:
        swarms.pop(job_id, None)


@app.post("/api/reports/{job_id}/ask")
async def ask(job_id: str, request: Request, body: Question):
    """Talk to one of the AI users about their visit."""
    same_origin(request)
    report = load_report(job_id)
    user = next((u for u in report["users"] if u["name"] == body.name), None)
    if not user:
        raise HTTPException(404, "This person is not in the report.")
    past = chats(job_id).get(user["name"], [])
    try:
        if busy := next(iter(swarms.values()), None):  # share its pacing, so both stay inside the free limit
            said = await panel.interview(busy.brain, report, user, body.question.strip(), past)
        else:
            settings = ready()
            async with settings.client() as client:
                said = await panel.interview(Brain(client, settings), report, user, body.question.strip(), past)
    except HTTPException:
        raise
    except Exception as e:
        logging.getLogger("uvicorn.error").error("Question failed", exc_info=e)
        raise HTTPException(502, explain(e)) from e
    if (RUNS / job_id).is_dir():  # it may have been deleted while they were thinking
        saved = chats(job_id)
        saved.setdefault(user["name"], []).append(said)
        (RUNS / job_id / "chats.json").write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
    return said


def chats(job_id: str) -> dict:
    path = RUNS / job_id / "chats.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


@app.get("/api/runs/{job_id}")
def status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "This test stopped when the app restarted. Start it again.")
    return jobs[job_id]


@app.post("/api/runs/{job_id}/stop")
def stop(job_id: str, request: Request):
    same_origin(request)
    if job_id not in jobs or jobs[job_id]["state"] != "running":
        raise HTTPException(404, "This test is not running.")
    jobs[job_id]["stopping"] = True
    if job_id in swarms:
        swarms[job_id].stopping = True
    return {"ok": True}


@app.post("/api/runs/{job_id}/people")
async def more_people(job_id: str, request: Request, body: More):
    same_origin(request)
    added = swarms[job_id].add(body.people) if job_id in swarms else 0
    if not added:
        raise HTTPException(409, f"Nobody can join now. People can join only while others are browsing, up to {MAX_PEOPLE} in all.")
    return {"added": added}


@app.post("/api/runs/{job_id}/signed-in")
def signed_in(job_id: str, request: Request):
    same_origin(request)
    if job_id not in swarms:
        raise HTTPException(404, "This test is not running.")
    swarms[job_id].signed_in = True
    return {"ok": True}


@app.get("/api/running")
def running():
    return next((j["id"] for j in jobs.values() if j["state"] == "running"), None)


@app.get("/api/reports")
def reports():
    out = []
    for folder in sorted(RUNS.iterdir(), reverse=True):
        path, visits = folder / "report.json", folder / "visits.json"
        if not path.is_file():
            if visits.is_file() and jobs.get(folder.name, {}).get("state") != "running":
                v = json.loads(visits.read_text(encoding="utf-8"))
                out.append(dict(id=folder.name, url=v["url"], goal=v["goal"], unfinished=True))
            continue
        r = json.loads(path.read_text(encoding="utf-8"))
        out.append(dict(id=r["id"], whole_app=r.get("whole_app", False), ready=(r.get("verdict") or {}).get("ready"), url=r["url"], goal=r["goal"], problems=len(r["issues"]), high=sum(i["severity"] == "high" for i in r["issues"]), **score(r["users"])))
    return out


@app.get("/api/reports/{job_id}")
def report(job_id: str):
    return read(job_id)


def read(job_id: str) -> dict:
    return {**load_report(job_id), "chats": chats(job_id)}


@app.delete("/api/reports/{job_id}")
def delete(job_id: str, request: Request):
    same_origin(request)
    if jobs.get(job_id, {}).get("state") == "running":
        raise HTTPException(409, "This test is still running.")
    load_report(job_id, "report.json" if (RUNS / job_id / "report.json").is_file() else "visits.json")
    shutil.rmtree(RUNS / job_id)
    return {"ok": True}


@app.get("/api/reports/{job_id}/download")
def download(job_id: str):
    return HTMLResponse(standalone(load_report(job_id), RUNS / job_id), headers={"content-disposition": f'attachment; filename="crowdtest-{job_id}.html"'})


@app.get("/shots/{job_id}/{name}")
def shot(job_id: str, name: str):
    path = RUNS / job_id / name
    if not re.fullmatch(r"\d{8}-\d{6}", job_id) or not re.fullmatch(r"[\w-]+\.jpg", name) or not path.is_file():
        raise HTTPException(404, "Screenshot not found.")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/")
def home():
    return FileResponse(ROOT / "static/index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"))
app.mount("/demo", StaticFiles(directory=ROOT / "demo", html=True))
