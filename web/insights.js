// Insights: who has your address, burner addresses and the inbox timeline.
// Shares el, api, icon, openMail and $ with the main page.
const TOOLS = [
  ["senders", "Who has my email", "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20c1-4 4-6 8-6s7 2 8 6"],
  ["aliases", "Burner addresses", "M12 3c1 4 5 5.500 5 10.500a5 5 0 0 1-10 0c0-2 1-3 2-4 .5 1.500 1 2 2 2.500C12 9 11 6 12 3z"],
  ["timeline", "Timeline", "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 8v4l3 2"],
];
const TOOL_VIEWS = {senders: showSenders, aliases: showAliases, timeline: showTimeline};
const page = $("insights");
let tool = null, toolRun = 0, poll = null;

const date = seconds => new Date(seconds * 1000).toLocaleDateString([], {day: "numeric", month: "short", year: "numeric"});
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
const tip = el("div"); tip.id = "tip"; tip.hidden = true;
const dialog = el("dialog"); dialog.id = "company";
document.body.append(tip, dialog);
dialog.onclick = e => { if (e.target === dialog) dialog.close(); };

async function post(path, body = {}) {
  let res;
  try { res = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)}); }
  catch { throw new Error("The mail server isn't running. Start web_app.py and try again."); }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}
function button(text, onclick, className = "btn") {
  const b = el("button", className, text);
  b.type = "button"; b.onclick = onclick;
  return b;
}
function group(className, ...children) { const node = el("div", className); node.append(...children); return node; }

function addTools(nav) {
  nav.append(el("h2", "", "Insights"));
  for (const [id, name, shape] of TOOLS) {
    const b = el("button");
    b.append(icon(shape), el("span", "", name));
    b.title = name; b.setAttribute("aria-label", name);
    if (tool === id) b.setAttribute("aria-current", "true");
    b.onclick = () => {
      nav.querySelector("[aria-current]")?.removeAttribute("aria-current");
      b.setAttribute("aria-current", "true");
      openTool(id);
    };
    nav.append(b);
  }
}
function closeTools() {
  tool = null; toolRun++; clearTimeout(poll);
  document.body.classList.remove("tools", "reading");
}
async function openTool(id) {
  tool = id;
  const run = ++toolRun;
  clearTimeout(poll);
  document.body.classList.remove("reading");
  document.body.classList.add("tools");
  page.scrollTop = 0;
  const body = el("div"), state = el("div");
  page.replaceChildren(el("h1", "", TOOLS.find(t => t[0] === id)[1]), state, body);
  try {
    const status = await api("/api/insights/status", {});
    if (run !== toolRun) return;
    if (!status.enabled) return showSetup(state);
    watchScan(state, status, run);
    await TOOL_VIEWS[id](body, status, () => run === toolRun);
    if (run === toolRun) page.append(footer());
  } catch (e) {
    if (run === toolRun) state.replaceChildren(el("p", "error", e.message));
  }
}
function showSetup(target) {
  const box = group("setup",
    el("p", "", "ShadowMail needs to scan your inbox once. It reads the sender, subject and date of each email, plus who you have written to."),
    el("p", "", "This is saved in one private file on this computer. The text of your emails is not saved, nothing is sent anywhere, and nothing is marked as read."));
  box.append(button("Scan my inbox", async e => {
    e.target.disabled = true;
    try { await post("/api/insights/scan"); openTool(tool); }
    catch (error) { box.append(el("p", "error", error.message)); e.target.disabled = false; }
  }, "btn primary"));
  target.replaceChildren(box);
}
// Shows progress while a scan runs, then reloads the view once
function watchScan(target, status, run) {
  if (status.error) return target.replaceChildren(el("p", "error", status.error), button("Try again", async () => { await post("/api/insights/scan"); openTool(tool); }));
  if (!status.running) return target.replaceChildren();
  if (status.scanned && !status.total) { // a quick check for new mail
    target.replaceChildren();
    return;
  }
  const bar = el("progress");
  bar.setAttribute("aria-label", "Scan progress");
  if (status.total) { bar.max = status.total; bar.value = status.done; }
  target.replaceChildren(el("p", "", status.total ? `Scanning: ${status.done.toLocaleString()} of ${status.total.toLocaleString()} emails. Results so far are below.` : "Starting the scan…"), bar);
  poll = setTimeout(async () => {
    try {
      const next = await api("/api/insights/status", {});
      if (run !== toolRun) return;
      if (next.running) watchScan(target, next, run); else openTool(tool);
    } catch {}
  }, 1500);
}
function footer() {
  const box = group("foot"), remove = button("Delete this index", () => {
    if (!confirm("Delete ShadowMail's index from this computer?\n\nThis also deletes your list of burner addresses and the timeline's record of removed emails. Your mailbox is not touched.")) return;
    post("/api/insights/delete").then(() => openTool(tool), e => box.append(el("p", "error", e.message)));
  });
  box.append(remove);
  return box;
}
async function openEntry(entry, target) {
  try {
    const {folder: where, uid} = await api("/api/insights/locate", {id: entry.id});
    dialog.close();
    openMail(null, {folder: where, uid});
  } catch (e) {
    target.querySelector(".error")?.remove();
    target.prepend(el("p", "error", e.message));
    target.scrollIntoView({block: "nearest"});
  }
}
function mailList(entries, errors) {
  const items = el("ul", "mails");
  for (const entry of entries) {
    const b = button("", () => openEntry(entry, errors), entry.gone ? "was" : "");
    b.append(el("span", "", entry.from), el("span", "", entry.subject), el("span", "small", date(entry.received)));
    if (entry.gone) b.children[1].append(el("span", "flag", `Left the inbox by ${date(entry.gone)}`));
    const item = el("li"); item.append(b); items.append(item);
  }
  return items;
}

// --- Who has my email

const SVG = "http://www.w3.org/2000/svg";
function svgNode(name, attrs) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}
// Places circles, largest first, on a spiral from the middle, with a small gap between them
function pack(circles) {
  const placed = [];
  for (const c of circles) {
    for (let t = 0; ; t += 0.25) {
      c.x = 2.2 * t * Math.cos(t) * 1.25; c.y = 2.2 * t * Math.sin(t) * 0.85;
      if (placed.every(p => Math.hypot(p.x - c.x, p.y - c.y) >= p.r + c.r + 2)) break;
    }
    placed.push(c);
  }
  return placed;
}
const shortName = s => s.org.includes("@") ? s.name.split(" ")[0] : s.org.split(".")[0];
function cluster(kind, senders, scale) {
  const box = group("cluster", el("h3", "", kind), el("div", "small", `${plural(senders.length, "sender")}, ${plural(senders.reduce((n, s) => n + s.count, 0), "email")}`));
  const circles = pack(senders.slice(0, 20).map(s => ({s, r: Math.max(5, scale * Math.sqrt(s.count))})));
  const left = Math.min(...circles.map(c => c.x - c.r)) - 6, top = Math.min(...circles.map(c => c.y - c.r)) - 8;
  const width = Math.max(...circles.map(c => c.x + c.r)) + 6 - left, height = Math.max(...circles.map(c => c.y + c.r)) + 8 - top;
  const svg = svgNode("svg", {viewBox: `${left} ${top} ${width} ${height}`, width, height, "aria-hidden": "true"}); // the table below has the same facts
  for (const {s, r, x, y} of circles) {
    const g = svgNode("g", {class: s.leak ? "leak" : ""});
    g.append(svgNode("circle", {cx: x, cy: y, r}));
    const label = shortName(s), room = Math.floor((r * 2 - 10) / 7.2);
    if (room >= 4) {
      const text = svgNode("text", {x, y});
      text.textContent = label.length > room ? label.slice(0, room - 1) + "…" : label;
      g.append(text);
    }
    g.onmousemove = e => {
      tip.textContent = `${s.name}: ${plural(s.count, "email")}, ${date(s.first)} to ${date(s.last)}${s.leak ? ". Uses an address you gave to someone else" : ""}`;
      tip.hidden = false;
      tip.style.left = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8) + "px";
      tip.style.top = Math.min(e.clientY + 14, innerHeight - tip.offsetHeight - 8) + "px";
    };
    g.onmouseleave = () => { tip.hidden = true; };
    g.onclick = () => { tip.hidden = true; showCompany(s.org); };
    svg.append(g);
  }
  box.append(svg);
  if (senders.length > 20) box.append(el("div", "small", `The 20 largest are shown. ${(senders.length - 20).toLocaleString()} more are in the list below.`));
  return box;
}
async function showSenders(body, status, current) {
  const {senders} = await api("/api/insights/senders", {});
  if (!current()) return;
  if (!senders.length) return body.append(el("p", "", status.running ? "" : "Your inbox is empty."));
  const kinds = new Map();
  for (const s of senders) kinds.set(s.kind, [...(kinds.get(s.kind) || []), s]);
  const companies = senders.filter(s => s.kind !== "People").length;
  body.append(el("p", "", `${plural(companies, "company or organisation").replace("company or organisations", "companies and organisations")} and ${plural(senders.length - companies, "person").replace("persons", "people")} with free mail accounts have written to you. Bigger circles sent more. The groups are a best guess from names and addresses.`));
  if (senders.some(s => s.leak)) body.append(group("row small", el("span", "key"), "Sender", el("span", "key leak"), "Uses a burner address you gave to someone else"));
  const map = el("div"), scale = 62 / Math.sqrt(senders[0].count);
  map.id = "clusters";
  const total = list => list.reduce((n, s) => n + s.count, 0);
  map.append(...[...kinds].sort((a, b) => total(b[1]) - total(a[1])).map(([kind, list]) => cluster(kind, list, scale)));
  body.append(map, el("h2", "", "All senders"));

  const search = el("input"), choice = el("select", "btn"), rows = el("tbody"), more = button("Show more", () => { limit += 100; draw(); });
  search.type = "search"; search.placeholder = "Find a company or person"; search.setAttribute("aria-label", "Find a company or person");
  choice.setAttribute("aria-label", "Group");
  for (const kind of ["All groups", ...kinds.keys()]) choice.append(new Option(kind, kind));
  let limit = 50;
  function draw() {
    const text = search.value.trim().toLowerCase();
    const found = senders.filter(s => (choice.value === "All groups" || s.kind === choice.value) && `${s.org} ${s.name}`.toLowerCase().includes(text));
    rows.replaceChildren(...found.slice(0, limit).map(s => {
      const tr = el("tr"), who = el("td"), count = el("td", "number", s.count.toLocaleString());
      who.append(button(s.name, () => showCompany(s.org), "link"));
      if (s.name !== s.org) who.append(el("div", "small", s.org));
      if (s.leak) who.append(el("span", "flag", "Possible sharing"));
      tr.append(who, el("td", "small", s.kind), count, el("td", "number small", date(s.first)), el("td", "number small", date(s.last)));
      return tr;
    }));
    if (!found.length) { const td = el("td", "small", "No senders match."); td.colSpan = 5; const tr = el("tr"); tr.append(td); rows.append(tr); }
    more.hidden = found.length <= limit;
  }
  search.oninput = choice.onchange = () => { limit = 50; draw(); };
  const table = el("table"), head = el("tr"), thead = el("thead");
  for (const [name, cls] of [["Sender", ""], ["Group", ""], ["Emails", "number"], ["First", "number"], ["Latest", "number"]]) head.append(el("th", cls, name));
  thead.append(head); table.append(thead, rows);
  body.append(group("row", search, choice), group("scroller", table), group("row", more));
  draw();
}
async function showCompany(org) {
  dialog.replaceChildren(el("p", "", "Loading…"));
  if (!dialog.open) dialog.showModal();
  try {
    const c = await api("/api/insights/company", {org});
    const report = el("a", "btn primary", "Download evidence report");
    report.href = "/api/insights/report?" + new URLSearchParams({org}); report.download = "";
    const recent = el("div");
    recent.append(mailList(c.recent, recent));
    dialog.replaceChildren(el("h1", "", org),
      el("p", "", `${plural(c.count, "email")} from ${date(c.first)} to ${date(c.last)}. ${c.you_wrote ? "You have written to them." : "There is no record of you writing to them."}`),
      ...(c.sent_to.length ? [el("p", "", `They write to ${c.sent_to.join(", ")}`)] : []),
      group("row", report, button("Close", () => dialog.close())),
      el("p", "small", "The report lists every email with its date, and includes a letter asking them to explain and delete your data."),
      el("h2", "", "Addresses they send from"),
      ...c.addresses.slice(0, 8).map(a => el("div", "small", `${a.address} (${a.count.toLocaleString()})`)),
      ...(c.addresses.length > 8 ? [el("div", "small", `and ${c.addresses.length - 8} more, listed in the report`)] : []),
      el("h2", "", "Latest emails"), recent);
    dialog.scrollTop = 0;
  } catch (e) { dialog.replaceChildren(el("p", "error", e.message), button("Close", () => dialog.close())); }
}

// --- Burner addresses

async function showAliases(body, status, current) {
  const {aliases} = await api("/api/insights/aliases", {});
  if (!current()) return;
  const form = el("form", "row"), site = el("input"), make = el("button", "btn primary", "Create address"), problem = el("p", "error"), items = el("div");
  site.placeholder = "Website, such as naukri.com"; site.setAttribute("aria-label", "Website or company"); site.required = true;
  form.style.padding = 0;
  form.append(site, make);
  form.onsubmit = async e => {
    e.preventDefault();
    problem.textContent = "";
    try { await post("/api/insights/alias", {site: site.value}); openTool("aliases"); }
    catch (error) { problem.textContent = error.message; }
  };
  body.append(el("p", "", "Give every website its own address. Mail still arrives in your normal inbox, and if anyone else writes to that address, you know which site passed it on."), form, problem, items);
  for (const a of aliases) {
    const box = group("alias" + (a.leaks.length ? " leaked" : "")), info = el("div"), names = a.senders.map(s => s.org);
    const verdict = a.leaks.length ? `Possibly shared by ${a.site}. Also used by ${a.leaks.slice(0, 4).join(", ")}${a.leaks.length > 4 ? ` and ${a.leaks.length - 4} more` : ""}.`
      : !a.made_here ? `Found in your mail. Used by ${names.slice(0, 4).join(", ")}${names.length > 4 ? ` and ${names.length - 4} more` : ""}.`
      : a.senders.length ? `Only ${a.site} has used it.` : `Made for ${a.site} on ${date(a.created)}. No mail yet.`;
    info.append(el("code", "", a.address), el("div", "verdict", verdict));
    const copy = button("Copy", async () => {
      try { await navigator.clipboard.writeText(a.address); copy.textContent = "Copied"; }
      catch { copy.textContent = "Select it and copy"; }
      setTimeout(() => { copy.textContent = "Copy"; }, 1800);
    });
    box.append(info, copy);
    if (a.leaks.length) box.append(button("See evidence", () => showCompany(a.leaks[0])));
    if (a.made_here) box.append(button("Forget", async () => {
      if (!confirm(`Forget ${a.address}?\n\nIt will keep receiving mail, but ShadowMail will stop watching it for sharing.`)) return;
      try { await post("/api/insights/alias-remove", {tag: a.tag}); openTool("aliases"); }
      catch (error) { problem.textContent = error.message; }
    }, "btn quiet"));
    items.append(box);
  }
  if (!aliases.length) items.append(el("p", "", "No burner addresses yet. Create one the next time you sign up somewhere."));
  body.append(el("p", "small", "This works with Gmail and most other providers. Some websites refuse addresses with a + in them. To stop mail to one, add a filter for it in your mail settings, because ShadowMail never changes your mailbox."));
}

// --- Timeline

async function showTimeline(body, status, current) {
  const now = Math.floor(Date.now() / 1000);
  const start = await api("/api/insights/timeline", {at: now});
  if (!current()) return;
  if (!start.first) return body.append(el("p", "", status.running ? "" : "Your inbox is empty."));
  const slider = el("input"), picker = el("input"), summary = el("p"), items = el("div"), more = button("Load older", () => draw(true));
  slider.type = "range"; slider.id = "when"; slider.min = start.first; slider.max = now; slider.step = 3600; slider.value = now; slider.setAttribute("aria-label", "Moment to show");
  picker.type = "datetime-local"; picker.setAttribute("aria-label", "Date and time");
  const local = seconds => new Date(seconds * 1000 - new Date(seconds * 1000).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  picker.min = local(start.first); picker.max = local(now);
  let at = now, shown = 0, drawn = 0, timer;
  async function draw(append) {
    const turn = ++drawn;
    try {
      const data = await api("/api/insights/timeline", {at, offset: append ? shown : 0});
      if (turn !== drawn || !current()) return;
      if (!append) { items.replaceChildren(); shown = 0; }
      shown += data.emails.length;
      items.append(mailList(data.emails, items));
      summary.textContent = `On ${new Date(at * 1000).toLocaleString([], {dateStyle: "long", timeStyle: "short"})}: ${plural(data.total, "email")} in your inbox${data.gone ? `, ${data.gone.toLocaleString()} of them no longer there` : ""}.`;
      more.hidden = shown >= data.total;
    } catch (e) { summary.textContent = e.message; }
  }
  function move(value) { at = Math.min(now, Math.max(start.first, value)); clearTimeout(timer); timer = setTimeout(draw, 120); }
  slider.oninput = () => { move(+slider.value); picker.value = local(at); };
  picker.onchange = () => { if (picker.value) { move(Math.floor(new Date(picker.value) / 1000)); slider.value = at; } };
  picker.value = local(now);
  body.append(el("p", "", "Go back to any moment and see your inbox as it was. Emails you delete or archive from now on stay visible here. Anything removed before your first scan can't be recovered."),
    group("row", slider, picker), summary, items, group("row", more));
  await draw();
}
