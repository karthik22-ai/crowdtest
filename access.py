"""Gets into an app that needs a sign-in, and maps its screens so people can be given different jobs."""
import asyncio
import json
import re

from playwright.async_api import Error as BrowserError

from common import LEAVE, RISKY, RunError, heading, host

SECRET = 'input[type="password"]:visible'
WHO = ('input[type="email"]:visible, input[autocomplete="username"]:visible, input[name*="user" i]:visible, input[name*="email" i]:visible, '
       'input[id*="user" i]:visible, input[id*="email" i]:visible, input[name*="login" i]:visible')
MAP_LIMIT = 14


async def capture(context, page) -> dict:
    """The signed-in state, kept in memory only."""
    try:
        store = await page.evaluate("()=>({...sessionStorage})")
    except BrowserError:
        store = {}
    return {"state": await context.storage_state(indexed_db=True), "session": store, "host": await page.evaluate("location.host")}


async def with_account(browser, url: str, username: str, password: str) -> dict:
    """Fill in the login form with the test account. The password never reaches the AI, a file or an error message."""
    context = await browser.new_context(viewport={"width": 1200, "height": 760})
    try:
        page = await context.new_page()
        page.set_default_timeout(8000)
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        for _ in range(16):
            if await page.locator(f"{SECRET}, {WHO}").count():
                break
            await page.wait_for_timeout(250)
        if not await page.locator(f"{SECRET}, {WHO}").count():  # a home page: go to its login page first
            await page.get_by_text(re.compile(r"^\s*(log|sign) ?in\s*$", re.I)).first.click()
            await page.locator(f"{SECRET}, {WHO}").first.wait_for()
        if await page.locator(WHO).count():
            await page.locator(WHO).first.fill(username)
        elif await page.locator('input[type="text"]:visible').count():
            await page.locator('input[type="text"]:visible').first.fill(username)
        if not await page.locator(SECRET).count():  # some sites ask for the password on a second screen
            await page.keyboard.press("Enter")
            await page.locator(SECRET).first.wait_for()
        await page.locator(SECRET).first.fill(password)
        await page.locator(SECRET).first.press("Enter")
        for _ in range(60):
            await page.wait_for_timeout(250)
            try:
                if not await page.locator(SECRET).count():
                    break
            except BrowserError:
                continue  # between two pages
        else:
            raise RunError("The test account could not sign in: the login form is still showing. Check the details, or choose to sign in yourself.")
        await page.wait_for_timeout(1500)  # let the app store its session
        return await capture(context, page)
    except BrowserError:  # its text can contain what was typed, so it is dropped here
        raise RunError("CrowdTest could not use this login form. Check the login page address, or choose to sign in yourself.") from None
    finally:
        await context.close()


async def by_hand(playwright, url: str, ready, headless=False) -> dict:
    """Open a normal window where the person signs in. Suits codes, single sign-on and unusual forms."""
    try:
        browser = await playwright.chromium.launch(channel="chrome", headless=headless)
    except BrowserError as e:
        raise RunError("A Chrome window could not be opened for you to sign in.") from e
    try:
        context = await browser.new_context(no_viewport=True)
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        for _ in range(600):  # ten minutes
            if ready():
                return await capture(context, context.pages[-1])
            if not context.pages:
                break
            await asyncio.sleep(1)
        raise RunError("The sign-in was not finished, so the test did not start.")
    except BrowserError:
        raise RunError("The sign-in window was closed before you pressed I'm signed in.") from None
    finally:
        await browser.close()


async def restore(context, access: dict | None):
    """sessionStorage is not part of a saved browser state, so it is put back when the app first opens."""
    if access and access["session"]:
        await context.add_init_script(f"if(location.host==={json.dumps(access['host'])}&&!sessionStorage.__crowdtest){{for(const [k,v] of Object.entries({json.dumps(access['session'])}))sessionStorage.setItem(k,v);sessionStorage.__crowdtest='1'}}")


async def survey(page, url: str, observe: str, settle, emit) -> list[dict]:
    """Open the app's own links and menu buttons and note each different screen. Never follows delete, pay or log out."""
    found, seen, queue, queued = [], set(), [url], {url}
    await page.set_viewport_size({"width": 1200, "height": 3000})  # tall, so controls further down are mapped too

    async def note():
        await settle(page)
        if host(page.url) != host(url):
            return
        o = await observe(page)
        text = await page.evaluate("document.body.innerText.trim().replace(/\\n{2,}/g,'\\n').slice(0,2600)")
        key = (o["title"], heading(o), text[:300])
        if key not in seen:
            seen.add(key)
            found.append({"title": o["title"], "heading": heading(o), "url": page.url, "text": text, "controls": o["controls"][:40]})
            emit("Scout", state="working", found=len(found))
        for label, href in o["links"]:
            if host(href) == host(url) and href not in queued and not RISKY.search(label) and not LEAVE.search(label + href):
                queued.add(href)
                queue.append(href)

    while queue and len(found) < MAP_LIMIT:
        try:
            await page.goto(queue.pop(0), wait_until="domcontentloaded", timeout=15000)
            await note()
        except BrowserError:
            continue  # a download or a slow page
    menu = page.locator("nav button:visible, aside button:visible, [role=tab]:visible, [role=menuitem]:visible, header button:visible")
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        await settle(page)
        total = min(await menu.count(), 15)
    except BrowserError:
        total = 0
    for i in range(total):
        if len(found) >= MAP_LIMIT:
            break
        try:
            label = (await menu.nth(i).inner_text(timeout=2000)) or (await menu.nth(i).get_attribute("aria-label")) or ""
            if RISKY.search(label) or LEAVE.search(label):
                continue
            await menu.nth(i).click(timeout=3000)
            await note()
            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            await settle(page)
        except BrowserError:
            continue
    return found
