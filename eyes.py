"""What a person can see: the whole page, what is on screen now, what pictures and videos show, and what an action changed."""
import asyncio
import base64
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError

from coverage import CONTROL, plain

# Runs in the page: numbers the controls, reads all text in three parts (on screen, above, below), and measures contrast and size.
OBSERVE = r"""() => {
 const W=innerWidth,H=innerHeight,css=new WeakMap(),style=e=>{let s=css.get(e);if(!s)css.set(e,s=getComputedStyle(e));return s};
 const rgb=c=>(c.match(/[\d.]+/g)||[0,0,0,0]).map(Number), lum=c=>{const f=c.slice(0,3).map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4});return .2126*f[0]+.7152*f[1]+.0722*f[2]};
 const contrast=e=>{const s=style(e);let b=e,bg;while(b){const cs=style(b);if(cs.backgroundImage!=='none')return null;const c=rgb(cs.backgroundColor);if(c.length<4||c[3]>.95){bg=c;break}b=b.parentElement}
  const a=lum(rgb(s.color)),d=lum(bg||[255,255,255]);return (Math.max(a,d)+.05)/(Math.min(a,d)+.05)};
 // Where something is: 'now', 'up' or 'down'. Null when nobody could scroll to it, such as a closed menu.
 const zone=e=>{const r=e.getBoundingClientRect();if(r.width<3||r.height<3||!e.checkVisibility({visibilityProperty:true}))return null;
  let z='now';for(let p=e;p&&p!==document.body&&style(p).position!=='fixed';p=p.parentElement){const q=p.parentElement;if(!q||q===document.body||q===document.documentElement)break;const s=style(q);
   if(s.overflowX==='visible'&&s.overflowY==='visible')continue;const b=q.getBoundingClientRect();if(b.width<3||b.height<3)return null;
   const roll=v=>v==='auto'||v==='scroll';
   if(r.right<=b.left+1||r.left>=b.right-1){if(!roll(s.overflowX))return null;return 'side'}
   if(r.top>=b.bottom-1){if(!roll(s.overflowY))return null;z='down'}else if(r.bottom<=b.top+1){if(!roll(s.overflowY))return null;z='up'}}
  if(r.right<=0)return null;if(r.left>=W)return document.documentElement.scrollWidth>W+5?'side':null;
  if(z==='now')z=r.bottom<=0?'up':r.top>=H?'down':'now';
  // Many pages fade parts in as they scroll into view, so see-through counts as hidden only on screen.
  if(z==='now'&&(+style(e).opacity<.05||!e.checkVisibility({opacityProperty:true})))return null;return z};
 const near=e=>{if(!/INPUT|SELECT|TEXTAREA/.test(e.tagName)||/submit|button|checkbox|radio/.test(e.type))return '';let p=e;for(let i=0;i<3&&(p=p.parentElement);i++){if(p.querySelectorAll('input:not([type=hidden]),select,textarea').length>1)break;const l=p.querySelector('label');if(l&&l.innerText.trim())return l.innerText;const b=p.previousElementSibling;if(b&&b.innerText&&b.innerText.trim().length<50&&!b.querySelector('input,select,textarea,button'))return b.innerText}return ''};
 const by=e=>(e.getAttribute('aria-labelledby')||'').split(/\s+/).map(i=>i&&document.getElementById(i)?.innerText||'').join(' ').trim();
 const tidy=s=>(s||'').trim().replace(/\s+/g,' ').slice(0,90);
 const name=e=>tidy(e.getAttribute('aria-label')||by(e)||(e.labels&&e.labels[0]&&e.labels[0].innerText)||(e.tagName==='INPUT'&&/submit|button/.test(e.type)?e.value:'')||(e.tagName==='SELECT'||e.tagName==='INPUT'?'':e.innerText)||e.placeholder||e.title||e.querySelector?.('img')?.alt||e.querySelector?.('svg title')?.textContent);
 document.querySelectorAll('[data-ct]').forEach(e=>e.removeAttribute('data-ct'));
 const modal=[...document.querySelectorAll('dialog:modal,[aria-modal=true]')].filter(e=>zone(e)==='now').at(-1), reach=(e,z)=>z&&(!modal||modal.contains(e)||z==='now');
 // Tabs, menus and similar groups properly let Tab reach one item and arrow keys reach the rest.
 const arrows=e=>{if(e.tabIndex>=0||!e.matches('[role=tab],[role=radio],[role=option],[role^=menuitem],[role=treeitem],[role=gridcell],[role=toolbar] *'))return false;
  const g=e.closest('[role=tablist],[role=radiogroup],[role=listbox],[role=menu],[role=menubar],[role=tree],[role=grid],[role=toolbar]');return !!g&&(g.tabIndex>=0||[...g.querySelectorAll('*')].some(c=>c.tabIndex>=0))};
 const parts={now:[],side:[],down:[],up:[]},checks=[],links=[];let n=0;
 for(const e of document.querySelectorAll('*')){
  const native=e.matches('a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=menuitem],[role=tab],[onclick]')||(e.tabIndex>=0&&e.hasAttribute('tabindex'));
  if(!native&&!(style(e).cursor==='pointer'&&e.parentElement&&style(e.parentElement).cursor!=='pointer'&&!e.closest('a,button,label')))continue;
  if(e.type==='hidden')continue;const z=zone(e);if(!reach(e,z))continue;const r=e.getBoundingClientRect();
  if(z==='now'){const top=document.elementFromPoint(Math.min(W-1,Math.max(0,r.x+r.width/2)),Math.min(H-1,Math.max(0,r.y+r.height/2)));
   if(top&&!e.contains(top)&&!top.contains(e)&&!(e.labels&&[...e.labels].some(l=>l.contains(top))))continue}
  let label=name(e);const notes=z==='up'?['further up the page']:z==='down'?['further down the page']:z==='side'?['off to the side']:[],beside=tidy(near(e)),loose=beside&&!(e.labels&&e.labels.length)&&!e.getAttribute('aria-label')&&!by(e);
  if(loose)label=beside;e.setAttribute('data-ct',++n);e.setAttribute('data-ct-name',label);
  if(e.tagName==='A'&&/^https?:/.test(e.href))links.push([label,e.href]);
  if(!label){notes.push('no label, just an icon or empty control');checks.push(`Control with no label (${e.tagName.toLowerCase()}, ${Math.round(r.width)}x${Math.round(r.height)} px)`)}
  else if(loose)checks.push(`Field label not connected to its field, so screen readers miss it: "${label}"`);
  if(e.type==='radio'&&e.name&&!e.checked)notes.push('keyboard: Tab to its group, then arrow keys');if(arrows(e))notes.push('reached with Tab to its group, then arrow keys');else if(e.tabIndex<0&&![...e.querySelectorAll('a[href],button,input,select,textarea,[tabindex]')].some(c=>c.tabIndex>=0&&!c.disabled)){notes.push('not reachable by keyboard');checks.push(`Cannot be reached by keyboard: "${label||'unlabelled control'}"`)}
  if(r.width<24&&r.height<24&&!/checkbox|radio/.test(e.type||''))notes.push(`small, ${Math.round(r.width)}x${Math.round(r.height)} px`);
  if(e.type==='checkbox'&&e.defaultChecked)checks.push(`Checkbox already ticked for the visitor: "${label}"`);if(e.disabled)notes.push('disabled');if(e.required)notes.push('required');if(e===document.activeElement)notes.push('HAS FOCUS');
  if(e.type==='submit'&&e.form)notes.push('sends the form');
  let kind=e.tagName==='A'?'link':e.tagName==='SELECT'?'dropdown':e.tagName==='TEXTAREA'?'text field':e.tagName==='INPUT'?(/checkbox|radio/.test(e.type)?e.type:/submit|button/.test(e.type)?'button':`${e.type} field`):e.getAttribute('role')==='tab'?'tab':'button';
  let state='';if(/checkbox|radio/.test(e.type||''))state=e.checked?'ticked':'not ticked';else if(e.tagName==='SELECT')state=`selected "${e.selectedOptions[0]?.text||''}"; options: ${[...e.options].slice(0,12).map(o=>o.text).join(', ')}`;else if('value'in e&&/INPUT|TEXTAREA/.test(e.tagName)&&!/submit|button/.test(e.type))state=e.type==='password'?(e.value?'filled':'empty'):(e.value?`contains "${e.value.slice(0,120)}${e.value.length>120?'..." (longer than shown here)':'"'}`:'empty'+(e.placeholder&&e.placeholder!==label?`, grey hint "${e.placeholder.slice(0,60)}"`:''));
  if(/true/.test(e.getAttribute('aria-pressed')||e.getAttribute('aria-selected')||e.getAttribute('aria-checked')||''))notes.push('selected');
  if(/true|false/.test(e.getAttribute('aria-expanded')||''))notes.push(e.getAttribute('aria-expanded')==='true'?'open':'closed');
  parts[z].push(`[${n}] ${kind} "${label}"${state?' '+state:''}${notes.length?' ('+notes.join('; ')+')':''}`)}
 const text={now:[],up:[],down:[],side:[]},heads=[],w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT|NodeFilter.SHOW_ELEMENT);let t,f=0,last={};
 // Words of one sentence are often separate pieces, so pieces of the same block are joined.
 const block=e=>{while(e.parentElement&&e.tagName!=='BUTTON'&&/^(inline|contents)/.test(style(e).display))e=e.parentElement;return e};
 while(t=w.nextNode()){
  if(t.nodeType===1){if(!/^(IMG|VIDEO|IFRAME|CANVAS)$/i.test(t.tagName))continue;const z=zone(t);if(!reach(t,z))continue;const r=t.getBoundingClientRect();if(r.width<90||r.height<50)continue;
   if(t.tagName==='IMG')text[z].push(`[picture: ${tidy(t.alt)||'no description, file '+(t.currentSrc||'').split(/[?#]/)[0].split('/').pop().slice(-40)}]`);
   else if(t.tagName==='VIDEO')text[z].push(`[video${tidy(t.title||t.getAttribute('aria-label'))?' "'+tidy(t.title||t.getAttribute('aria-label'))+'"':''}: ${t.ended?'finished':t.paused?'not playing':'playing now'}, ${Math.round(t.currentTime)} of ${Math.round(t.duration)||'?'} seconds]`);
   else if(t.tagName==='IFRAME'){t.setAttribute('data-ct-frame',++f);text[z].push(`[[frame ${f}]]`)}else text[z].push('[a drawing or chart]');continue}
  const e=t.parentElement,s=t.textContent.trim().replace(/\s+/g,' ');if(!s||/SCRIPT|STYLE|NOSCRIPT|OPTION/.test(e.tagName))continue;const z=zone(e);if(!reach(e,z))continue;
  const h=e.closest('h1,h2,h3,h4');if(h&&heads.at(-1)?.e!==h)heads.push({e:h,s:tidy(h.innerText),m:!modal||modal.contains(h)});
  const c=contrast(e),pale=c!==null&&c<3;if(pale)checks.push(`Pale text ${c.toFixed(1)}:1: "${s.slice(0,80)}"`);const b=block(e),note=pale?` (pale text ${c.toFixed(1)}:1)`:'',a=text[z];
  if(last.b===b&&last.z===z&&a.length&&a.at(-1).length<600){a[a.length-1]=a.at(-1).replace(/ \(pale text [\d.]+:1\)$/,'')+' '+s.slice(0,600)+note}else a.push((h?'# ':'')+s.slice(0,600)+note);last={b,z}}
 const cut=(a,m)=>{const s=a.join('\n');return s.length>m?s.slice(0,m)+'\n(more text here that is not listed)':s};
 return {title:document.title,heading:(heads.find(h=>h.m)||heads[0])?.s||'',headings:heads.map(h=>h.s),controls:[...parts.now.slice(0,60),...parts.side.slice(0,20),...parts.down.slice(0,50),...parts.up.slice(0,30)],links,
  text:cut(text.now,4000),down:cut([...text.side,...text.down],10000),up:cut(text.up,6000),checks,above:text.up.length>0,below:text.down.length>0}}"""

# How much a person could read right now, so nobody judges a page that is still blank or fading in.
READABLE = r"""()=>{let n=0;if(!document.body)return 0;const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let t;while(t=w.nextNode()){const e=t.parentElement,s=t.textContent.trim();if(!s||/SCRIPT|STYLE|NOSCRIPT/.test(e.tagName))continue;
 const r=e.getBoundingClientRect();if(r.bottom<=0||r.top>=innerHeight||r.width<3||!e.checkVisibility({visibilityProperty:true,opacityProperty:true}))continue;let o=1;for(let p=e;p;p=p.parentElement)o*=+getComputedStyle(p).opacity;if(o>.5)n+=s.length}return n}"""

FRAME = r"""()=>{const v=document.querySelector('video'),t=document.title.slice(0,80);if(v)return `video "${t}": ${v.ended?'finished':v.paused?'not playing':'playing now'}, ${Math.round(v.currentTime)} of ${Math.round(v.duration)||'?'} seconds`;
 return `embedded page "${t}": ${(document.body?.innerText||'').trim().replace(/\s+/g,' ').slice(0,300)}`}"""


async def settle(page):
    """Wait for styles, scripts and fade-ins, so nobody reacts to a half-loaded page."""
    try:
        await page.wait_for_load_state("load", timeout=8000)
    except BrowserError:
        pass  # slow trackers or videos: carry on with what is there
    before = -1
    for _ in range(24):  # up to six seconds, but usually about half a second
        await page.wait_for_timeout(250)
        try:
            now = await page.evaluate(READABLE)
        except BrowserError:
            continue  # between two pages
        if now and now == before:
            return
        before = now


async def observe(page) -> dict:
    """Everything OBSERVE reads, with embedded pages and players filled in."""
    o = await page.evaluate(OBSERVE)

    async def inside(frame):
        return await (await frame.content_frame()).evaluate(FRAME)

    for frame in await page.query_selector_all("[data-ct-frame]"):
        mark = f"[[frame {await frame.get_attribute('data-ct-frame')}]]"
        try:
            says = await asyncio.wait_for(inside(frame), 2)
        except (BrowserError, AttributeError, asyncio.TimeoutError):
            says = "embedded page that could not be read"
        for part in ("text", "up", "down"):
            o[part] = o[part].replace(mark, f"[{says}]")
    return o


def describe(o: dict, url: str) -> str:
    parts = [f"Page: {o['title']} ({urlsplit(url).path or '/'})", "Visible text:", o["text"] or "(no text on this part of the page)"]
    if o["down"]:
        parts += ["\nFurther down the same page:", o["down"]]
    if o["up"]:
        parts += ["\nFurther up the same page:", o["up"]]
    return "\n".join(parts) + "\n\nControls:\n" + ("\n".join(o["controls"]) or "none")


PLACE = re.compile(r"^(further (up|down) the page|off to the side|HAS FOCUS)$")


def items(o: dict) -> list[tuple[str, str]]:
    """Each thing on the page and where it is. Moving the screen or the focus, or text fading in, does not make a thing new."""
    out = []
    for part, where in (("text", ""), ("down", " (further down the page)"), ("up", " (further up the page)")):
        out += [(re.sub(r" \(pale text [\d.]+:1\)", "", line), where) for line in o[part].splitlines() if line and not line.startswith("(more text")]
    for c in o["controls"]:
        body, _, notes = re.sub(r"^\[\d+\] ", "", c).partition(" (")
        kept = [n for n in notes.rstrip(")").split("; ") if n and not PLACE.match(n)]
        out.append((body + (f" ({'; '.join(kept)})" if kept else ""), " (further down the page)" if "further down" in notes else " (further up the page)" if "further up" in notes else ""))
    return out


def changes(before: dict, after: dict) -> str:
    """What an action did to the page, in words. Counts repeats, so a menu that opens with links the footer also has is noticed."""
    def extra(a, b):
        more, out = Counter(k for k, _ in a) - Counter(k for k, _ in b), []
        for k, where in a:  # what is on screen comes first
            if more[k] > 0:
                more[k] -= 1
                out.append(k[:140] + where)
        return out

    old, new = items(before), items(after)
    came, went = extra(new, old), extra(old, new)
    if not came and not went:
        return "Nothing on the page changed"
    say = lambda things, most: "; ".join(things[:most]) + (f"; and {len(things) - most} more" if len(things) > most else "")
    return " ".join(filter(None, [f"New on the page: {say(came, 8)}." if came else "", f"Gone: {say(went, 3)}." if went else ""]))


def fresh(o: dict, seen: set[str]) -> bool:
    """True when this screen shows this person anything new. Counting numbers do not count."""
    focus = [f"focus {m[2]}" for c in o["controls"] if "HAS FOCUS" in c and (m := CONTROL.match(c))]
    now = {plain(k) for k, _ in items(o)} | set(focus)
    new = now - seen
    seen |= now
    return bool(new)


# Remarks about how much of the page fits on the screen say nothing about the website.
VIEW = re.compile(r"below the fold|(content|text|more)( is| may be| further)? below\b|visible text ends|(not|n't) (visible|on screen|shown|seen)( \w+)? yet|(is|are|be|currently) off.?screen|cut off at the bottom|there is more (above|below)", re.I)


def same_remark(a: str, b: str) -> bool:
    x, y = ({w for w in re.findall(r"[a-z]{4,}", t.lower())} for t in (a, b))
    return a.strip() == b.strip() or (min(len(x), len(y)) >= 4 and len(x & y) / min(len(x), len(y)) >= .7)


def picture(path: Path) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()}}
