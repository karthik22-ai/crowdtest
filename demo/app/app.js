/* Shiftwell: a fictional staff rota app with planted problems, listed in ANSWER_KEY.md. Data stays in this browser. */
const root=document.getElementById("root"),get=(k,d)=>JSON.parse(localStorage.getItem("sw-"+k)||"null")??d,put=(k,v)=>localStorage.setItem("sw-"+k,JSON.stringify(v)),esc=s=>String(s).replace(/[&<>"]/g,c=>`&#${c.charCodeAt(0)};`);
const shifts=()=>get("shifts",[["Mon 11 Jan","09:00","17:00","Dana","APR"],["Tue 12 Jan","09:00","17:00","Open","UNF"],["Wed 13 Jan","12:00","20:00","Milan","PND"],["Thu 14 Jan","09:00","17:00","Open","UNF"],["Fri 15 Jan","12:00","20:00","Open","UNF"],["Sat 16 Jan","10:00","16:00","Open","UNF"],["Sun 17 Jan","10:00","16:00","Open","UNF"]]);
const team=()=>get("team",[["Dana Whitlock","Manager"],["Milan Horvat","Barista"],["Priyanka Shah","Barista"],["Joel Osei","Kitchen"]]);
const V={
 Home:()=>`<h1>Good morning, Dana</h1><p>You have <b>3 open shifts</b> to fill next week.</p><p>Your time off balance: <b>12 days</b></p>`,
 Shifts:()=>`<h1>Shifts, 11 to 17 January</h1><table><tr><th>Day</th><th>Start</th><th>End</th><th>Hours</th><th>Who</th><th>Status</th></tr>${shifts().map(s=>`<tr><td>${esc(s[0])}</td><td>${esc(s[1])}</td><td>${esc(s[2])}</td><td>${parseInt(s[2])-parseInt(s[1])}</td><td>${esc(s[3])}</td><td>${s[4]}</td></tr>`).join("")}</table>
 <p><button class="go" data-do="export">Export rota</button> <button class="go" data-do="swap">Ask for a swap</button></p><p id="msg"></p><h2>Add a shift</h2><form id="add"><label>Day<select name="d">${["Mon 18 Jan","Tue 19 Jan","Wed 20 Jan"].map(d=>`<option>${d}`).join("")}</select></label><label>Start<input name="a" type="time" required></label><label>End<input name="b" type="time" required></label><label>Who<input name="w" placeholder="Name, or leave as Open"></label><button class="go">Add shift</button></form>`,
 "Time off":()=>`<h1>Time off</h1><p>You have <b>9 days</b> left this year.</p><h2>Your requests</h2><p>${get("sent",[]).map(esc).join("<br>")||"No requests yet."}</p><h2>Request time off</h2><form id="off"><label>First day<input name="a" type="date" required></label><label>Last day<input name="b" type="date" required></label><button class="go">Save</button></form><p id="msg"></p>`,
 Team:()=>`<h1>Team</h1><form id="find"><label>Search the team<input name="q"></label><button class="go">Search</button></form><table id="list">${rows(team())}</table><h2>Add someone</h2><form id="member" novalidate><label>Full name<input name="n"></label><label>Role<select name="r"><option value="">Role<option>Barista<option>Kitchen<option>Manager</select></label><button class="go">Add to team</button></form><p id="msg" class="err"></p>`,
 Settings:()=>{const s=get("set",{shift:true,week:false});return `<h1>Settings</h1><h2>Notifications</h2><p><label><input style="display:inline;width:auto" type="checkbox" name="shift" ${s.shift?"checked":""}> Email me when a shift changes</label></p><p><label><input style="display:inline;width:auto" type="checkbox" name="week" ${s.week?"checked":""}> Send me a weekly summary</label></p><div class="gap"></div><button class="apply" data-do="apply">Apply</button>`}
};
const rows=t=>t.map(m=>`<tr><td>${esc(m[0])}</td><td>${esc(m[1])}</td></tr>`).join("");
function draw(v="Home"){
 if(!get("user"))return login();
 root.innerHTML=`<nav>${Object.keys(V).map(k=>`<button data-go="${k}" ${k===v?'aria-current="page"':""}>${k}</button>`).join("")}<button data-do="out">Log out</button></nav><main>${V[v]()}</main>`;scrollTo(0,0);
 root.querySelectorAll("[data-go]").forEach(b=>b.onclick=()=>draw(b.dataset.go));
 const on=(id,f)=>{const e=document.getElementById(id);if(e)e.onsubmit=x=>{x.preventDefault();f(new FormData(e),e)}},msg=t=>document.getElementById("msg").textContent=t;
 root.querySelectorAll("[data-do]").forEach(b=>b.onclick=async()=>{const d=b.dataset.do;
  if(d==="out"){localStorage.removeItem("sw-user");draw()}
  if(d==="export")rotaExport.download(shifts());
  if(d==="swap"){msg("Loading...");await fetch("api/swaps")}
  if(d==="apply")put("set",{shift:root.querySelector("[name=shift]").checked,week:root.querySelector("[name=week]").checked})});
 on("add",f=>{put("shifts",[...shifts(),[f.get("d"),f.get("a"),f.get("b"),f.get("w")||"Open",f.get("w")?"PND":"UNF"]]);draw("Shifts")});
 on("off",(f,e)=>{put("drafts",[...get("drafts",[]),f.get("a")+" to "+f.get("b")]);e.reset();msg("Saved")});
 on("find",f=>{document.getElementById("list").innerHTML=rows(team().filter(m=>m[0].includes(f.get("q"))))});
 on("member",f=>{if(!f.get("n").trim()||!f.get("r"))return msg("Invalid input (E_207)");put("team",[...team(),[f.get("n"),f.get("r")]]);draw("Team")});
}
function login(){root.innerHTML=`<form class="login"><h1>Shiftwell</h1><p>Sign in to your rota</p><label>Email<input name="email" type="email" required></label><label>Password<input name="password" type="password" required></label><button class="go">Sign in</button><p class="err" id="bad"></p></form>`;
 root.querySelector("form").onsubmit=e=>{e.preventDefault();const f=new FormData(e.target);if(f.get("email")==="dana@shiftwell.test"&&f.get("password")==="demo-rota-2027"){put("user","Dana");draw()}else document.getElementById("bad").textContent="Wrong email or password."}}
draw();
