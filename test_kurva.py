#!/usr/bin/env python3
"""Validasi data kurva dasbor: tanpa data ganda, minggu & kelembapan bersambung, bin theta benar.

Jalankan:  python test_kurva.py
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, timedelta

import esp32_simulator as sim
import server as srv


def http(url, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read())


class TestKurva(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        cls.httpd = srv.make_server(cls.tmp.name, "127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        http(cls.base + "/api/seed", "POST")
        cls.cfg = http(cls.base + "/api/config")[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.httpd.store.conn.close()
        os.unlink(cls.tmp.name)

    def history(self, group):
        return http("%s/api/history?group=%s&limit=5000" % (self.base, group))[1]["items"]

    def test_01_kirim_ulang_tidak_menggandakan_sesi(self):
        row = dict(self.history("RL")[-1])
        n = len(self.history("RL"))
        row.pop("id")
        row["theta_next"] = 55.5
        row["ts"] = row["ts"][:16]          # 'YYYY-MM-DDTHH:MM' = sesi yang sama
        st, resp = http(self.base + "/api/telemetry", "POST", row)
        self.assertEqual(st, 201)
        items = self.history("RL")
        self.assertEqual(len(items), n)
        self.assertEqual(items[-1]["theta_next"], 55.5)
        self.assertEqual(items[-1]["id"], resp["id"])

    def test_02_tidak_ada_timestamp_ganda(self):
        for g in srv.GROUPS:
            ts = [i["ts"] for i in self.history(g)]
            self.assertEqual(len(ts), len(set(ts)), g)
            self.assertEqual(ts, sorted(ts), g)

    def test_03_minggu_sesuai_tanggal_tanam(self):
        start = date.fromisoformat(self.cfg["start_date"])
        for g in srv.GROUPS:
            for i in self.history(g):
                self.assertEqual(i["week"], sim.week_for(date.fromisoformat(i["ts"][:10]), start), i["ts"])

    def test_04_simulator_melanjutkan_minggu_dan_theta(self):
        start = date.fromisoformat(self.cfg["start_date"])
        last = self.history("RL")[-1]
        day = date.fromisoformat(last["ts"][:10]) + timedelta(days=1)
        theta0 = sim.last_theta_before(self.base, "RL", day)
        self.assertIsNotNone(theta0)
        # theta awal hari baru = theta_next terakhir dikurangi kehilangan air semalam (< 6 poin)
        self.assertLess(abs(theta0 - last["theta_next"]), 6)
        sim.simulate_day(self.base + "/api/telemetry", "RL", sim.week_for(day, start), day, theta0)
        new = [i for i in self.history("RL") if i["ts"].startswith(day.isoformat())]
        self.assertEqual(len(new), 3)
        self.assertTrue(all(i["week"] == 10 for i in new))
        self.assertLess(abs(new[0]["theta"] - theta0), 0.01)

    def test_05_simulator_tidak_menyambung_hari_yang_terputus(self):
        last = self.history("KONV")[-1]
        day = date.fromisoformat(last["ts"][:10]) + timedelta(days=5)
        self.assertIsNone(sim.last_theta_before(self.base, "KONV", day))

    def test_06_label_bin_theta_sesuai_state_index(self):
        for theta in (35, 40, 44.9, 45, 62.3, 79.9, 80, 85):
            b = srv.decode_state(srv.state_index(theta, 28, 60, 1))["theta_bin"]
            lo, hi, _ = srv.theta_bin_range(b)
            if theta == 80:
                self.assertEqual(b, 8)
                continue
            self.assertTrue(lo is None or theta >= lo, (theta, b))
            self.assertTrue(hi is None or theta < hi, (theta, b))
        q = http(self.base + "/api/qtable")[1]
        for s in q["top_states"]:
            self.assertEqual(s["theta_range"], srv.theta_bin_range(s["theta_bin"])[2])


if __name__ == "__main__":
    sys.exit(0 if unittest.main(verbosity=2, exit=False).result.wasSuccessful() else 1)
