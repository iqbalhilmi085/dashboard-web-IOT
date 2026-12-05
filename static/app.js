"use strict";
/* Dashboard Irigasi Smart Greenhouse – vanilla JS, tanpa pustaka eksternal */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const fmtPct = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d) + "%");
const ROUTES = ["dashboard", "konfigurasi", "target", "riwayat"];
let targets = null, histRows = [], refreshSeq = 0;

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
  const dpr = window.devicePixelRatio || 1;
  const w = Math.round(cv.clientWidth);
  const h = Number(cv.dataset.h || (cv.dataset.h = cv.getAttribute("height") || "340"));
  if (!w || !h) return null;
  // Kunci tinggi CSS tetap agar tidak ikut membesar tiap refresh pada layar HiDPI (dpr > 1)
  cv.style.height = h + "px";
  const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
  if (cv.width !== pw) cv.width = pw;
  if (cv.height !== ph) cv.height = ph;
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  return {g, w, h};
}

function drawLines(cv, series, opts) {
  const ctx = setupCanvas(cv);
  if (!ctx) return;
  const {g, w, h} = ctx;
  const m = {l: 48, r: 24, t: 12, b: 28};
  const ymin = opts.ymin, ymax = opts.ymax;
  const xs = series.flatMap((s) => s.pts.map((p) => p[0]));
  if (!xs.length) return;
  const xmin = opts.xmin !== undefined ? opts.xmin : Math.min(...xs);
  const xmax = opts.xmax !== undefined ? opts.xmax : Math.max(...xs);
  const plotW = w - m.l - m.r, plotH = h - m.t - m.b;
  const singleX = Math.abs(xmax - xmin) < 1e-9;
  const X = (x) => (singleX ? m.l + plotW / 2 : m.l + ((x - xmin) / (xmax - xmin)) * plotW);
  const Y = (y) => h - m.b - ((y - ymin) / (ymax - ymin)) * plotH;

  g.font = "12px Segoe UI, Arial"; g.fillStyle = "#6b7b73"; g.strokeStyle = "#e3eae6"; g.lineWidth = 1;
  for (let y = ymin; y <= ymax; y += 10) {
    const py = Y(y);
    g.beginPath(); g.moveTo(m.l, py); g.lineTo(w - m.r, py); g.stroke();
    g.textAlign = "right"; g.fillText(y + "%", m.l - 6, py + 4);
  }
  g.textAlign = "center";
  (opts.xticks || []).forEach((t) => { g.fillText(t.label, X(t.x), h - 8); });

  // Clip seluruh garis & area arsir ke dalam kotak plot agar tidak meluber melewati sumbu
  g.save();
  g.beginPath(); g.rect(m.l, m.t, plotW, plotH); g.clip();
  if (opts.band && opts.band.upper.length) {
    const up = opts.band.upper, lo = opts.band.lower;
    g.fillStyle = opts.band.color || "rgba(31,138,76,0.10)";
    g.beginPath();
    up.forEach((p, i) => {
      if (i && opts.band.step) g.lineTo(X(p[0]), Y(up[i - 1][1]));
      i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]));
    });
    for (let i = lo.length - 1; i >= 0; i--) {
      if (i < lo.length - 1 && opts.band.step) g.lineTo(X(lo[i + 1][0]), Y(lo[i][1]));
      g.lineTo(X(lo[i][0]), Y(lo[i][1]));
    }
    g.closePath(); g.fill();
  }
  series.forEach((s) => {
    if (!s.pts.length) return;
    g.strokeStyle = s.color; g.lineWidth = s.width || 1.6; g.setLineDash(s.dash || []);
    g.beginPath();
    const dots = [];
    s.pts.forEach((p, i) => {
      const prev = s.pts[i - 1], next = s.pts[i + 1];
      const breakBefore = !prev || (s.gap && p[0] - prev[0] > s.gap);
      const breakAfter = !next || (s.gap && next[0] - p[0] > s.gap);
      if (breakBefore) {
        g.moveTo(X(p[0]), Y(p[1]));
        if (breakAfter && !s.dash) dots.push(p);
        return;
      }
      if (s.step) g.lineTo(X(p[0]), Y(prev[1]));
      g.lineTo(X(p[0]), Y(p[1]));
    });
    g.stroke(); g.setLineDash([]);
    if (dots.length) {
      g.fillStyle = s.color;
      dots.forEach((p) => { g.beginPath(); g.arc(X(p[0]), Y(p[1]), 3.5, 0, Math.PI * 2); g.fill(); });
    }
  });
  g.restore();
}

/* ts "YYYY-MM-DDTHH:MM[:SS]" -> nomor hari (desimal). Dihitung dari teks, bukan new Date(ts),
   agar posisi titik tidak bergeser oleh zona waktu browser. */
function dayNum(ts) {
  const [d, t = "00:00"] = String(ts).split("T");
  const [y, mo, da] = d.split("-").map(Number), [h, mi] = t.split(":").map(Number);
  return Date.UTC(y, mo - 1, da) / 864e5 + (h * 60 + mi) / 1440;
}
function dayLabel(x) { return new Date(Math.floor(x) * 864e5).toISOString().slice(5, 10); }
function timeLabel(x, withDate) {
  const iso = new Date(Math.round(x * 864e5)).toISOString();
  return withDate ? iso.slice(5, 10) + " " + iso.slice(11, 16) : iso.slice(11, 16);
}

function buildTicks(a, z, daily) {
  const span = z - a;
  if (Math.abs(span) < 1e-9) {
    return [{x: a, label: daily ? dayLabel(a) : timeLabel(a, true)}];
  }
  if (!daily && span < 1.5) {
    const sameDay = Math.floor(a) === Math.floor(z);
    const ticks = [];
    for (let k = 0; k < 4; k++) {
      const x = a + (span * k) / 3;
      const lbl = sameDay ? (k === 0 ? timeLabel(x, true) : timeLabel(x, false)) : timeLabel(x, true);
      if (!ticks.length || ticks[ticks.length - 1].label !== lbl) ticks.push({x, label: lbl});
    }
    return ticks;
  }
  const n = Math.min(6, Math.max(2, Math.round(span) + 1));
  const ticks = [];
  for (let k = 0; k < n; k++) {
    const x = a + (span * k) / (n - 1);
    const lbl = dayLabel(x);
    if (!ticks.length || ticks[ticks.length - 1].label !== lbl) ticks.push({x, label: lbl});
  }
  return ticks;
}

/* Kelompokkan per tanggal: rata-rata theta_next harian, minggu = minggu sesi terakhir hari itu. */
function dailyMean(items) {
  const by = new Map();
  items.forEach((i) => {
    const k = i.ts.slice(0, 10);
    const o = by.get(k) || {x: Math.floor(dayNum(i.ts)) + 0.5, sum: 0, n: 0, week: i.week};
    o.sum += i.theta_next; o.n += 1; o.week = i.week; by.set(k, o);
  });
  return [...by.values()].sort((a, b) => a.x - b.x).map((o) => ({x: o.x, y: o.sum / o.n, week: o.week}));
}

function updateHeader(lat, cfg) {
  const b = $("badge");
  b.className = "badge " + (lat.esp32_online ? "on" : "off");
  b.textContent = lat.esp32_online ? "ESP32 online" : "ESP32 offline";
  if (!cfg.current_week) $("weekinfo").textContent = "Tanam belum dimulai";
  else if (cfg.hst > 70) $("weekinfo").textContent = `HST ${cfg.hst} · Siklus selesai (M10/10)`;
  else $("weekinfo").textContent = `HST ${cfg.hst} · Minggu ${cfg.current_week}/10`;
}

/* ---------- Dashboard ---------- */
async function loadDashboard(lat, cfg, seq) {
  const [hRL, hKV] = await Promise.all([
    api("/api/history?group=RL&limit=1000"), api("/api/history?group=KONV&limit=1000")]);
  if (seq !== refreshSeq) return;
  const rl = lat.RL;
  const limit = cfg.theta_max_jenuh;
  $("m-limit-lbl").textContent = limit;
  if ($("opt-session") && cfg.eval_times) {
    $("opt-session").textContent = "Per sesi (" + cfg.eval_times.map((t) => t.replace(":", ".")).join(", ") + ")";
  }
  if (rl) {
    $("m-theta").textContent = fmt(rl.theta) + "%";
    $("m-theta-sub").textContent = `Target ${optFor(rl.week)}% · θ(t+1) ${fmt(rl.theta_next)}%`;
    $("m-temp").textContent = fmt(rl.temp) + " °C"; $("m-rh").textContent = fmt(rl.rh, 0) + " %";
    const over = rl.theta_next > limit;
    const s = $("m-sat"); s.textContent = over ? "MELEWATI" : "AMAN"; s.className = over ? "bad" : "ok";
    $("m-act").textContent = `Aksi terakhir: ${rl.action_min} mnt (${fmt(rl.water_l, 2)} L)` + (rl.safety ? " · interlock" : "");
  } else {
    $("m-theta").textContent = "–"; $("m-theta-sub").textContent = "";
    $("m-temp").textContent = "–"; $("m-rh").textContent = "–";
    const s = $("m-sat"); s.textContent = "–"; s.className = "";
    $("m-act").textContent = "Aksi terakhir: –";
  }
  $("chart-empty").hidden = !!(hRL.items.length || hKV.items.length);
  // Kurva memakai theta_next (θ setelah aksi) = dasar RMSE & pelanggaran pada /api/summary
  const daily = $("chart-mode").value === "daily";
  const gap = daily ? 1.5 : 0.75;   // sesi normal berjarak <= 14,5 jam; lebih dari itu = hari terlewat
  const toPts = (items) => daily
    ? dailyMean(items)
    : items.map((i) => ({x: dayNum(i.ts), y: i.theta_next, week: i.week}));
  const pKV = toPts(hKV.items), pRL = toPts(hRL.items);
  // Gabungkan domain waktu RL & KONV agar garis target, batas jenuh, dan sumbu X selalu penuh
  const byX = new Map();
  pKV.forEach((p) => byX.set(p.x, p.week));
  pRL.forEach((p) => byX.set(p.x, p.week));
  const timeline = [...byX.entries()].sort((u, v) => u[0] - v[0]).map(([x, week]) => ({x, week}));

  const ser = [
    {color: "#e07b00", gap, pts: pKV.map((p) => [p.x, p.y])},
    {color: "#1f8a4c", gap, width: 2, pts: pRL.map((p) => [p.x, p.y])},
    {color: "#2b6cb0", gap, dash: [6, 4], step: true, width: 2, pts: timeline.map((p) => [p.x, optFor(p.week)])},
  ];
  let ticks = [], xmin, xmax;
  if (timeline.length) {
    xmin = timeline[0].x; xmax = timeline[timeline.length - 1].x;
    ser.push({color: "#d62839", dash: [4, 4], pts: [[xmin, limit], [xmax, limit]]});
    ticks = buildTicks(xmin, xmax, daily);
  }
  const allY = [...pKV, ...pRL].map((p) => p.y);
  const minY = allY.length ? Math.min(...allY) : 30;
  const ymin = minY < 30 ? Math.max(0, Math.floor(minY / 10) * 10) : 30;
  drawLines($("chart"), ser, {ymin, ymax: 100, xmin, xmax, xticks: ticks});

  const tb = $("log-table").querySelector("tbody");
  tb.innerHTML = hRL.items.slice(-12).reverse().map((r) =>
    `<tr><td>${esc(fmtTime(r.ts))}</td><td>#${r.q_state_index}</td><td>${r.action_min}${r.safety ? ' <span class="tag warn">interlock</span>' : ""}</td>` +
    `<td>${fmt(r.water_l, 2)}</td><td>${fmt(r.theta_next)}</td><td>${fmt(r.reward, 2)}</td><td>${esc(targets.weekly[r.week - 1].phase)}</td></tr>`).join("") ||
    '<tr><td colspan="7" class="muted">Belum ada keputusan.</td></tr>';
}

/* ---------- Konfigurasi ---------- */
let cfgLoaded = false;
async function loadConfig(force, cfgObj) {
  const cfg = cfgObj || await api("/api/config");
  $("cfg-week").textContent = !cfg.current_week
    ? "Tanggal tanam belum tercapai."
    : cfg.hst > 70
      ? `Hari ini: HST ${cfg.hst}, siklus 70 HST telah selesai (minggu 10 dari 10).`
      : `Hari ini: HST ${cfg.hst}, minggu ${cfg.current_week} dari 10.`;
  if (cfgLoaded && !force) return;
  cfgLoaded = true;
  $("c-start").value = cfg.start_date;
  ["c-t1", "c-t2", "c-t3"].forEach((id, i) => ($(id).value = cfg.eval_times[i]));
  $("c-max").value = cfg.theta_max_jenuh; $("c-dead").value = cfg.deadband;
}
$("cfg-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const cfg = await api("/api/config", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
      start_date: $("c-start").value, eval_times: [$("c-t1").value, $("c-t2").value, $("c-t3").value],
      theta_max_jenuh: Number($("c-max").value), deadband: Number($("c-dead").value)})});
    $("cfg-msg").textContent = "Konfigurasi tersimpan."; toast("Konfigurasi tersimpan"); loadConfig(true, cfg);
  } catch (err) { $("cfg-msg").textContent = "Gagal: " + err.message; }
});
$("btn-seed").addEventListener("click", async () => {
  if (typeof confirm === "function" && !confirm("Tindakan ini akan menghapus seluruh data telemetri yang ada dan menggantinya dengan data demo 70 hari. Lanjutkan?")) return;
  try { const r = await api("/api/seed", {method: "POST"}); toast(`Data demo terisi (${r.inserted} baris)`); refresh(); }
  catch (err) { toast("Gagal: " + err.message); }
});

/* ---------- Target & Tabel Q ---------- */
async function loadTarget(cfg, seq) {
  const q = await api("/api/qtable");
  if (seq !== refreshSeq) return;
  const limit = cfg.theta_max_jenuh;
  $("tg-limit-lbl").textContent = limit;
  $("tg-table").querySelector("tbody").innerHTML = targets.rows.map((r) =>
    `<tr><td>M${esc(r.weeks)}</td><td>${esc(r.phase)}</td><td>${r.theta_min}</td><td>${r.theta_max}</td><td><b>${r.theta_opt}</b></td></tr>`).join("");
  const wk = targets.weekly;
  const mkPts = (key) => wk.map((w, i) => [i + 1, w[key]]).concat([[11, wk[9][key]]]);
  const mk = (key, color, dash) => ({color, dash, step: true, width: 2, pts: mkPts(key)});
  const ticks = wk.map((w, i) => ({x: i + 1.5, label: "M" + (i + 1)}));   // label di tengah tiap minggu
  const ymax = Math.max(90, Math.min(100, Math.ceil((limit + 5) / 10) * 10));
  drawLines($("tg-chart"), [
    mk("theta_max", "#9fb7a8", [4, 4]),
    mk("theta_min", "#9fb7a8", [4, 4]),
    mk("theta_opt", "#2b6cb0"),
    {color: "#d62839", dash: [4, 4], pts: [[1, limit], [11, limit]]},
  ], {
    ymin: 30, ymax, xmin: 1, xmax: 11, xticks: ticks,
    band: {upper: mkPts("theta_max"), lower: mkPts("theta_min"), step: true, color: "rgba(31,138,76,0.10)"},
  });
  $("q-shape").textContent = q.shape.join("×"); $("q-source").textContent = q.source + ` · α=${q.alpha}, γ=${q.gamma}`;
  const all = q.top_states.flatMap((s) => s.q), lo = Math.min(...all), hi = Math.max(...all);
  $("q-table").querySelector("tbody").innerHTML = q.top_states.map((s) => {
    const cells = s.q.map((v, i) => {
      const t = hi === lo ? 0.5 : (v - lo) / (hi - lo), hue = 10 + 110 * t;
      return `<td style="background:hsl(${hue},65%,${88 - 12 * t}%);${i === s.q.indexOf(Math.max(...s.q)) ? "font-weight:700;outline:2px solid #1f8a4c;outline-offset:-2px" : ""}">${fmt(v, 2)}</td>`;
    }).join("");
    return `<tr><td>#${s.state_index}</td><td>${esc(s.theta_range)}</td><td>${esc(s.temp_range || "–")}</td><td>${esc(s.rh_range || "–")}</td><td>M${s.week}</td><td>${s.visits}</td>${cells}<td>${s.best_action_min} mnt</td></tr>`;
  }).join("");
}

/* ---------- Riwayat & Evaluasi ---------- */
async function loadHistory(seq) {
  const g = $("f-group").value, w = $("f-week").value;
  let url = "/api/history?limit=5000"; if (g) url += "&group=" + g; if (w) url += "&week=" + w;
  const [h, s] = await Promise.all([api(url), api("/api/summary")]);
  if (seq !== undefined && seq !== refreshSeq) return;
  histRows = h.items;
  $("e-rmse-rl").textContent = fmt(s.RL.rmse, 2); $("e-rmse-kv").textContent = "KONV: " + fmt(s.KONV.rmse, 2);
  $("e-viol-rl").textContent = fmtPct(s.RL.violation_pct, 1); $("e-viol-kv").textContent = "KONV: " + fmtPct(s.KONV.violation_pct, 1);
  $("e-save").textContent = fmtPct(s.water_saving_pct, 1);
  const wDec = Math.max(s.RL.total_water_l || 0, s.KONV.total_water_l || 0) < 10 ? 2 : 1;
  $("e-water").textContent = `RL ${fmt(s.RL.total_water_l, wDec)} L · KONV ${fmt(s.KONV.total_water_l, wDec)} L`;
  const a = s.RL.actions; $("e-act").textContent = `${a[0]}/${a[2]}/${a[5]}/${a[8]}`;
  $("h-count").textContent = histRows.length > 500
    ? `${histRows.length} baris (menampilkan 500 terbaru)`
    : `${histRows.length} baris`;
  $("h-table").querySelector("tbody").innerHTML = histRows.slice(-500).reverse().map((r) =>
    `<tr><td>${esc(fmtTime(r.ts))}</td><td>${r.group}</td><td>${r.week}</td><td>${r.session}</td><td>${fmt(r.theta)}</td><td>${fmt(r.temp)}</td><td>${fmt(r.rh, 0)}</td>` +
    `<td>${fmt(r.theta_next)}</td><td>${r.action_min}</td><td>${fmt(r.water_l, 2)}</td><td>${fmt(r.reward, 2)}</td><td>${r.safety ? "ya" : "-"}</td></tr>`).join("");
}

function csvCell(v) {
  if (v === undefined || v === null) return "";
  const s = String(v);
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

$("chart-mode").addEventListener("change", () => refresh());
$("f-group").addEventListener("change", () => loadHistory());
$("f-week").addEventListener("change", () => loadHistory());
$("btn-csv").addEventListener("click", () => {
  const cols = ["ts", "group", "week", "session", "theta", "temp", "rh", "theta_next", "action_min", "water_l", "reward", "safety", "q_state_index", "device_id"];
  const lines = [cols.join(",")].concat(histRows.map((r) => cols.map((c) => csvCell(r[c])).join(",")));
  const url = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], {type: "text/csv;charset=utf-8"}));
  const a = document.createElement("a"); a.href = url; a.download = "riwayat_irigasi.csv"; a.click(); URL.revokeObjectURL(url);
});

/* ---------- loop ---------- */
async function refresh() {
  const seq = ++refreshSeq;
  try {
    const reqs = [api("/api/latest"), api("/api/config")];
    if (!targets) reqs.push(api("/api/targets"));
    const [lat, cfg, tg] = await Promise.all(reqs);
    if (seq !== refreshSeq) return;
    if (tg) targets = tg;
    updateHeader(lat, cfg);
    if ($("f-week").options.length === 1) for (let i = 1; i <= 10; i++) $("f-week").add(new Option("Minggu " + i, i));
    const r = currentRoute();
    if (r === "dashboard") await loadDashboard(lat, cfg, seq);
    else if (r === "konfigurasi") await loadConfig(false, cfg);
    else if (r === "target") await loadTarget(cfg, seq);
    else await loadHistory(seq);
  } catch (e) {
    if (seq !== refreshSeq) return;
    $("badge").className = "badge off"; $("badge").textContent = "Server tidak terjangkau";
  }
}
let resizeTimer = null;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(refresh, 150); });
route();
setInterval(refresh, 5000);
