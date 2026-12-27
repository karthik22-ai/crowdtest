const $ = i => document.getElementById(i);
const OUT = {browsing: "Browsing", success: "Reached the goal", claimed: "Says it worked", gave_up: "Gave up", ran_out: "Ran out of steps", stopped: "Stopped before payment", error: "Technical problem", cut_short: "Test stopped early", waiting: "Waiting for a browser", checking: "Trying to repeat it", seen: "Seen again", not_seen: "Not seen", cannot_tell: "Could not tell"};
const CHECK = {seen: "Seen again in a fresh browser", not_seen: "Could not be repeated in a fresh browser", cannot_tell: "Repeat attempt not conclusive"}, RETEST = {still: "Still there", gone: "Not seen any more", unsure: "Not clear"};
const READY = {ready: "Ready for real customers", minor_fixes: "Nearly ready: fix a few things first", not_ready: "Not ready for real customers"};
const DOOR = "This app has a sign-in, and these people have no account, so they mostly test the public pages. To test inside it, start again and choose a test account under \"Does it need a sign-in?\"";
const good = u => ["success", "claimed"].includes(u.outcome);
let rep, who, at, run = 0, base = "", current = "", tab = "Verdict", known = [];

const el = (tag, text, cls) => { const e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; };
const box = (tag, cls, ...kids) => { const e = el(tag, null, cls); e.append(...kids.filter(Boolean)); return e; };
const btn = (text, cls, f) => { const b = el("button", text, cls); b.type = "button"; b.onclick = f; return b; };
const list = (tag, items) => box(tag, "", ...items.map(x => el("li", x)));
const people = n => `${n} ${n === 1 ? "person" : "people"}`;
const shot = (id, n) => `/shots/${id}/${n}`;
const when = i => new Date(+i.slice(0, 4), i.slice(4, 6) - 1, +i.slice(6, 8), +i.slice(9, 11), +i.slice(11, 13)).toLocaleString([], {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});

function show(id) { for (const s of ["setup", "live", "report"]) $(s).hidden = s !== id; $("running").hidden = !current || id === "live"; mark(id === "report" ? rep.id : ""); scrollTo(0, 0); }
function mark(id) { document.querySelectorAll("#past button").forEach(b => b.dataset.id === id ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")); }
function fail(m) { $("error").textContent = m; $("error").hidden = false; show("setup"); }
async function api(url, body, method) {
  let r;
  try { r = await fetch(url, body || method ? {method: method || "POST", headers: {"content-type": "application/json"}, body: body && JSON.stringify(body)} : undefined); }
  catch { throw Error("The CrowdTest app is not responding. Check that it is still running."); }
  const j = await r.json().catch(() => null);
  if (!r.ok) throw Error(typeof j?.detail === "string" ? j.detail : "Check what you entered, then try again.");
  return j;
}

/* Setup */
const scope = () => document.querySelector("[name=scope]:checked").value;
function refresh() {
  const app = scope() === "app", how = $("signin").value, n = +$("size").value || 0;
  $("successrow").hidden = app; $("goal").required = !app;
  $("goallabel").textContent = app ? "Anything they should focus on? (optional)" : "What should they try to do?";
  $("goal").placeholder = app ? "Adding shifts and time off" : "Sign up and book a demo";
  $("account").hidden = how !== "account"; $("loginrow").hidden = how === "none"; $("username").required = $("password").required = how === "account";
  $("time").textContent = `Roughly ${Math.round((12 + n * 1.7) / 5) * 5} minutes on the free AI, sometimes longer. You can add people while it runs.`;
}
$("form").oninput = refresh;
document.querySelectorAll("[data-by]").forEach(b => b.onclick = () => { $("size").value = Math.min(100, Math.max(3, (+$("size").value || 0) + +b.dataset.by)); refresh(); });
function clearBase() { base = ""; $("base").hidden = true; }
$("nobase").onclick = clearBase;
$("new").onclick = () => { clearBase(); $("error").hidden = true; show("setup"); };
$("running").onclick = () => show("live");
$("demo").onclick = () => {
  clearBase(); $("url").value = location.origin + "/demo/app/index.html"; document.querySelector("[name=scope][value=app]").checked = true;
  $("signin").value = "account"; $("username").value = "dana@shiftwell.test"; $("password").value = "demo-rota-2027"; $("audience").value = "Cafe managers and shift staff"; $("goal").value = ""; $("loginurl").value = ""; refresh();
};
function compareWith(r) {
  base = r.id; $("url").value = r.url; $("goal").value = r.goal; $("success").value = r.success || ""; $("size").value = r.count; $("audience").value = r.audience || "";
  document.querySelector(`[name=scope][value=${r.whole_app ? "app" : "goal"}]`).checked = true; $("signin").value = r.signed_in ? "account" : "none"; $("permission").checked = false; $("error").hidden = true;
  $("basetext").textContent = `This test will be compared with the one from ${when(r.id)}. Change the address if the new version is somewhere else.`; $("base").hidden = false; refresh(); show("setup");
}
$("form").onsubmit = async e => {
  e.preventDefault(); $("error").hidden = true; $("go").disabled = true;
  try {
    const {id} = await api("/api/runs", {url: $("url").value, goal: $("goal").value, success: $("success").value, permission: $("permission").checked, count: +$("size").value, audience: $("audience").value, baseline: base,
      whole_app: scope() === "app", sign_in: $("signin").value, login_url: $("loginurl").value, username: $("username").value, password: $("password").value});
    $("password").value = ""; follow(id, ++run);
  } catch (x) { fail(x.message); } finally { $("go").disabled = false; }
};

/* Live test */
async function follow(id, me) {
  current = id; $("wall").replaceChildren(); $("talk").replaceChildren(); $("talk").hidden = true; $("liveerror").hidden = true; show("live");
  let miss = 0;
  while (me === run) {
    let j;
    try { j = await api("/api/runs/" + id); miss = 0; } catch (x) { if (++miss > 3) { current = ""; return fail(x.message); } await pause(1500); continue; }
    live(j);
    if (j.state !== "running") {
      const watching = !$("live").hidden; current = ""; $("running").hidden = true; await reports();
      if (j.state === "failed") { if (!j.recheck) return fail(j.error); try { open(await api("/api/reports/" + id), "Problems"); } catch {} $("reporterror").textContent = j.error; $("reporterror").hidden = false; return; }
      clearBase(); if (watching) open(j.report, j.recheck ? "Problems" : "Verdict"); return;
    }
    await pause(1000);
  }
}
const pause = ms => new Promise(r => setTimeout(r, ms));
function live(j) {
  const a = j.agents, seats = Object.entries(a).filter(([, p]) => p.description), crowd = seats.filter(([, p]) => !p.check), checks = seats.filter(([, p]) => p.check), checking = checks.filter(([, p]) => p.state === "checking").length, busy = crowd.filter(([, p]) => ["browsing", "waiting"].includes(p.state)).length, scout = a.Scout, talk = a.Discussion;
  $("livetitle").textContent = busy ? `${crowd.length - busy} of ${people(crowd.length)} finished` : a["Sign-in"]?.state === "yours" ? "Waiting for you to sign in" : a["Sign-in"]?.state === "working" ? "Signing in"
    : checking ? `Trying problems again: ${checks.length - checking} of ${checks.length} done` : j.recheck ? "Getting the re-test ready" : scout?.state === "working" ? `Mapping your app: ${scout.found} screens` : !crowd.length ? "Choosing the people and their jobs" : a.Comparer ? "Comparing with the earlier test" : a["Fix advisor"] ? "Working out fixes"
    : a.Judge ? "The judge is ruling on each problem" : talk ? "They are discussing what they found" : "Writing up what happened";
  $("doornote").hidden = !scout?.door;
  $("byhand").hidden = a["Sign-in"]?.state !== "yours"; $("more").hidden = !busy; $("stop").hidden = !busy && !checking;
  $("stop").disabled = $("more").disabled = j.stopping; $("stop").textContent = j.stopping ? "Stopping after the current steps" : "Stop and report so far";
  $("wall").classList.toggle("many", seats.length > 12);
  if (talk?.messages.length) {
    $("talk").hidden = false; const seen = $("talk").children.length;
    for (const m of talk.messages.slice(seen)) $("talk").append(message(m));
    if (talk.messages.length > seen) $("talk").scrollTop = $("talk").scrollHeight;
  }
  for (const [n, p] of seats) {
    let s = $("seat-" + n);
    if (!s) {
      const i = el("img"); i.alt = `${n}'s screen`; i.hidden = true;
      s = box("div", "seat " + p.device, box("div", "screen", i), el("h3", p.check ? p.task : n), el("p", null, "state"), el("p", null, "thought")); s.id = "seat-" + n; s.title = p.task || p.description; $("wall").append(s);
    }
    const i = s.querySelector("img"), st = s.querySelector(".state");
    if (p.shot) { const u = shot(j.id, p.shot); if (!i.src.endsWith(u)) i.src = u; i.hidden = false; }
    st.className = "state " + p.state; st.textContent = OUT[p.state] + (p.state === "browsing" && p.step ? `, step ${p.step}` : ""); s.querySelector(".thought").textContent = p.thought || p.task || p.description;
  }
}
const act = (path, body) => async () => { $("liveerror").hidden = true; try { await api(`/api/runs/${current}/${path}`, body || {}); } catch (x) { $("liveerror").textContent = x.message; $("liveerror").hidden = false; } };
$("stop").onclick = act("stop"); $("signedin").onclick = act("signed-in"); $("more").onclick = act("people", {people: 5});

/* Report */
const TABS = {Verdict: verdict, Problems: problems, Discussion: discussion, People: crowd};
function open(r, first = "Verdict") {
  rep = r; rep.chats ||= {}; tab = first; $("reporterror").hidden = true; $("headline").textContent = r.verdict ? READY[r.verdict.ready] : `${r.users.filter(good).length} of ${r.users.length} reached the goal`;
  $("about").textContent = `${r.url}, tested ${when(r.id)} by ${people(r.users.length)}`; tabs(); show("report"); $("headline").focus({preventScroll: true});
}
function tabs() {
  const names = Object.keys(TABS).filter(n => n !== "Discussion" || rep.discussion?.messages.length);
  $("tabs").replaceChildren(...names.map((n, i) => {
    const b = btn(n === "Problems" ? `Problems (${rep.issues.length})` : n, "", () => pick(n)); b.role = "tab"; b.id = "tab-" + n; b.setAttribute("aria-selected", n === tab); b.setAttribute("aria-controls", "panel"); b.tabIndex = n === tab ? 0 : -1;
    b.onkeydown = e => { const d = {ArrowRight: 1, ArrowLeft: -1}[e.key]; if (d) { pick(names[(i + d + names.length) % names.length]); $("tab-" + tab).focus(); } }; return b;
  }));
  $("panel").setAttribute("aria-labelledby", "tab-" + tab); $("panel").replaceChildren(...TABS[tab](rep).filter(Boolean));
}
function pick(n) { tab = n; tabs(); }
const block = (title, ...kids) => box("div", "block", el("h2", title), ...kids);
const seat = u => { const b = btn(u.name, "link " + u.outcome, () => replay(u.name, 1)); b.title = OUT[u.outcome]; b.ariaLabel = `Replay ${u.name}: ${OUT[u.outcome]}`; return b; };
function table(heads, rows) { return box("div", "scroll", box("table", "", box("tr", "", ...heads.map(h => el("th", h))), ...rows.map(r => box("tr", "", ...r.map(c => { const d = el("td"); d.append(...[c].flat()); return d; }))))); }

function verdict(r) {
  const rated = r.users.filter(u => u.rating), avg = rated.length && (rated.reduce((s, u) => s + u.rating, 0) / rated.length).toFixed(1), again = rated.filter(u => u.use_again === "yes").length, done = r.users.filter(good).length;
  const notes = [r.whole_app ? "" : `Goal: ${r.goal}.`, r.checked ? "" : "Whether a job worked is what the AI users reported.", r.missing ? `${people(r.missing)} could not run and ${r.missing === 1 ? "is" : "are"} left out.` : "", r.stopped ? "This test was stopped early." : "",
    r.unread.length ? `The AI could not read these visits, so check them yourself: ${r.unread.join(", ")}.` : ""].filter(Boolean).join(" ");
  const jobs = r.jobs.map(j => { const us = r.users.filter(u => u.task === j.task); return [[el("b", j.area), el("div", j.task, "hint")], us.length ? `${us.filter(good).length} of ${us.length}` : "Nobody tried this", us.map(seat)]; });
  const p = r.pictures, blind = p?.failed ? ` The AI provider could not take pictures for ${p.failed} of ${p.failed + p.seen} steps, so there people went by the page's text alone.` : "";
  return [r.door && el("p", DOOR, "note"), box("div", "block", r.verdict && el("p", r.verdict.summary, "lead"), el("p", `${done} of ${people(r.users.length)} finished what they came to do.` + (avg ? ` They rated it ${avg} out of 5, and ${again} of ${rated.length} would use it again.` : "")), (notes || blind) && el("p", notes + blind, "hint")),
    r.verdict?.first.length ? block("Fix these first", list("ol", r.verdict.first), btn("See all problems", "link", () => pick("Problems"))) : null,
    r.change && change(r.change), jobs.length ? block("What was tested", table(["Job", "Finished", "Replay"], jobs)) : null,
    r.dropped?.length ? block("Left out because nobody could finish it", list("ul", r.dropped.map(d => `${d.task} ${d.why}`))) : null,
    r.coverage && block("What was covered", el("p", `${r.coverage.tried} of ${r.coverage.of} buttons, fields and menus on the mapped screens were tried.`), table(["Screen", "People", "Nobody tried"], r.coverage.screens.map(s => [s.name, String(s.people), el("span", s.untried.join(", ") || "Nothing left", "untried")]))),
    r.faults.length ? block("Errors the app raised", el("p", "Recorded by the browser, not judged by the AI.", "hint"), list("ul", r.faults.map(f => `${f.what}. Seen by ${people(f.seen.length)}.`))) : null];
}
function change(c) {
  const parts = [["still", "Still there"], ["gone", "Not seen this time"], ["unchecked", "Not checked: nobody got that far"], ["new", "New"]].filter(([k]) => c[k].length).map(([k, l]) => box("div", "", el("h3", l), list("ul", c[k])));
  return block("Compared with the earlier test", el("p", `Finished: ${c.before.reached} of ${c.before.of} before, ${c.after.reached} of ${c.after.of} now. People differ in every test, so treat small changes with care.`), box("div", "moves", ...parts));
}
function problems(r) {
  const card = x => {
    const e = x.evidence[0], i = el("img"), v = x.votes; i.src = shot(r.id, e.shot); i.alt = ""; i.loading = "lazy";
    const proof = btn(null, "proof", () => replay(e.user, e.step)); proof.append(i, el("span", `See it in ${e.user}'s visit, step ${e.step}`));
    const votes = v && (v.for.length || v.against.length) ? box("p", "hint", el("b", `${v.for.length} for`, "for"), ", ", el("b", `${v.against.length} against`, "against"), x.why ? `. Judge: ${x.why}` : "") : x.why && el("p", `Judge: ${x.why}`, "hint");
    if (v) votes && (votes.title = `For: ${v.for.join(", ") || "nobody"}. Against: ${v.against.join(", ") || "nobody"}`);
    const a = box("article", "issue", box("div", "", el("div", x.severity[0].toUpperCase() + x.severity.slice(1), "sev " + x.severity), el("div", people(x.users.length), "hint")), box("div", "", el("h3", x.title), el("p", x.what_happened), x.raised && el("p", "This came out when they compared visits.", "hint"), votes, x.check && el("p", null, "hint"), x.fix && el("p", "Try this: " + x.fix, "fix"), ...(x.retests || []).map(t => { const p = el("p"); p.append(el("span", `Re-tested ${when(t.when)}: ${RETEST[t.result]}. `, "tag " + t.result), t.tries.map(y => `${y.by}: ${y.note}`).join(" ")); return p; }), btn("Check if it's fixed", "link", () => recheck([r.issues.indexOf(x)]))), proof);
    if (x.check) { const line = [...a.querySelectorAll(".hint")].at(-1); line.append(el("span", CHECK[x.check.result] + ". ", "tag " + x.check.result), x.check.note); }
    return a;
  };
  const doubt = r.issues.filter(x => ["doubtful", "preference"].includes(x.ruling) || x.check?.result === "not_seen"), solid = r.issues.filter(x => !doubt.includes(x));
  return [block(solid.length ? (r.discussion ? "Problems the group stands behind" : "Problems, most serious first") : "No problems were confirmed", solid.length > 1 && btn("Check all of these after your fixes", "", () => recheck(solid.slice(0, 20).map(x => r.issues.indexOf(x)))), ...solid.map(card)),
    doubt.length ? block("Questioned or not repeated", el("p", "The judge found these doubtful or a matter of taste, or a second try did not show them. Look before you spend time on them.", "hint"), ...doubt.map(card)) : null];
}
function message(m) { return box("div", "say" + (m.turn === 2 ? " reply" : ""), box("p", "", el("b", m.name + (m.to ? ` to ${m.to}` : "") + ": "), m.text)); }
function discussion(r) {
  const d = r.discussion;
  return [el("p", "Everyone browsed alone first, then met in small groups. A vote counts only from someone who was on that screen.", "hint"),
    d.changed.length ? block("Who changed their mind", list("ul", d.changed.map(c => `${c.name} ${c.now === "for" ? "came to agree with" : "stopped agreeing with"} "${c.issue}"`))) : null,
    ...d.rooms.map((room, n) => box("div", "chat", el("h2", d.rooms.length > 1 ? `Group ${n + 1}: ${room.people.join(", ")}` : "The discussion"), ...d.messages.filter(m => m.room === n + 1).map(message)))];
}
function crowd(r) { return [table(["Person", "Asked to", "Result", "Rating", "In their words"], r.users.map(u => [[seat(u), el("div", u.keyboard_only ? "Keyboard only" : u.device === "mobile" ? "Phone" : "Computer", "hint")], u.task || r.goal, el("span", OUT[u.outcome], u.outcome), u.rating ? `${u.rating} of 5` : "", box("div", "", el("div", u.words), btn(`Talk to ${u.name}`, "link", () => talkTo(u.name)))]))]; }

$("retest").onclick = () => compareWith(rep); $("download").onclick = () => location.href = `/api/reports/${rep.id}/download`;
$("remove").onclick = async () => { if (!confirm("Delete this report and its screenshots? This cannot be undone.")) return; try { await api("/api/reports/" + rep.id, null, "DELETE"); await reports(); show("setup"); } catch (x) { fail(x.message); } };

/* Replay */
function replay(n, step) { who = rep.users.find(u => u.name === n); at = Math.max(0, who.steps.findIndex(s => s.n === step)); frame(); if (!$("dialog").open) $("dialog").showModal(); }
function frame() {
  const s = who.steps[at]; $("who").textContent = `${who.name}: ${OUT[who.outcome].toLowerCase()}`; $("big").src = shot(rep.id, s.shot); $("big").alt = `Screen at step ${s.n}: ${s.page}`; $("where").textContent = `Step ${at + 1} of ${who.steps.length}, ${s.heading || s.page || "untitled page"}`;
  $("said").textContent = s.thought; $("problem").textContent = s.problem ? "Problem: " + s.problem : ""; $("did").textContent = "Then: " + s.did + (s.result ? `. ${s.result}` : ""); $("prev").disabled = !at; $("next").disabled = at === who.steps.length - 1;
  $("asker").textContent = `Talk to ${who.name}`; $("desc").textContent = `${who.keyboard_only ? "Uses only a keyboard. " : who.device === "mobile" ? "On a phone. " : "On a computer. "}Told: ${who.description}`;
}
$("prev").onclick = () => { at--; frame(); }; $("next").onclick = () => { at++; frame(); }; $("close").onclick = () => $("dialog").close();

$("asker").onclick = () => { $("dialog").close(); talkTo(who.name); };
document.querySelectorAll("[data-close]").forEach(b => b.onclick = () => b.closest("dialog").close());

/* Check a fix */
let picks = [];
function recheck(list) {
  picks = list; $("againtitle").textContent = list.length === 1 ? "Check if it's fixed" : `Check ${list.length} problems again`; $("againurl").value = rep.url; $("againin").hidden = !rep.signed_in; $("againok").checked = false; $("againerror").hidden = true; how(); $("again").showModal();
}
function how() { const need = rep.signed_in && $("againhow").value === "account"; $("againaccount").hidden = !need; $("againuser").required = $("againpass").required = need; }
$("againhow").onchange = how;
$("againform").onsubmit = async e => {
  e.preventDefault(); $("againgo").disabled = true; $("againerror").hidden = true;
  try {
    const {id} = await api(`/api/reports/${rep.id}/recheck`, {problems: picks, url: $("againurl").value, permission: $("againok").checked, sign_in: rep.signed_in ? $("againhow").value : "none", login_url: rep.signed_in ? $("againlogin").value : "", username: $("againuser").value, password: $("againpass").value});
    $("againpass").value = ""; $("again").close(); follow(id, ++run);
  } catch (x) { $("againerror").textContent = x.message; $("againerror").hidden = false; } finally { $("againgo").disabled = false; }
};

/* Talk to one of the people */
let guest;
const IDEAS = u => [good(u) ? "What almost stopped you?" : "Why didn't you finish?", "What would you change first?", "Would you use it again, and why?"];
function talkTo(n) {
  guest = rep.users.find(u => u.name === n); $("askname").textContent = `Talk to ${n}`; $("askabout").textContent = `${OUT[guest.outcome]}. Asked to: ${guest.task || rep.goal} They answer from their own visit, as an AI user, not a real customer.`;
  $("askerror").hidden = true; $("question").value = ""; $("asksend").disabled = false; $("asksend").textContent = "Ask"; said(); if (!$("ask").open) $("ask").showModal(); $("question").focus();
}
function said(waiting) {
  const past = rep.chats[guest.name] || [], n = guest.name, line = (name, text, mine, ...more) => box("div", "say" + (mine ? " reply" : ""), box("p", "", el("b", name + ": "), text), ...more);
  $("asklog").replaceChildren(...past.flatMap(p => [line("You", p.question, true), line(n, p.answer, false, ...p.steps.map(s => btn(`See step ${s}`, "link", () => { $("ask").close(); replay(n, s); })))]), ...(waiting ? [line("You", waiting, true), el("p", `${n} is thinking. This can take a minute.`, "hint")] : []));
  $("askideas").replaceChildren(...(past.length || waiting ? [] : IDEAS(guest).map(q => btn(q, "", () => { $("question").value = q; $("askform").requestSubmit(); })))); $("asklog").scrollTop = $("asklog").scrollHeight;
}
$("askform").onsubmit = async e => {
  e.preventDefault(); const q = $("question").value.trim(), u = guest, r = rep; $("asksend").disabled = true; $("askerror").hidden = true; $("question").value = ""; said(q);
  try { const a = await api(`/api/reports/${r.id}/ask`, {name: u.name, question: q}); (r.chats[u.name] ||= []).push(a); }
  catch (x) { if (guest === u) { $("askerror").textContent = x.message; $("askerror").hidden = false; $("question").value = q; } }
  if (guest === u && rep === r) { $("asksend").disabled = false; said(); }
};

/* Saved apps: every report, grouped by address */
async function reports() {
  known = await api("/api/reports").catch(() => []); const apps = new Map();
  for (const r of known) { let k = r.url; try { const u = new URL(r.url); k = u.host + u.pathname.replace(/\/(index\.html)?$/, ""); } catch {} apps.set(k, [...(apps.get(k) || []), r]); }
  $("saved").hidden = !known.length;
  $("past").replaceChildren(...[...apps].map(([name, rs]) => box("div", "app", el("h3", name), ...rs.map(r => {
    const b = btn(when(r.id), "", async () => { try { if (r.unfinished) { await api(`/api/runs/${r.id}/finish`, {}); follow(r.id, ++run); } else open(await api("/api/reports/" + r.id)); } catch (x) { fail(x.message); } });
    b.dataset.id = r.id; b.title = r.goal; b.append(el("small", r.unfinished ? "Visits saved. Make report" : `${r.reached} of ${r.of} finished, ${r.high} serious`)); return b;
  }))));
}
if (innerWidth < 861) $("saved").open = false;
$("doornote").textContent = DOOR; refresh(); reports(); api("/api/running").then(id => id && follow(id, ++run)).catch(() => {});
