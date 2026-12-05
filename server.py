#!/usr/bin/env python3
"""Server dashboard IoT - Optimasi Jadwal Irigasi Smart Greenhouse (Q-Learning, melon).

Hanya stdlib Python 3.13: http.server + sqlite3 + json.
Jalankan:  python server.py [--port 8000] [--db iot.db]
"""
import argparse
import json
import math
import mimetypes
import random
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
QTABLE_PATH = BASE_DIR / "firmware" / "esp32_qlearning" / "q_table.h"
ROOT_DIR = BASE_DIR.parent
DIAGRAMS_DIR = ROOT_DIR / "diagrams"
GAMBAR_DIR = ROOT_DIR / "Proposal_TA_LaTeX" / "gambar"

ACTIONS = (0, 2, 5, 8)           # durasi penyiraman (menit)
SESSIONS = ("07:00", "12:00", "16:30")
GROUPS = ("RL", "KONV")
FLOW_L_PER_MIN = 0.1667          # 5 dripper x 2.0 L/jam = 0.1667 L/menit
N_STATES = 1200                  # 10 (theta) x 4 (suhu) x 3 (RH) x 10 (minggu)
ONLINE_WINDOW_S = 1200           # ESP32 dianggap online bila kirim data <= 20 menit

# (minggu_awal, minggu_akhir, theta_min, theta_max, theta_opt)
TARGET_ROWS = [
    (1, 2, 60, 70, 65),
    (3, 4, 65, 75, 70),
    (5, 5, 60, 70, 65),
    (6, 8, 68, 78, 73),
    (9, 9, 52, 62, 57),
    (10, 10, 45, 55, 50),
]
PHASES = {1: "Vegetatif awal", 2: "Vegetatif awal", 3: "Vegetatif aktif", 4: "Vegetatif aktif",
          5: "Pembungaan", 6: "Pembesaran buah", 7: "Pembesaran buah", 8: "Pembesaran buah",
          9: "Pematangan", 10: "Menjelang panen"}

# Model neraca air sederhana (dipakai bersama oleh data demo dan esp32_simulator.py)
ET_WEEK = [0.6, 0.6, 0.8, 0.8, 0.9, 1.0, 1.0, 1.0, 0.7, 0.5]   # faktor ET per minggu
LOSS_FRAC = [0.35, 0.35, 0.30]   # porsi kehilangan air 07->12, 12->16:30, 16:30->07
BASE_TEMP = [26.0, 33.0, 30.0]   # suhu dasar tiap sesi (°C)


def water_loss(sess_idx, week, temp, et_scale=1.0):
    """Penurunan theta (%) dari satu sesi evaluasi ke sesi berikutnya."""
    return LOSS_FRAC[sess_idx] * 9 * ET_WEEK[week - 1] * et_scale * (1 + (temp - 28) / 40)


def irrigation_gain(theta):
    """Kenaikan theta (%) per menit penyiraman; makin basah media, makin kecil."""
    return 1.6 * max(0.25, (95 - theta) / 35)


TEMP_BIN_LABELS = ("<24°C", "24–28°C", "28–31°C", ">31°C")
RH_BIN_LABELS = ("<55%", "55–75%", ">75%")
_QTABLE_CACHE = None


def load_trained_qtable():
    """Muat tabel Q 1200x4 terlatih dari firmware/esp32_qlearning/q_table.h bila tersedia."""
    global _QTABLE_CACHE
    if _QTABLE_CACHE is not None:
        return _QTABLE_CACHE or None
    if not QTABLE_PATH.is_file():
        _QTABLE_CACHE = False
        return None
    table = {}
    txt = QTABLE_PATH.read_text(encoding="utf-8", errors="ignore")
    for m in re.finditer(r"\{([^{}]+)\},?\s*//\s*state\s+(\d+)", txt):
        vals = [round(float(x.strip().rstrip("fF")), 4) for x in m.group(1).split(",")]
        if len(vals) == len(ACTIONS):
            table[int(m.group(2))] = vals
    _QTABLE_CACHE = table if len(table) == N_STATES else False
    return _QTABLE_CACHE or None


def theta_bin_range(b):
    """Rentang kelembapan untuk indeks bin theta (sama dengan state_index & firmware)."""
    if b == 0:
        return None, 40, "<40%"
    if b == 9:
        return 80, None, ">80%"
    lo = 40 + 5 * (b - 1)
    hi = lo + 5
    return lo, hi, ("%d–%d%%" % (lo, hi))


def theta_bin_center(b):
    lo, hi, _ = theta_bin_range(b)
    if lo is None:
        return 35.0
    if hi is None:
        return 85.0
    return (lo + hi) / 2


def normalize_ts(ts):
    """ISO-8601 -> bentuk baku 'YYYY-MM-DDTHH:MM:SS' agar satu sesi tidak tersimpan ganda."""
    dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return dt.isoformat(timespec="seconds")


DEFAULT_CONFIG = {
    "start_date": "2026-01-05",
    "eval_times": list(SESSIONS),
    "theta_max_jenuh": 80,
    "deadband": 2,
}


def target_for_week(week):
    for a, b, tmin, tmax, opt in TARGET_ROWS:
        if a <= week <= b:
            return {"week": week, "theta_min": tmin, "theta_max": tmax, "theta_opt": opt}
    raise ValueError("minggu di luar 1-10")


def reward_fn(theta_next, theta_opt, theta_min, theta_max, action_min, limit=80.0):
    """R = R_target - P_jenuh - 0.20*A (persis sesuai bab metodologi)."""
    if theta_min <= theta_next <= theta_max:
        r_target = 10 - abs(theta_next - theta_opt)
    else:
        r_target = -2 * abs(theta_next - theta_opt)
    p_jenuh = 0 if theta_next <= limit else 100 + 5 * (theta_next - limit)
    return r_target - p_jenuh - 0.20 * action_min


def state_index(theta, temp, rh, week):
    if theta < 40:
        t = 0
    elif theta > 80:
        t = 9
    elif theta == 80:
        t = 8
    else:
        t = int((theta - 40) // 5) + 1
    tb = 0 if temp < 24 else 1 if temp < 28 else 2 if temp <= 31 else 3
    rb = 0 if rh < 55 else 1 if rh <= 75 else 2
    return ((t * 4 + tb) * 3 + rb) * 10 + (week - 1)


def decode_state(idx):
    w = idx % 10
    rest = idx // 10
    rb = rest % 3
    rest //= 3
    return {"theta_bin": rest // 4, "temp_bin": rest % 4, "rh_bin": rb, "week": w + 1}


SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL, grp TEXT NOT NULL, ts TEXT NOT NULL,
  week INTEGER NOT NULL, session TEXT NOT NULL,
  theta REAL NOT NULL, temp REAL NOT NULL, rh REAL NOT NULL, theta_next REAL NOT NULL,
  action_min INTEGER NOT NULL, reward REAL NOT NULL, safety INTEGER NOT NULL,
  q_state_index INTEGER NOT NULL, water_l REAL NOT NULL, received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tel_grp_ts ON telemetry(grp, ts);
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

COLS = ["id", "device_id", "grp", "ts", "week", "session", "theta", "temp", "rh",
        "theta_next", "action_min", "reward", "safety", "q_state_index", "water_l"]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def row_to_dict(r):
    d = dict(zip(COLS, r))
    d["group"] = d.pop("grp")
    d["safety"] = bool(d["safety"])
    return d


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class Store:
    """Lapisan data SQLite (satu koneksi + lock)."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            # Satu kelompok hanya boleh punya satu baris per waktu evaluasi.
            # Baris ganda dari basis data lama dibuang (yang terbaru dipertahankan).
            self.conn.execute(
                "DELETE FROM telemetry WHERE id NOT IN (SELECT MAX(id) FROM telemetry GROUP BY grp, ts)")
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_tel_grp_ts ON telemetry(grp, ts)")
            self.conn.commit()

    # ---- config
    def get_config(self):
        cfg = dict(DEFAULT_CONFIG)
        with self.lock:
            for k, v in self.conn.execute("SELECT key, value FROM config"):
                cfg[k] = json.loads(v)
        return cfg

    def set_config(self, data):
        if not isinstance(data, dict):
            raise ApiError(400, "Body harus objek JSON")
        cfg = self.get_config()
        new = {}
        if "start_date" in data:
            try:
                date.fromisoformat(str(data["start_date"]))
            except ValueError:
                raise ApiError(400, "start_date harus format YYYY-MM-DD")
            new["start_date"] = str(data["start_date"])
        if "eval_times" in data:
            et = data["eval_times"]
            if not isinstance(et, list) or len(et) != 3:
                raise ApiError(400, "eval_times harus daftar 3 jam 'HH:MM'")
            parsed = []
            for t in et:
                try:
                    dt = datetime.strptime(str(t), "%H:%M")
                except ValueError:
                    raise ApiError(400, "eval_times harus format HH:MM")
                parsed.append(dt.strftime("%H:%M"))
            if len(set(parsed)) != 3:
                raise ApiError(400, "eval_times tidak boleh memiliki jam duplikat")
            if parsed != sorted(parsed):
                raise ApiError(400, "eval_times harus berurutan dari pagi ke sore")
            new["eval_times"] = parsed
        if "theta_max_jenuh" in data:
            v = data["theta_max_jenuh"]
            if not is_num(v) or not 50 <= v <= 100:
                raise ApiError(400, "theta_max_jenuh harus 50-100")
            new["theta_max_jenuh"] = v
        if "deadband" in data:
            v = data["deadband"]
            if not is_num(v) or not 0 <= v <= 10:
                raise ApiError(400, "deadband harus 0-10")
            new["deadband"] = v
        if not new:
            raise ApiError(400, "Tidak ada field konfigurasi yang valid")
        with self.lock:
            for k, v in new.items():
                self.conn.execute("INSERT OR REPLACE INTO config(key,value) VALUES(?,?)",
                                  (k, json.dumps(v)))
            self.conn.commit()
        cfg.update(new)
        return cfg

    # ---- telemetry
    def validate_telemetry(self, d):
        if not isinstance(d, dict):
            raise ApiError(400, "Body harus objek JSON")
        req = ["device_id", "group", "ts", "week", "session", "theta", "temp", "rh",
               "theta_next", "action_min", "reward", "safety", "q_state_index"]
        miss = [k for k in req if k not in d]
        if miss:
            raise ApiError(400, "Field wajib hilang: " + ", ".join(miss))
        if not isinstance(d["device_id"], str) or not d["device_id"].strip():
            raise ApiError(400, "device_id harus string tidak kosong")
        if d["group"] not in GROUPS:
            raise ApiError(400, "group harus 'RL' atau 'KONV'")
        try:
            d["ts"] = normalize_ts(d["ts"])
        except ValueError:
            raise ApiError(400, "ts harus ISO-8601")
        if isinstance(d["week"], bool) or not isinstance(d["week"], int) or not 1 <= d["week"] <= 10:
            raise ApiError(400, "week harus bilangan bulat 1-10")
        allowed_sessions = tuple(self.get_config()["eval_times"])
        if d["session"] not in allowed_sessions:
            raise ApiError(400, "session harus salah satu dari " + ", ".join(allowed_sessions))
        for k in ("theta", "theta_next"):
            if not is_num(d[k]) or not 0 <= d[k] <= 100:
                raise ApiError(400, k + " harus angka 0-100")
        if not is_num(d["temp"]) or not -40 <= d["temp"] <= 80:
            raise ApiError(400, "temp harus angka -40..80")
        if not is_num(d["rh"]) or not 0 <= d["rh"] <= 100:
            raise ApiError(400, "rh harus angka 0-100")
        if isinstance(d["action_min"], bool) or d["action_min"] not in ACTIONS:
            raise ApiError(400, "action_min harus salah satu dari 0, 2, 5, 8")
        if not is_num(d["reward"]):
            raise ApiError(400, "reward harus angka")
        if not isinstance(d["safety"], bool):
            raise ApiError(400, "safety harus boolean")
        q = d["q_state_index"]
        if isinstance(q, bool) or not isinstance(q, int) or not 0 <= q < N_STATES:
            raise ApiError(400, "q_state_index harus bilangan bulat 0-1199")
        water = d.get("water_l", d["action_min"] * FLOW_L_PER_MIN)
        if not is_num(water) or water < 0:
            raise ApiError(400, "water_l harus angka >= 0")
        d["water_l"] = round(float(water), 4)
        return d

    def insert_telemetry(self, d):
        d = self.validate_telemetry(d)
        # Kirim ulang untuk sesi yang sama (mis. ESP32 retry) menimpa baris lama, bukan menambah.
        with self.lock:
            self.conn.execute(
                "INSERT INTO telemetry(device_id,grp,ts,week,session,theta,temp,rh,theta_next,"
                "action_min,reward,safety,q_state_index,water_l,received_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(grp, ts) DO UPDATE SET device_id=excluded.device_id, week=excluded.week, "
                "session=excluded.session, theta=excluded.theta, temp=excluded.temp, rh=excluded.rh, "
                "theta_next=excluded.theta_next, action_min=excluded.action_min, reward=excluded.reward, "
                "safety=excluded.safety, q_state_index=excluded.q_state_index, water_l=excluded.water_l, "
                "received_at=excluded.received_at",
                (d["device_id"], d["group"], d["ts"], d["week"], d["session"], d["theta"],
                 d["temp"], d["rh"], d["theta_next"], d["action_min"], d["reward"],
                 int(d["safety"]), d["q_state_index"], d["water_l"], time.time()))
            self.conn.commit()
            return self.conn.execute("SELECT id FROM telemetry WHERE grp=? AND ts=?",
                                     (d["group"], d["ts"])).fetchone()[0]

    def latest(self):
        out = {"RL": None, "KONV": None}
        last_seen = None
        with self.lock:
            for g in GROUPS:
                r = self.conn.execute("SELECT %s FROM telemetry WHERE grp=? ORDER BY ts DESC, id DESC LIMIT 1"
                                      % ",".join(COLS), (g,)).fetchone()
                if r:
                    out[g] = row_to_dict(r)
            r = self.conn.execute("SELECT MAX(received_at) FROM telemetry").fetchone()
            if r and r[0] is not None:
                last_seen = r[0]
        age = None if last_seen is None else max(0.0, time.time() - last_seen)
        out["esp32_online"] = age is not None and age <= ONLINE_WINDOW_S
        out["last_seen_seconds"] = age
        return out

    def history(self, group=None, week=None, limit=100):
        q, args = "SELECT %s FROM telemetry" % ",".join(COLS), []
        cond = []
        if group:
            cond.append("grp=?")
            args.append(group)
        if week:
            cond.append("week=?")
            args.append(week)
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY ts DESC, id DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.conn.execute(q, args).fetchall()
        rows.reverse()
        return [row_to_dict(r) for r in rows]

    def summary(self):
        cfg = self.get_config()
        limit = cfg["theta_max_jenuh"]
        res = {"basis": "theta_next (kelembapan media setelah aksi)", "theta_max_jenuh": limit}
        for g in GROUPS:
            with self.lock:
                rows = self.conn.execute(
                    "SELECT week, theta_next, action_min, water_l FROM telemetry WHERE grp=?", (g,)).fetchall()
            n = len(rows)
            counts = {str(a): 0 for a in ACTIONS}
            se = 0.0
            viol = 0
            water = 0.0
            for week, tn, a, w in rows:
                opt = target_for_week(week)["theta_opt"]
                se += (tn - opt) ** 2
                viol += 1 if tn > limit else 0
                water += w
                counts[str(a)] += 1
            res[g] = {
                "n": n,
                "rmse": round(math.sqrt(se / n), 4) if n else None,
                "violation_pct": round(100.0 * viol / n, 4) if n else None,
                "total_water_l": round(water, 4),
                "avg_water_l": round(water / n, 4) if n else None,
                "actions": counts,
            }
        rl_avg, kv_avg = res["RL"]["avg_water_l"], res["KONV"]["avg_water_l"]
        res["water_saving_pct"] = (
            round(100.0 * (kv_avg - rl_avg) / kv_avg, 4)
            if (rl_avg is not None and kv_avg is not None and kv_avg > 0)
            else None
        )
        return res

    # ---- seed
    def seed(self):
        cfg = self.get_config()
        limit = cfg["theta_max_jenuh"]
        deadband = cfg["deadband"]
        sessions = cfg["eval_times"]
        start = date.fromisoformat(cfg["start_date"])
        rnd = random.Random(42)
        rows = []
        now = time.time()
        for g in GROUPS:
            theta = 62.0
            for day in range(70):
                week = day // 7 + 1
                tg = target_for_week(week)
                et_scale = 0.85 + 0.3 * rnd.random()
                for i, sess in enumerate(sessions):
                    temp = BASE_TEMP[i] + rnd.uniform(-1.5, 1.5) + 0.2 * (week - 5)
                    rh = max(35, min(95, 85 - (temp - 24) * 2.2 + rnd.uniform(-4, 4)))
                    th = max(0.0, min(100.0, theta + rnd.gauss(0, 0.4)))
                    gain = irrigation_gain(th)
                    safety = False
                    if g == "RL":
                        if th >= min(limit, tg["theta_max"]):
                            a, safety = 0, True
                        else:
                            d = tg["theta_opt"] - th
                            if d <= deadband:
                                a = 0
                            else:
                                need = d / gain
                                a = min(ACTIONS, key=lambda x: abs(x - need))
                    else:
                        a = 5 if i in (0, 2) else 0
                    tn = max(0.0, min(95.0, th + gain * a + rnd.gauss(0, 0.3)))
                    r = reward_fn(tn, tg["theta_opt"], tg["theta_min"], tg["theta_max"], a, limit)
                    h, m = map(int, sess.split(":"))
                    ts = datetime(start.year, start.month, start.day, h, m) + timedelta(days=day)
                    rows.append((("ESP32-RL-01" if g == "RL" else "ESP32-KONV-01") + "-DEMO", g,
                                 ts.isoformat(), week, sess, round(th, 2), round(temp, 1),
                                 round(rh, 1), round(tn, 2), a, round(r, 2), int(safety),
                                 state_index(th, temp, rh, week), round(a * FLOW_L_PER_MIN, 4), now))
                    theta = max(20.0, tn - water_loss(i, week, temp, et_scale))
        with self.lock:
            self.conn.execute("DELETE FROM telemetry")
            self.conn.executemany(
                "INSERT INTO telemetry(device_id,grp,ts,week,session,theta,temp,rh,theta_next,"
                "action_min,reward,safety,q_state_index,water_l,received_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.commit()
        return {"inserted": len(rows), "days": 70, "sessions_per_day": 3, "groups": list(GROUPS)}

    # ---- q-table (ringkasan dari firmware/esp32_qlearning/q_table.h terlatih, fallback estimasi reward)
    def qtable(self):
        cfg = self.get_config()
        limit = cfg["theta_max_jenuh"]
        trained = load_trained_qtable()
        with self.lock:
            visits = self.conn.execute(
                "SELECT q_state_index, COUNT(*) c FROM telemetry WHERE grp='RL' "
                "GROUP BY q_state_index ORDER BY c DESC, q_state_index LIMIT 10").fetchall()
        if visits:
            top = visits
            source = (
                "10 state RL paling sering dikunjungi (nilai Q terlatih dari firmware/esp32_qlearning/q_table.h)"
                if trained else
                "10 state RL paling sering dikunjungi (estimasi reward 1 langkah)"
            )
        else:
            top = [(state_index(60 + (5 * i) % 20, 28, 70, 1 + i % 10), 0) for i in range(10)]
            source = (
                "10 state contoh (belum ada data; nilai Q terlatih dari firmware/esp32_qlearning/q_table.h)"
                if trained else
                "10 state contoh (belum ada data)"
            )
        rows = []
        for idx, cnt in top:
            s = decode_state(idx)
            center = theta_bin_center(s["theta_bin"])
            tg = target_for_week(s["week"])
            if trained and idx in trained:
                q = [round(v, 3) for v in trained[idx]]
            else:
                q = [round(reward_fn(min(100, center + irrigation_gain(center) * a), tg["theta_opt"],
                                     tg["theta_min"], tg["theta_max"], a, limit), 3) for a in ACTIONS]
            rows.append({"state_index": idx, "visits": cnt, **s, "theta_center": center,
                         "theta_range": theta_bin_range(s["theta_bin"])[2],
                         "temp_range": TEMP_BIN_LABELS[s["temp_bin"]],
                         "rh_range": RH_BIN_LABELS[s["rh_bin"]],
                         "q": q, "best_action_min": ACTIONS[q.index(max(q))]})
        return {"shape": [N_STATES, len(ACTIONS)], "actions_min": list(ACTIONS), "alpha": 0.10,
                "gamma": 0.90, "trained": bool(trained), "source": source, "top_states": rows}


def current_week(cfg):
    try:
        start = date.fromisoformat(cfg["start_date"])
    except ValueError:
        return None, None
    hst = (date.today() - start).days + 1
    if hst < 1:
        return hst, None
    return hst, min(10, (hst - 1) // 7 + 1)


class Handler(BaseHTTPRequestHandler):
    server_version = "IrigasiDash/1.0"

    def log_message(self, fmt, *args):  # senyap
        pass

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # Browser wajib memeriksa versi terbaru (app.js lama di cache membuat perbaikan tidak terlihat)
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Content-Length tidak valid")
        if n < 0:
            raise ApiError(400, "Content-Length tidak valid")
        if n > 1_000_000:
            raise ApiError(413, "Body terlalu besar")
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "JSON tidak valid")

    def do_OPTIONS(self):
        self._send(204, b"")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def _redirect(self, location, status=302):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, method):
        url = urlparse(self.path)
        raw_path = url.path
        if method == "GET" and raw_path == "/portal":
            return self._redirect("/portal/", 301)
        if method == "GET" and raw_path == "/favicon.ico":
            return self._send(204, b"")
        path = raw_path.rstrip("/") or "/"
        try:
            if path.startswith("/api/"):
                status, data = self._api(method, path, parse_qs(url.query))
                self._send(status, data)
            elif method == "GET" and path.startswith("/go/"):
                slug = path[len("/go/"):]
                links_file = DIAGRAMS_DIR / "links.json"
                if not links_file.is_file():
                    raise ApiError(404, "Daftar tautan tidak ditemukan")
                links = json.loads(links_file.read_text(encoding="utf-8"))
                dest = links.get(slug)
                if not dest:
                    raise ApiError(404, "Tautan tidak ditemukan")
                self._redirect(dest, 302)
            elif method == "GET":
                self._static(path)
            else:
                raise ApiError(405, "Metode tidak diizinkan")
        except ApiError as e:
            self._send(e.status, {"error": e.message})
        except Exception as e:  # pragma: no cover
            self._send(500, {"error": "Kesalahan server: %s" % e})

    def _api(self, method, path, qs):
        st = self.server.store
        routes = {
            ("POST", "/api/telemetry"): lambda: (201, {"status": "ok", "id": st.insert_telemetry(self._body())}),
            ("GET", "/api/latest"): lambda: (200, st.latest()),
            ("GET", "/api/history"): lambda: (200, self._history(qs)),
            ("GET", "/api/config"): lambda: (200, self._config()),
            ("PUT", "/api/config"): lambda: (200, self._put_config()),
            ("GET", "/api/targets"): lambda: (200, self._targets()),
            ("GET", "/api/summary"): lambda: (200, st.summary()),
            ("GET", "/api/qtable"): lambda: (200, st.qtable()),
            ("POST", "/api/seed"): lambda: (201, st.seed()),
        }
        fn = routes.get((method, path))
        if fn:
            return fn()
        if any(p == path for (_, p) in routes):
            raise ApiError(405, "Metode tidak diizinkan")
        raise ApiError(404, "Endpoint tidak ditemukan")

    def _history(self, qs):
        group = qs.get("group", [None])[0]
        if group and group not in GROUPS:
            raise ApiError(400, "group harus RL atau KONV")
        week = qs.get("week", [None])[0]
        if week:
            if not week.isdigit() or not 1 <= int(week) <= 10:
                raise ApiError(400, "week harus 1-10")
            week = int(week)
        lim = qs.get("limit", ["100"])[0]
        if not lim.isdigit() or not 1 <= int(lim) <= 5000:
            raise ApiError(400, "limit harus 1-5000")
        return {"group": group, "week": week, "items": self.server.store.history(group, week, int(lim))}

    def _config(self):
        cfg = self.server.store.get_config()
        hst, wk = current_week(cfg)
        cfg["hst"], cfg["current_week"] = hst, wk
        return cfg

    def _put_config(self):
        self.server.store.set_config(self._body())
        return self._config()

    def _targets(self):
        rows = [{"weeks": "%d-%d" % (a, b) if a != b else str(a), "week_start": a, "week_end": b,
                 "theta_min": lo, "theta_max": hi, "theta_opt": opt, "phase": PHASES[a]}
                for a, b, lo, hi, opt in TARGET_ROWS]
        weekly = [dict(target_for_week(w), phase=PHASES[w]) for w in range(1, 11)]
        return {"rows": rows, "weekly": weekly}

    def _serve_file(self, base_dir, rel_path):
        target = (base_dir / rel_path.lstrip("/")).resolve()
        if base_dir.resolve() not in target.parents or not target.is_file():
            raise ApiError(404, "Tidak ditemukan")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if str(target).endswith(".svg"):
            ctype = "image/svg+xml; charset=utf-8"
        elif ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    def _static(self, path):
        if path == "/portal" or path.startswith("/portal/"):
            rel = path[len("/portal"):] or "/index.html"
            if rel == "/":
                rel = "/index.html"
            return self._serve_file(DIAGRAMS_DIR, rel)
        if path.startswith("/gambar/"):
            return self._serve_file(GAMBAR_DIR, path[len("/gambar"):])
        if path == "/":
            path = "/index.html"
        return self._serve_file(STATIC_DIR, path)


def make_server(db_path="iot.db", host="127.0.0.1", port=8000):
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    srv.store = Store(db_path)
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--db", default=str(BASE_DIR / "iot.db"))
    a = ap.parse_args()
    srv = make_server(a.db, a.host, a.port)
    print("Dashboard: http://%s:%d  (Ctrl+C untuk berhenti)" % (a.host, srv.server_address[1]))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
