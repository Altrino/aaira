// Remote labeling: stands in for label_app.py's server inside the private Claude page.
// Items come from the project's private files (written by export_remote.py); labels are
// saved to the page's own private storage, one document per item, and come back home
// with import_remote_labels.py. Replays, rebuilds and blind-relabel sheets stay at home.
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
  remoteBanner(`Remote labeling · laps as of ${REMOTE.ix.built_at.replace("T", " ").slice(0, 16)}`);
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

const remoteDocId = (sheet, item) => (sheet + "~" + item).replace(/[^A-Za-z0-9_.~-]+/g, "_");
const remoteDone = lab => !!(lab && (lab.cause_1 || lab.invalid_reason));

async function remoteLabels(sheet) {     // {item_id: labels} saved on this page for one sheet
  if (!REMOTE.labels[sheet]) {
    const q = await REMOTE.db.collection("labels").where("sheet", "==", sheet).get();
    const out = {};
    q.docs.forEach(s => { const v = s.data(); out[v.item_id] = v.labels; });
    REMOTE.labels[sheet] = out;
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
  d.done = d.status.filter(Boolean).length;
  d.pending = false;
  d.staged = remoteDone(d.labels) ? d.staged_real : (d.staged_real ? "hidden" : "");
  return d;
}

async function remoteSave(body) {
  let lab = body.labels || {};
  if (lab.invalid_reason) lab = {invalid_reason: lab.invalid_reason, notes: lab.notes || ""};
  else if (!(lab.cause_1 in CFG.labels)) throw new Error("Pick a cause first.");
  const labels = {};
  CFG.label_cols.forEach(c => labels[c] = String(lab[c] ?? ""));
  labels.labeled_on = "remote";
  const saved_at = new Date().toISOString().slice(0, 19);
  await REMOTE.db.doc("labels/" + remoteDocId(body.sheet, body.item_id))
    .set({sheet: body.sheet, item_id: body.item_id, labels, saved_at});
  (await remoteLabels(body.sheet))[body.item_id] = labels;
  return {in_sheet: true, pending: false};
}

async function remoteHome() {
  const sheets = [];
  for (const s of REMOTE.ix.sheets) {
    const mine = await remoteLabels(s.sheet);
    const extra = s.ids.filter((id, j) => !s.status[j] && remoteDone(mine[id])).length;
    sheets.push({...s, done: s.done + extra, pending: false});
  }
  return {sheets, rubric: REMOTE.ix.rubric};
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
  if (u.pathname === "/api/save") return remoteSave(body);
  return {msg: "This one works at home only (label.bat). Your remote labels reach your sheets at the next sync."};
}
