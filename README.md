# CrowdTest

3 to 100 AI users try your web app or website in real browsers, then discuss what they found and give one verdict. You get a live view, step-by-step replays, ranked problems with votes and suggested fixes, a before/after comparison, and a report you can download as one file.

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

## The swarm

1. **Scout** and **Director** map the app, plan jobs and pick the people. At least 40% use phones; about one in ten uses only a keyboard.
2. **AI users** browse alone, up to 20 at once. You can add more while they run. Each step they get the text and controls of the whole page, a picture of the screen, what any video is doing, and exactly what their last action changed. In whole-app tests, someone who finishes their job, or whose last three steps showed nothing new, goes on to screens and buttons nobody has tried. The report lists what was still missed.
3. **Analyst** merges duplicates into a list of problems.
4. **Discussion**: the same AI users meet in groups of about five, vote on each problem, answer each other and may change their minds. A vote counts only from someone who was on that screen.
5. **Checkers** try each problem again in a fresh browser (up to 12, most serious first) and mark it seen again, could not be repeated, or not conclusive.
6. **Judge** rules each problem confirmed, doubtful or a preference, and gives a verdict. Doubtful ones, and ones that could not be repeated, stay in the report, listed apart.
7. **Fix advisor** suggests a change for each; **Comparer** matches them with an earlier report if you choose **Test again and compare**.

Plain code keeps everyone on the tested site, never enters card details, never presses pay, delete or log out, records errors the app raises, checks links when nobody is signed in, and drops any problem without a real step behind it.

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
