#!/usr/bin/env python3
"""Simulator ESP32: mengirim telemetri 1 hari (3 sesi) ke POST /api/telemetry.

Contoh:
  python esp32_simulator.py --week 3 --group RL
  python esp32_simulator.py --week 6 --group BOTH --date 2026-02-10 --theta0 66
"""
import argparse
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import date, datetime

from server import (ACTIONS, FLOW_L_PER_MIN, SESSIONS, reward_fn, state_index,
                    target_for_week)


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read())


def simulate_day(url, group, week, day, theta, limit=80.0, rnd=None, deadband=2.0):
    rnd = rnd or random.Random()
    tg = target_for_week(week)
    base_temp = [26.0, 33.0, 30.0]
    loss_frac = [0.35, 0.35, 0.30]
    for i, sess in enumerate(SESSIONS):
        temp = base_temp[i] + rnd.uniform(-1.5, 1.5)
        rh = max(35, min(95, 85 - (temp - 24) * 2.2 + rnd.uniform(-4, 4)))
        gain = 1.6 * max(0.25, (95 - theta) / 35)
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
            "water_l": a * FLOW_L_PER_MIN,
        }
        status, resp = post(url, payload)
        print("%s %s %s theta=%.1f A=%d theta'=%.1f -> HTTP %d id=%s" % (
            payload["ts"], group, sess, theta, a, tn, status, resp.get("id")))
        theta = max(20.0, tn - loss_frac[i] * 9 * 0.8)
    return theta


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8000/api/telemetry")
    ap.add_argument("--group", choices=["RL", "KONV", "BOTH"], default="BOTH")
    ap.add_argument("--week", type=int, default=1)
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--theta0", type=float, default=62.0)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    groups = ["RL", "KONV"] if a.group == "BOTH" else [a.group]
    try:
        for g in groups:
            simulate_day(a.url, g, a.week, date.fromisoformat(a.date), a.theta0, rnd=random.Random(a.seed))
    except urllib.error.URLError as e:
        print("Gagal terhubung ke server:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
