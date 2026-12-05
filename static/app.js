"use strict";
/* Dashboard Irigasi Smart Greenhouse – vanilla JS, tanpa pustaka eksternal */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const ROUTES = ["dashboard", "konfigurasi", "target", "riwayat"];
const FLOW = 1.5;
let targets = null, histRows = [];

async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => (t.hidden = true), 2800);
}
function optFor(week) { const w = targets && targets.weekly[week - 1]; return w ? w.theta_opt : null; }
function fmtTime(ts) { return String(ts).replace("T", " ").slice(0, 16); }

/* ---------- routing ---------- */
function route() {
  const r = (location.hash.replace("#/", "") || "dashboard");
  const cur = ROUTES.includes(r) ? r : "dashboard";
  ROUTES.forEach((x) => { $("page-" + x).hidden = x !== cur; });
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === cur));
  refresh();
}
window.addEventListener("hashchange", route);
function currentRoute() { const r = location.hash.replace("#/", ""); return ROUTES.includes(r) ? r : "dashboard"; }

/* ---------- grafik canvas ---------- */
function setupCanvas(cv) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = parseInt(cv.getAttribute("height"), 10);
  cv.width = w * dpr; cv.height = h * dpr;
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  return {g, w, h};
}
function drawLines(cv, series, opts) {
  const {g, w, h} = setupCanvas(cv);
  const m = {l: 44, r: 12, t: 10, b: 28};
  const ymin = opts.ymin, ymax = opts.ymax;
  const xs = series.flatMap((s) => s.pts.map((p) => p[0]));
  if (!xs.length) return;
  const xmin = Math.min(...xs), xmax = Math.max(...xs) || 1;
  const X = (x) => m.l + ((x - xmin) / ((xmax - xmin) || 1)) * (w - m.l - m.r);
  const Y = (y) => h - m.b - ((y - ymin) / (ymax - ymin)) * (h - m.t - m.b);
  g.font = "12px Segoe UI, Arial"; g.fillStyle = "#6b7b73"; g.strokeStyle = "#e3eae6"; g.lineWidth = 1;
  for (let y = ymin; y <= ymax; y += 10) {
    g.beginPath(); g.moveTo(m.l, Y(y)); g.lineTo(w - m.r, Y(y)); g.stroke();
    g.textAlign = "right"; g.fillText(y, m.l - 6, Y(y) + 4);
  }
  g.textAlign = "center";
  const ticks = opts.xticks || [];
  ticks.forEach((t) => { g.fillText(t.label, X(t.x), h - 8); });
  series.forEach((s) => {
    g.strokeStyle = s.color; g.lineWidth = s.width || 1.6; g.setLineDash(s.dash || []);
    g.beginPath();
    s.pts.forEach((p, i) => {
      if (s.step && i > 0) g.lineTo(X(p[0]), Y(s.pts[i - 1][1]));
      i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]));
    });
    g.stroke(); g.setLineDash([]);
  });
}

/* ---------- Dashboard ---------- */
async function loadDashboard() {
  const [lat, cfg, hRL, hKV] = await Promise.all([
    api("/api/latest"), api("/api/config"),
    api("/api/history?group=RL&limit=300"), api("/api/history?group=KONV&limit=300")]);
  const b = $("badge");
  b.className = "badge " + (lat.esp32_online ? "on" : "off");
  b.textContent = lat.esp32_online ? "ESP32 online" : "ESP32 offline";
  $("weekinfo").textContent = cfg.current_week ? `HST ${cfg.hst} · Minggu ${cfg.current_week}/10` : "Tanam belum dimulai";
  const rl = lat.RL;
  const limit = cfg.theta_max_jenuh;
  if (rl) {
    $("m-theta").textContent = fmt(rl.theta) + "%";
    $("m-theta-sub").textContent = `Target ${optFor(rl.week)}% · θ(t+1) ${fmt(rl.theta_next)}%`;
    $("m-temp").textContent = fmt(rl.temp) + " °C"; $("m-rh").textContent = fmt(rl.rh, 0) + " %";
    const over = rl.theta_next > limit || rl.theta >= limit;
    const s = $("m-sat"); s.textContent = over ? "MELEWATI" : "AMAN"; s.className = over ? "bad" : "ok";
    $("m-act").textContent = `Aksi terakhir: ${rl.action_min} mnt (${fmt(rl.water_l)} L)` + (rl.safety ? " · interlock" : "");
  }
  $("chart-empty").hidden = !!(hRL.items.length || hKV.items.length);
  const ser = [];
  const t0 = (it) => new Date(it.ts).getTime() / 86400000;
  const pts = (items) => items.map((i) => [t0(i), i.theta]);
  ser.push({color: "#e07b00", pts: pts(hKV.items)});
  ser.push({color: "#1f8a4c", pts: pts(hRL.items), width: 2});
  const base = hRL.items.length ? hRL.items : hKV.items;
  ser.push({color: "#2b6cb0", dash: [6, 4], step: true, width: 2, pts: base.map((i) => [t0(i), optFor(i.week)])});
  if (base.length) ser.push({color: "#d62839", dash: [4, 4], pts: [[t0(base[0]), limit], [t0(base[base.length - 1]), limit]]});
  const ticks = [];
  if (base.length) {
    const a = t0(base[0]), z = t0(base[base.length - 1]);
    for (let k = 0; k < 6; k++) { const x = a + ((z - a) * k) / 5; ticks.push({x, label: new Date(x * 86400000).toISOString().slice(5, 10)}); }
  }
  drawLines($("chart"), ser, {ymin: 30, ymax: 100, xticks: ticks});
  const tb = $("log-table").querySelector("tbody");
  tb.innerHTML = hRL.items.slice(-12).reverse().map((r) =>
    `<tr><td>${esc(fmtTime(r.ts))}</td><td>#${r.q_state_index}</td><td>${r.action_min}${r.safety ? ' <span class="tag warn">interlock</span>' : ""}</td>` +
    `<td>${fmt(r.water_l)}</td><td>${fmt(r.theta_next)}</td><td>${fmt(r.reward, 2)}</td><td>${esc(targets.weekly[r.week - 1].phase)}</td></tr>`).join("") ||
    '<tr><td colspan="7" class="muted">Belum ada keputusan.</td></tr>';
}

/* ---------- Konfigurasi ---------- */
let cfgLoaded = false;
async function loadConfig(force) {
  const cfg = await api("/api/config");
  $("cfg-week").textContent = cfg.current_week ? `Hari ini: HST ${cfg.hst}, minggu ${cfg.current_week} dari 10.` : "Tanggal tanam belum tercapai.";
  if (cfgLoaded && !force) return;
  cfgLoaded = true;
  $("c-start").value = cfg.start_date;
  ["c-t1", "c-t2", "c-t3"].forEach((id, i) => ($(id).value = cfg.eval_times[i]));
  $("c-max").value = cfg.theta_max_jenuh; $("c-dead").value = cfg.deadband;
}
$("cfg-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/config", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
      start_date: $("c-start").value, eval_times: [$("c-t1").value, $("c-t2").value, $("c-t3").value],
      theta_max_jenuh: Number($("c-max").value), deadband: Number($("c-dead").value)})});
    $("cfg-msg").textContent = "Konfigurasi tersimpan."; toast("Konfigurasi tersimpan"); loadConfig(true);
  } catch (err) { $("cfg-msg").textContent = "Gagal: " + err.message; }
});
$("btn-seed").addEventListener("click", async () => {
  try { const r = await api("/api/seed", {method: "POST"}); toast(`Data demo terisi (${r.inserted} baris)`); refresh(); }
  catch (err) { toast("Gagal: " + err.message); }
});

/* ---------- Target & Tabel Q ---------- */
async function loadTarget() {
  const q = await api("/api/qtable");
  $("tg-table").querySelector("tbody").innerHTML = targets.rows.map((r) =>
    `<tr><td>M${esc(r.weeks)}</td><td>${esc(r.phase)}</td><td>${r.theta_min}</td><td>${r.theta_max}</td><td><b>${r.theta_opt}</b></td></tr>`).join("");
  const wk = targets.weekly;
  const mk = (key, color, dash) => ({color, dash, step: true, width: 2, pts: wk.map((w, i) => [i + 1, w[key]]).concat([[11, wk[9][key]]])});
  const ticks = wk.map((w, i) => ({x: i + 1, label: "M" + (i + 1)}));
  drawLines($("tg-chart"), [mk("theta_max", "#9fb7a8", [4, 4]), mk("theta_min", "#9fb7a8", [4, 4]), mk("theta_opt", "#2b6cb0"),
    {color: "#d62839", dash: [4, 4], pts: [[1, 80], [11, 80]]}], {ymin: 30, ymax: 90, xticks: ticks});
  $("q-shape").textContent = q.shape.join("×"); $("q-source").textContent = q.source + ` · α=${q.alpha}, γ=${q.gamma}`;
  const all = q.top_states.flatMap((s) => s.q), lo = Math.min(...all), hi = Math.max(...all);
  $("q-table").querySelector("tbody").innerHTML = q.top_states.map((s) => {
    const cells = s.q.map((v, i) => {
      const t = hi === lo ? 0.5 : (v - lo) / (hi - lo), hue = 10 + 110 * t;
      return `<td style="background:hsl(${hue},65%,${88 - 12 * t}%);${i === s.q.indexOf(Math.max(...s.q)) ? "font-weight:700;outline:2px solid #1f8a4c;outline-offset:-2px" : ""}">${fmt(v, 2)}</td>`;
    }).join("");
    return `<tr><td>#${s.state_index}</td><td>${s.theta_bin * 10}–${s.theta_bin * 10 + 10}%</td><td>M${s.week}</td><td>${s.visits}</td>${cells}<td>${s.best_action_min} mnt</td></tr>`;
  }).join("");
}

/* ---------- Riwayat & Evaluasi ---------- */
async function loadHistory() {
  const g = $("f-group").value, w = $("f-week").value;
  let url = "/api/history?limit=5000"; if (g) url += "&group=" + g; if (w) url += "&week=" + w;
  const [h, s] = await Promise.all([api(url), api("/api/summary")]);
  histRows = h.items;
  $("e-rmse-rl").textContent = fmt(s.RL.rmse, 2); $("e-rmse-kv").textContent = "KONV: " + fmt(s.KONV.rmse, 2);
  $("e-viol-rl").textContent = fmt(s.RL.violation_pct, 1) + "%"; $("e-viol-kv").textContent = "KONV: " + fmt(s.KONV.violation_pct, 1) + "%";
  $("e-save").textContent = fmt(s.water_saving_pct, 1) + "%";
  $("e-water").textContent = `RL ${fmt(s.RL.total_water_l, 0)} L · KONV ${fmt(s.KONV.total_water_l, 0)} L`;
  const a = s.RL.actions; $("e-act").textContent = `${a[0]}/${a[2]}/${a[5]}/${a[8]}`;
  $("h-count").textContent = `${histRows.length} baris`;
  $("h-table").querySelector("tbody").innerHTML = histRows.slice(-500).reverse().map((r) =>
    `<tr><td>${esc(fmtTime(r.ts))}</td><td>${r.group}</td><td>${r.week}</td><td>${r.session}</td><td>${fmt(r.theta)}</td><td>${fmt(r.temp)}</td><td>${fmt(r.rh, 0)}</td>` +
    `<td>${fmt(r.theta_next)}</td><td>${r.action_min}</td><td>${fmt(r.water_l)}</td><td>${fmt(r.reward, 2)}</td><td>${r.safety ? "ya" : "-"}</td></tr>`).join("");
}
$("f-group").addEventListener("change", loadHistory);
$("f-week").addEventListener("change", loadHistory);
$("btn-csv").addEventListener("click", () => {
  const cols = ["ts", "group", "week", "session", "theta", "temp", "rh", "theta_next", "action_min", "water_l", "reward", "safety", "q_state_index", "device_id"];
  const lines = [cols.join(",")].concat(histRows.map((r) => cols.map((c) => JSON.stringify(r[c] === undefined ? "" : r[c])).join(",")));
  const url = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], {type: "text/csv;charset=utf-8"}));
  const a = document.createElement("a"); a.href = url; a.download = "riwayat_irigasi.csv"; a.click(); URL.revokeObjectURL(url);
});

/* ---------- loop ---------- */
async function refresh() {
  try {
    if (!targets) targets = await api("/api/targets");
    if ($("f-week").options.length === 1) for (let i = 1; i <= 10; i++) $("f-week").add(new Option("Minggu " + i, i));
    const r = currentRoute();
    if (r === "dashboard") await loadDashboard();
    else if (r === "konfigurasi") await loadConfig();
    else if (r === "target") await loadTarget();
    else await loadHistory();
  } catch (e) {
    $("badge").className = "badge off"; $("badge").textContent = "Server tidak terjangkau";
  }
}
window.addEventListener("resize", () => refresh());
route();
setInterval(refresh, 5000);
