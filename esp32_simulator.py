#!/usr/bin/env python3
"""Simulator ESP32: mengirim telemetri 1 hari (3 sesi) ke POST /api/telemetry.

Minggu tanam dihitung otomatis dari tanggal tanam di server (seperti currentWeek()
pada firmware) dan kelembapan awal melanjutkan data terakhir kelompok tersebut,
sehingga kurva di dasbor bersambung. Keduanya masih bisa ditimpa dengan --week/--theta0.

Contoh:
  python esp32_simulator.py                      # hari ini, kedua kelompok
  python esp32_simulator.py --group RL --date 2026-10-02
  python esp32_simulator.py --week 6 --group BOTH --date 2026-02-10 --theta0 66
"""
import argparse
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import date, datetime

from server import (ACTIONS, BASE_TEMP, FLOW_L_PER_MIN, SESSIONS, irrigation_gain, reward_fn,
                    state_index, target_for_week, water_loss)

DEFAULT_THETA0 = 62.0


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read())


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read())


def week_for(day, start):
    """Minggu tanam 1-10 dari tanggal (dibatasi seperti constrain() di firmware)."""
    return min(10, max(1, (day - start).days // 7 + 1))


def last_theta_before(base, group, day):
    """theta awal hari `day` = theta_next sesi terakhir sebelum hari itu dikurangi
    kehilangan air semalam. None jika belum ada data atau datanya tidak bersambung."""
    items = get("%s/api/history?group=%s&limit=5000" % (base, group))["items"]
    prev = [it for it in items if it["ts"] < day.isoformat()]
    if not prev:
        return None
    last = prev[-1]
    last_day = date.fromisoformat(last["ts"][:10])
    if (day - last_day).days > 1:
        return None
    return max(20.0, last["theta_next"] - water_loss(2, last["week"], last["temp"]))


def simulate_day(url, group, week, day, theta, limit=80.0, rnd=None, deadband=2.0, sessions=None):
    rnd = rnd or random.Random()
    tg = target_for_week(week)
    sess_list = list(sessions) if sessions else list(SESSIONS)
    for i, sess in enumerate(sess_list):
        temp = BASE_TEMP[i] + rnd.uniform(-1.5, 1.5)
        rh = max(35, min(95, 85 - (temp - 24) * 2.2 + rnd.uniform(-4, 4)))
        gain = irrigation_gain(theta)
        safety = False
        if group == "RL":
            if theta >= min(limit, tg["theta_max"]):
                a, safety = 0, True
            elif tg["theta_opt"] - theta <= deadband:
                a = 0
            else:
                a = min(ACTIONS, key=lambda x: abs(x - (tg["theta_opt"] - theta) / gain))
        else:
            a = 5 if i in (0, 2) else 0
        tn = max(0.0, min(95.0, theta + gain * a + rnd.gauss(0, 0.3)))
        h, m = map(int, sess.split(":"))
        payload = {
            "device_id": "ESP32-SIM-" + group, "group": group,
            "ts": datetime(day.year, day.month, day.day, h, m).isoformat(),
            "week": week, "session": sess, "theta": round(theta, 2), "temp": round(temp, 1),
            "rh": round(rh, 1), "theta_next": round(tn, 2), "action_min": a,
            "reward": round(reward_fn(tn, tg["theta_opt"], tg["theta_min"], tg["theta_max"], a, limit), 2),
            "safety": safety, "q_state_index": state_index(theta, temp, rh, week),
            "water_l": round(a * FLOW_L_PER_MIN, 4),
        }
        status, resp = post(url, payload)
        print("%s %s M%d %s theta=%.1f A=%d theta'=%.1f -> HTTP %d id=%s" % (
            payload["ts"], group, week, sess, theta, a, tn, status, resp.get("id")))
        if i < len(sess_list) - 1:
            theta = max(20.0, tn - water_loss(i, week, temp))
    return max(20.0, tn - water_loss(len(sess_list) - 1, week, temp))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8000/api/telemetry")
    ap.add_argument("--group", choices=["RL", "KONV", "BOTH"], default="BOTH")
    ap.add_argument("--week", type=int, default=None,
                    help="minggu tanam 1-10 (bawaan: dihitung dari tanggal tanam di server)")
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--theta0", type=float, default=None,
                    help="kelembapan awal (bawaan: lanjutan data terakhir, atau %.0f)" % DEFAULT_THETA0)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    groups = ["RL", "KONV"] if a.group == "BOTH" else [a.group]
    base = a.url.split("/api/")[0]
    day = date.fromisoformat(a.date)
    try:
        cfg = get(base + "/api/config")
        if a.week is None:
            start = date.fromisoformat(cfg["start_date"])
            hst = (day - start).days + 1
            if not 1 <= hst <= 70:
                print("Peringatan: %s adalah HST %d, di luar siklus 1-70 HST (tanggal tanam %s). "
                      "Minggu dibatasi ke 1-10; atur --date atau tanggal tanam di halaman Konfigurasi."
                      % (day, hst, start), file=sys.stderr)
            week = week_for(day, start)
        else:
            if not 1 <= a.week <= 10:
                ap.error("--week harus 1-10")
            week = a.week
        for g in groups:
            theta0 = a.theta0
            if theta0 is None:
                theta0 = last_theta_before(base, g, day)
            if theta0 is None:
                theta0 = DEFAULT_THETA0
            simulate_day(a.url, g, week, day, theta0, limit=cfg["theta_max_jenuh"],
                         rnd=random.Random(a.seed), deadband=cfg["deadband"],
                         sessions=cfg["eval_times"])
    except urllib.error.URLError as e:
        print("Gagal terhubung ke server:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
