// Remote labeling: stands in for label_app.py's server inside the private Claude page.
// Items come from the project's private files (written by export_remote.py); labels are
// saved to the page's own private storage, one document per item, and come back home
// with import_remote_labels.py. The driver profile is ready-made too: one file for all laps, the last 30 days and each month.
// Replays, rebuilds and blind-relabel sheets stay at home.
const REMOTE = {dir: "remote-labeling", ix: null, files: null, db: null, labels: {}, items: {}};

async function remoteInit() {
  if (REMOTE.ix) return;
  REMOTE.files = await claude.use("files");
  REMOTE.db = await claude.use("db");
  if (!REMOTE.files || !REMOTE.db) throw new Error("Can't reach your private project files. Open this page on claude.ai, signed in as yourself.");
  try { REMOTE.ix = await remoteJson("index.json"); }
  catch (e) {        // find the folder if the project serves it under another prefix
    const top = await REMOTE.files.list({}).catch(() => ({entries: []}));
    const hit = top.entries.find(x => x.isDirectory && x.path.replace(/\/$/, "").endsWith("remote-labeling"));
    if (!hit) throw e;
    REMOTE.dir = hit.path.replace(/\/$/, "");
    REMOTE.ix = await remoteJson("index.json");
  }
  remoteBanner(`Laps as of ${REMOTE.ix.today || REMOTE.ix.built_at.slice(0, 10)}`);
}

async function remoteJson(rel) {
  for (let tryNo = 0; ; tryNo++) {
    try {
      const r = await REMOTE.files.read(`${REMOTE.dir}/${rel}`);
      return JSON.parse(new TextDecoder().decode(r.bytes));
    } catch (e) {
      const code = e && e.code;
      if (tryNo < 3 && (code === "changed" || code === "rate_limited" || code === "unavailable")) {
        await new Promise(ok => setTimeout(ok, (e.retryAfterMs || 800) * (tryNo + 1))); continue;
      }
      if (code === "not_granted") throw new Error("This page needs your OK to read the project's files. Reload and allow it.");
      if (code === "not_found") throw new Error(`Missing ${rel}. Ask Claude to send the latest laps up for remote labeling.`);
      throw new Error((e && e.message) || String(e));
    }
  }
}

function remoteBanner(text) {
  let b = document.getElementById("remoteBanner");
  if (!b) {
    b = document.createElement("span"); b.id = "remoteBanner"; b.className = "chip";
    document.querySelector("header").insertBefore(b, document.querySelector("header .grow"));
  }
  b.textContent = text;
}

function remoteDocId(sheet, item) {   // db ids are at most 200 bytes: long ones keep their end plus a hash of the whole
  const id = (sheet + "~" + item).replace(/[^A-Za-z0-9_.~-]+/g, "_");
  if (id.length <= 200) return id;          // short ids stay as before, so earlier saves are overwritten in place
  let h1 = 0x811c9dc5, h2 = 5381;
  for (const c of id) { h1 = Math.imul(h1 ^ c.charCodeAt(0), 16777619) >>> 0; h2 = (Math.imul(h2, 33) + c.charCodeAt(0)) >>> 0; }
  return "h" + h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0") + "_" + id.slice(-150);
}
const remoteDone = lab => !!(lab && (lab.cause_1 || lab.invalid_reason));

async function remoteLabels(sheet) {     // {item_id: labels} saved on this page for one sheet
  if (!REMOTE.labels[sheet]) {
    const q = await REMOTE.db.collection("labels").where("sheet", "==", sheet).get();
    const out = {};
    const when = {};
    q.docs.forEach(s => { const v = s.data(); out[v.item_id] = v.labels; when[v.item_id] = v.saved_at || ""; });
    REMOTE.labels[sheet] = out; (REMOTE.saved = REMOTE.saved || {})[sheet] = when;
  }
  return REMOTE.labels[sheet];
}

function remoteSheet(sheet) {
  const s = REMOTE.ix.sheets.find(x => x.sheet === sheet);
  if (!s) throw new Error("This sheet isn't sent up for remote labeling.");
  return s;
}

async function remoteItem(sheet, i) {
  const s = remoteSheet(sheet);
  i = Math.max(0, Math.min(i, s.n - 1));
  const k = `${s.key}/${i}`;
  REMOTE.items[k] ||= await remoteJson(`sheets/${s.key}/${i}.json`);
  const d = JSON.parse(JSON.stringify(REMOTE.items[k]));
  const mine = await remoteLabels(sheet);
  if (mine[d.info.item_id]) d.labels = {...d.labels, ...mine[d.info.item_id]};
  d.status = d.status.slice();
  s.ids.forEach((id, j) => { if (remoteDone(mine[id])) d.status[j] = true; });
  if (d.golden_status) {
    d.golden_status = d.golden_status.slice();
    s.ids.forEach((id, j) => { if (mine[id]) d.golden_status[j] = mine[id].golden === "yes"; });
  }
  d.done = d.status.filter(Boolean).length;
  d.pending = false;
  d.staged = remoteDone(d.labels) ? d.staged_real : (d.staged_real ? "hidden" : "");
  return d;
}

async function remoteSave(body) {
  let lab = body.labels || {};
  if (lab.invalid_reason) lab = {invalid_reason: lab.invalid_reason, notes: lab.notes || ""};
  else if (!(lab.cause_1 in CFG.labels)) throw new Error("Pick a cause first.");
  if (lab.golden === "yes" && remoteSheet(body.sheet).round > 1) lab = {...lab, golden: "", golden_ideas: "", golden_why: ""};
  if (lab.golden === "yes" && !lab.golden_ideas) throw new Error("Tick at least one idea this golden example shows.");
  const labels = {};
  CFG.label_cols.forEach(c => labels[c] = String(lab[c] ?? ""));
  labels.labeled_on = "remote";
  const saved_at = new Date().toISOString().slice(0, 19);
  await REMOTE.db.doc("labels/" + remoteDocId(body.sheet, body.item_id))
    .set({sheet: body.sheet, item_id: body.item_id, labels, saved_at});
  (await remoteLabels(body.sheet))[body.item_id] = labels; REMOTE.saved[body.sheet][body.item_id] = saved_at;
  return {in_sheet: true, pending: false};
}

async function remoteGolden() {      // golden list, idea counts and milestones: home's goldens plus remote ones
  let all = {docs: []};
  try { all = await REMOTE.db.collection("labels").get(); } catch (e) { remoteBanner("Remote goldens didn't load; showing home ones"); }
  const gold = {};
  (REMOTE.ix.golden || []).forEach(g => gold[g.sheet + "~" + g.item_id] = {...g, home: true});
  all.docs.forEach(d => {          // home labels win at sync, so remote ones only add
    const v = d.data(), k = v.sheet + "~" + v.item_id, L = v.labels || {};
    if (k in gold || L.golden !== "yes" || !L.cause_1) return;
    const s = REMOTE.ix.sheets.find(x => x.sheet === v.sheet);
    const parts = v.item_id.split("|");
    gold[k] = {item_id: v.item_id, sheet: v.sheet, index: s ? s.ids.indexOf(v.item_id) : 0, corner: parts[1] || "",
               size: "", corner_delta_s: "", pro: v.item_id.endsWith("|external"), ideas: String(L.golden_ideas || "").split(",").filter(Boolean),
               why: L.golden_why || "", cause: L.cause_1, direction: L.direction || ""};
  });
  const items = Object.values(gold), targets = CFG.golden_targets || [];
  return {total: items.length, items,
          ideas: targets.map(t => ({...t, want: t.want || 2, have: items.filter(i => i.ideas.includes(t.id)).length}))};
}

async function remoteUngold(body) {   // only goldens marked on this page can be removed here
  const mine = await remoteLabels(body.sheet), lab = mine[body.item_id];
  if (!lab || lab.golden !== "yes") {
    remoteBanner("Goldens marked at home are removed at home (label.bat)");
    return {};
  }
  const labels = {...lab, golden: "", golden_ideas: "", golden_why: ""};
  await REMOTE.db.doc("labels/" + remoteDocId(body.sheet, body.item_id))
    .set({sheet: body.sheet, item_id: body.item_id, labels, saved_at: REMOTE.saved[body.sheet][body.item_id] || ""});   // keep the date: an old label must not count as fresh
  mine[body.item_id] = labels;
  return {};
}

async function remoteHome() {
  const sheets = [];
  for (const s of REMOTE.ix.sheets) {
    const mine = await remoteLabels(s.sheet);
    const extra = s.ids.filter((id, j) => !s.status[j] && remoteDone(mine[id])).length;
    sheets.push({...s, done: s.done + extra, pending: false});
  }
  const days = {};                    // "Your labels" chart: home's days plus labels made here and not yet home
  (REMOTE.ix.label_days || []).forEach(d => days[d.day] = {...d});
  for (const s of REMOTE.ix.sheets) {
    if (s.blind || s.round === 3 || s.pro) continue;
    const mine = REMOTE.labels[s.sheet] || {}, when = (REMOTE.saved || {})[s.sheet] || {};
    s.ids.forEach((id, j) => {
      if (s.status[j] || !remoteDone(mine[id])) return;
      const day = (when[id] || "").slice(0, 10) || "earlier", d = days[day] || (days[day] = {day, valid: 0, invalid: 0});
      d[mine[id].invalid_reason ? "invalid" : "valid"] += 1;
    });
  }
  const label_days = Object.values(days).sort((a, b) => a.day === "earlier" ? -1 : b.day === "earlier" ? 1 : a.day < b.day ? -1 : 1);
  let golden = null;
  try { golden = await remoteGolden(); } catch (e) { golden = null; }
  // next coach version: home's fresh labels plus fresh ones made here and not yet home
  const need = (CFG.coach_scores || {}).next || {}, next_coach = {...(REMOTE.ix.next_coach || {})};
  const runOf = id => id.split("|").slice(0, 2).join("|");   // a golden run can't be a test item in another sheet either
  const taught = new Set(((golden || {}).items || []).map(g => runOf(g.item_id)));
  if (need.since_utc && REMOTE.ix.next_coach) for (const s of REMOTE.ix.sheets) {
    if (s.blind || s.round === 3 || s.mixed || s.pro) continue;
    const mine = REMOTE.labels[s.sheet] || {}, when = (REMOTE.saved || {})[s.sheet] || {};
    s.ids.forEach((id, j) => {
      const L = mine[id];
      if (s.status[j] || !L || !L.cause_1 || taught.has(runOf(id)) || L.golden === "yes" || !String(L.evidence || "").includes("First fault:")
          || (when[id] || "") < need.since_utc) return;
      next_coach.fresh = (next_coach.fresh || 0) + 1;
      const z = (s.sizes || [])[j];
      if (z === "fine_tune" || z === "easy_win") next_coach[z] = (next_coach[z] || 0) + 1;
    });
  }
  return {sheets, rubric: REMOTE.ix.rubric, golden, label_days, next_coach,
          relabels: REMOTE.ix.relabels || []};      // scored at home, after a sync
}

async function api(path, body) {
  try { await remoteInit(); }
  catch (e) {
    const h = document.getElementById("home");
    h.classList.remove("hidden"); document.getElementById("item").classList.add("hidden");
    h.innerHTML = `<div class="card"><b>Can't load the laps</b><p class="mute"></p></div>`;
    h.querySelector("p").textContent = e.message;
    throw e;
  }
  const u = new URL(path, "https://x/");
  if (u.pathname === "/api/home") return remoteHome();
  if (u.pathname === "/api/item") return remoteItem(u.searchParams.get("sheet"), +(u.searchParams.get("i") || 0));
  if (u.pathname === "/api/profile") {
    const view = u.searchParams.get("view");
    if (!(REMOTE.ix.profile || []).includes(view)) throw new Error("This profile isn't on the remote page yet. Ask Claude to update it.");
    return remoteJson(`profile/${view.replace(":", "_")}.json`);
  }
  if (u.pathname === "/api/save") return remoteSave(body);
  if (u.pathname === "/api/ungold") return remoteUngold(body);
  return {msg: "This one works at home only (label.bat). Your remote labels reach your sheets at the next sync."};
}
