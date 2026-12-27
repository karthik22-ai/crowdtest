# CrowdTest

3 to 100 AI users try your web app or website in real browsers, then discuss what they found and give one verdict. You get a live view, step-by-step replays, ranked problems with votes and suggested fixes, a before/after comparison, and a report you can download as one file.

![AI users trying the practice app at the same time](docs/live.png)

[Run](#run) | [What it can test](#what-it-can-test) | [Architecture](#architecture) | [Workflow](#workflow) | [How it takes pictures](#how-it-takes-pictures) | [Limits](#limits)

## Run

You need Google Chrome, Python and [uv](https://docs.astral.sh/uv/). First time only, in this folder:

    uv venv .venv && uv pip install -p .venv/bin/python -r requirements.txt
    cp .env.example .env

Get a free key from https://build.nvidia.com and save it in `.env` as `NVIDIA_API_KEY=`. For OpenRouter, save `OPENROUTER_API_KEY=` and set `CROWDTEST_PROVIDER=openrouter`. Git ignores `.env`, so your key is not uploaded.

Then double-click `CrowdTest.command` on a Mac, or:

    .venv/bin/python -m uvicorn app:app --port 8770

Open http://localhost:8770.

## What it can test

- **The whole app**: a scout maps up to 14 screens, a planner writes up to 12 different jobs, and jobs nobody could finish are left out (the report says which and why). If the app has a sign-in and you give no account, people test the public pages, and the report says so.
- **One goal**: everyone tries the same thing.
- **Behind a sign-in**: give a test account, or sign in yourself in a window it opens (for codes and single sign-on). The password is kept in memory for the sign-in only.

It tests anything that opens in a web browser. It does not test iPhone, Android or desktop apps.

## Architecture

Everything runs on your computer except the AI model. Your browser shows the page, a small Python server runs the test, and the AI users work in hidden Chrome windows.

```mermaid
flowchart TB
  you(["You"]) --> page["CrowdTest page<br/>static/"]
  subgraph mac["Your computer"]
    page <--> server["Server<br/>app.py"]
    server --> swarm["Swarm: runs the whole test<br/>agents.py"]
    swarm --> signin["Sign-in and Scout<br/>access.py"]
    swarm --> people["AI users and Checkers<br/>agents.py"]
    swarm --> panel["Discussion and Judge<br/>panel.py"]
    people --> eyes["Eyes: reads each screen<br/>eyes.py"]
    people --> cover["Coverage: what nobody has tried<br/>coverage.py"]
    signin --> chrome["Chrome, driven by Playwright<br/>up to 20 private windows"]
    people --> chrome
    eyes --> chrome
    swarm --> runs[("runs/<br/>visits, pictures, report")]
    runs --> server
    swarm --> brain["Brain: every AI call<br/>at most 36 a minute"]
    panel --> brain
    people --> brain
  end
  chrome <--> site["The app being tested"]
  brain <--> model["Free AI model<br/>NVIDIA Build or OpenRouter"]
```

| File | What it does |
| --- | --- |
| `app.py` | Web server: starts and stops tests, serves reports, keeps a Mac awake during a test |
| `agents.py` | The swarm: planning, casting, the AI users, the analyst, checkers, fix advisor and comparer, and all AI calls |
| `eyes.py` | What a person can see on a screen, and what their last action changed |
| `access.py` | Signing in, and mapping the app's screens |
| `coverage.py` | Which screens and buttons have been tried |
| `panel.py` | Discussion, votes, judge, verdict, and talking to an AI user afterwards |
| `providers.py` | The free AI services and your settings from `.env` |
| `export.py` | The report as one file you can send |

## Workflow

```mermaid
flowchart TD
  start(["You give an address"]) --> login{"Needs a sign-in?"}
  login -- yes --> sign["Sign in once, share it with everyone"] --> scout
  login -- no --> scout["Scout maps up to 14 screens"]
  scout --> plan["Planner writes up to 12 jobs"]
  plan --> real["Realist drops jobs nobody could finish"]
  real --> cast["Director picks the people"]
  cast --> visit["AI users try the app, up to 20 at once"]
  visit --> done{"Job over, or stuck?"}
  done -- "yes, and something is untried" --> explore["Go to screens and buttons nobody has tried"]
  done -- "yes, and all is tried" --> around["Look around a little"]
  explore --> analyst["Analyst merges what they found"]
  around --> analyst
  analyst --> talk["AI users discuss and vote"]
  analyst --> check["Checkers repeat each problem in a fresh browser"]
  talk --> judge["Judge rules on each problem"]
  check --> judge
  judge --> report(["Verdict, ranked problems and suggested fixes"])
  report --> fix["You fix something"] --> again["Check if it's fixed"] --> report
```

The scout, planner and realist steps are for whole-app tests. With one goal, everyone tries the same thing.

### Who does what

1. **Scout** and **Director** map the app, plan jobs and pick the people. At least 40% use phones; about one in ten uses only a keyboard.
2. **AI users** browse alone, up to 20 at once. You can add more while they run. Each step they get the text and controls of the whole page, a picture of the screen, what any video is doing, and exactly what their last action changed. In whole-app tests, someone who finishes their job, or whose last three steps showed nothing new, goes on to screens and buttons nobody has tried. The report lists what was still missed.
3. **Analyst** merges duplicates into a list of problems.
4. **Discussion**: the same AI users meet in groups of about five, vote on each problem, answer each other and may change their minds. A vote counts only from someone who was on that screen.
5. **Checkers** try each problem again in a fresh browser (up to 12, most serious first) and mark it seen again, could not be repeated, or not conclusive.
6. **Judge** rules each problem confirmed, doubtful or a preference, and gives a verdict. Doubtful ones, and ones that could not be repeated, stay in the report, listed apart.
7. **Fix advisor** suggests a change for each; **Comparer** matches them with an earlier report if you choose **Test again and compare**.

Plain code keeps everyone on the tested site, never enters card details, never presses pay, delete or log out, records errors the app raises, checks links when nobody is signed in, and drops any problem without a real step behind it.

### What you get

| Problems, with votes and a repeat check | The discussion |
| --- | --- |
| ![A ranked problem with votes, the judge's reason and a suggested fix](docs/problems.png) | ![AI users discussing what they found](docs/discussion.png) |

## How it takes pictures

Every step of every visit starts with a picture of the screen, exactly as that person sees it. Pictures are taken by code in the test browser, not by the AI, so a replay shows what was really there.

```mermaid
sequenceDiagram
  participant U as AI user
  participant B as Chrome window
  participant E as Eyes
  participant D as runs/ folder
  participant A as AI model
  loop Up to 25 steps
    E->>B: Wait until the page stops loading and changing
    E->>B: Read the text, buttons, fields and videos of the whole page
    E->>E: Compare with the step before: what changed?
    B->>D: Save a picture of the visible screen (Name-step.jpg)
    D->>A: Send the picture and the text together
    alt The AI service cannot take the picture
      U->>A: Ask again with the text alone, and try pictures again after 90 seconds
    end
    A-->>U: What I think, any problem, what to do next
    U->>B: Click, type, scroll, go back or wait
  end
```

| On a computer | On a phone |
| --- | --- |
| 1200 x 760 | 390 x 760, with touch |
| ![Picture taken during a visit on a computer](docs/view-computer.jpg) | <img src="docs/view-phone.jpg" width="240" alt="Picture taken during a visit on a phone"> |

Pictures are used in four places:

1. **While browsing**, so the AI user sees layout, images and colours as well as text.
2. **On the live wall**, where each person's latest screen appears as they work.
3. **In the report**, as proof beside each problem, and in the step-by-step replay below.
4. **In the downloaded report**, where the pictures it needs are stored inside the one file.

![Replay of one step: the screen, what the person thought, what they did and what changed](docs/replay.png)

They are JPEG files in `runs/<test>/` on your computer, and deleting a report deletes them. Git ignores that folder. While a test runs, each picture is also sent to the AI provider.

As of 27 December 2026, NVIDIA's free service was refusing pictures with a temporary error in our tests, so those AI users worked from the page's text alone. The report says how many steps this affected.

## After a report

- **Check if it's fixed** sends only the people who met a problem (up to three each) back to try the same thing. You can give a different address, such as a test copy with the fix. The result is added to the same report.
- **Talk to** anyone in the People tab or a replay. They answer from their own visit and link to the steps they mean. Conversations are saved with the report.

Visits are saved before the analysis. If the AI service fails later, choose the unfinished test in the sidebar to make its report. If the test used a sign-in, its problems are then not tried again, because the sign-in is never saved.

## Limits

- On a Mac, CrowdTest stops the computer falling asleep while a test runs. Closing the lid still pauses it.
- Pictures depend on the AI provider. When it cannot take them, people go by the page's text alone, and the report says for how many steps.
- Each person signs up with their own made-up email, so testing a sign-up form creates real accounts on your site.
- Signed-in people share one account, so they can see each other's changes. Apps that allow only one session at a time will not work well.
- The free AI allows about 36 calls a minute, and often answers slowly: live tests took 23 to 28 minutes for 10 people and 44 for 20 (before problems were tried again). Checking a fix takes about 1 to 6 minutes. More than 20 has not been tried live, and 100 could take hours.
- A repeat attempt can fail for other reasons than a wrong report, such as a fault that comes and goes. Checkers also add and change data.
- In whole-app tests, "finished" is what the AI user reported.

## Test only what you own or have permission to test

Forms are really sent and data is really changed. Text and pictures of the app's screens go to the AI provider, which may use it to improve its models, so use a test copy without real customers' details.

## Check it

    .venv/bin/python -m pytest tests

Practice sites, each with 10 planted problems in an `ANSWER_KEY.md`: `demo/` (repair shop), `demo/harbour/` (restaurant) and `demo/app/` (staff rota app behind a sign-in). `demo/fixed/` is the repair shop repaired.

Reports are saved in `runs/` until you delete them. This app is for one person on one computer: it has no sign-in of its own, so do not put it on the public internet.
