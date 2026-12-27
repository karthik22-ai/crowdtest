"""Turns a report into one HTML file that can be emailed or printed, screenshots included."""
import base64
from html import escape
from pathlib import Path

CSS = """body{font:17px/1.5 "Gill Sans",Optima,Candara,sans-serif;color:#1d2e25;max-width:860px;margin:40px auto;padding:0 24px}
h1{font-size:40px;line-height:1.1;margin:0 0 12px}h2{margin:40px 0 10px}h3{margin:0 0 4px;font-size:20px}article{border-top:2px solid #c5cdb9;padding:20px 0;break-inside:avoid}
img{max-width:340px;max-height:300px;border:1px solid #c5cdb9;border-radius:6px;display:block;margin-top:12px}.fix{border-left:4px solid #1a50b8;padding-left:12px}.high{color:#c22f22}.medium{color:#8a5300}
.soft{color:#56675c}td,th{text-align:left;padding:6px 18px 6px 0;vertical-align:top}"""
OUTCOMES = {"success": "Reached the goal", "claimed": "Says it worked", "gave_up": "Gave up", "ran_out": "Ran out of steps",
            "stopped": "Stopped before payment", "cut_short": "Test stopped early", "error": "Technical problem"}
READY = {"ready": "Ready for real customers", "minor_fixes": "Nearly ready: fix a few things first", "not_ready": "Not ready for real customers"}
RULINGS = {"confirmed": "Confirmed by the group", "doubtful": "Doubted by the group", "preference": "A preference, not a fault"}
CHECKED = {"seen": "Seen again in a fresh browser", "not_seen": "Could not be repeated in a fresh browser", "cannot_tell": "The repeat attempt was not conclusive"}
RETESTS = {"still": "Still there", "gone": "Not seen any more", "unsure": "Not clear"}
CHANGES = (("still", "Still there"), ("gone", "Not seen this time"), ("unchecked", "Not checked, because nobody reached that page"), ("new", "New"))


def standalone(r: dict, folder: Path) -> str:
    e = escape
    reached = sum(u["outcome"] in ("success", "claimed") for u in r["users"])
    out = [f"<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>CrowdTest report</title><style>{CSS}</style>",
           f"<h1>{reached} of {len(r['users'])} reached the goal</h1><p>Goal: {e(r['goal'])}<br>Website: {e(r['url'])}<br>Tested: {r['id'][:4]}-{r['id'][4:6]}-{r['id'][6:8]}</p>",
           "<p class='soft'>Visitors were AI users, not real people. They find confusing or broken steps; they do not predict real sales. Check each problem before acting on it.</p>"]
    if v := r.get("verdict"):
        out.append(f"<h2>The group's verdict: {READY[v['ready']]}</h2><p>{e(v['summary'])}</p>")
        if v["first"]:
            out.append(f"<h3>Fix first</h3><ol>{''.join(f'<li>{e(t)}</li>' for t in v['first'])}</ol>")
    if c := r.get("change"):
        out.append(f"<h2>Compared with the earlier test</h2><p>Reached the goal: {c['before']['reached']} of {c['before']['of']} before, {c['after']['reached']} of {c['after']['of']} now.</p>")
        out += [f"<h3>{label}</h3><ul>{''.join(f'<li>{e(t)}</li>' for t in c[key])}</ul>" for key, label in CHANGES if c[key]]
    out.append(f"<h2>{len(r['issues'])} problem{'' if len(r['issues']) == 1 else 's'}</h2>")
    for i in r["issues"]:
        proof = i["evidence"][0]
        shot = folder / proof["shot"]
        image = f"<img alt='Screen from the visit' src='data:image/jpeg;base64,{base64.b64encode(shot.read_bytes()).decode()}'>" if shot.is_file() else ""
        fix = f"<p class='fix'>Try this: {e(i['fix'])}</p>" if i["fix"] else ""
        votes = i.get("votes", {"for": [], "against": []})
        ruling = f"<p class='soft'>{RULINGS[i['ruling']]}, {len(votes['for'])} for and {len(votes['against'])} against. {e(i.get('why', ''))}</p>" if i.get("ruling") else ""
        if c := i.get("check"):
            ruling += f"<p class='soft'>{CHECKED[c['result']]}. {e(c['note'])}</p>"
        for t in i.get("retests", []):
            ruling += f"<p><b>Re-tested {t['when'][:4]}-{t['when'][4:6]}-{t['when'][6:8]}: {RETESTS[t['result']]}.</b> {e(t['tries'][0]['note'])}</p>"
        out.append(f"<article><h3>{e(i['title'])}</h3><p class='{i['severity']}'>{i['severity'].title()}, met by {len(i['users'])} of {len(r['users'])} people</p><p>{e(i['what_happened'])}</p>{ruling}{fix}"
                   f"{image}<p class='soft'>{e(proof['user'])}'s visit, step {proof['step']}</p></article>")
    if c := r.get("coverage"):
        rows = "".join(f"<tr><td>{e(s['name'])}</td><td>{s['people']}</td><td>{e(', '.join(s['untried'])) or 'Nothing'}</td></tr>" for s in c["screens"])
        out.append(f"<h2>What was covered</h2><p>{c['tried']} of {c['of']} controls on the mapped screens were tried.</p><table><tr><th>Screen</th><th>People</th><th>Nobody tried</th></tr>{rows}</table>")
    if r.get("faults"):
        out.append(f"<h2>Errors the site raised</h2><ul>{''.join(f'<li>{e(f["what"])} ({len(f["seen"])} people)</li>' for f in r['faults'])}</ul>")
    if talk := r.get("discussion"):
        out.append("<h2>What they said to each other</h2>")
        for n, room in enumerate(talk["rooms"], 1):
            said = "".join(f"<p><b>{e(m['name'])}{' to ' + e(m['to']) if m['to'] else ''}:</b> {e(m['text'])}</p>" for m in talk["messages"] if m["room"] == n)
            out.append(f"<h3>Group {n}: {e(', '.join(room['people']))}</h3>{said}")
    rows = "".join(f"<tr><td>{e(u['name'])}</td><td>{e(u.get('task', ''))}</td><td>{'Keyboard only' if u['keyboard_only'] else u['device'].title()}</td><td>{OUTCOMES.get(u['outcome'], '')}</td><td>{e(u['words'])}</td></tr>" for u in r["users"])
    out.append(f"<h2>The visitors</h2><table><tr><th>Name</th><th>Asked to</th><th>Device</th><th>Result</th><th>In their words</th></tr>{rows}</table></html>")
    return "".join(out)
