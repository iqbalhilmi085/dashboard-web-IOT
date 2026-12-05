#!/usr/bin/env python3
"""Pengujian otomatis (Black-Box Testing) Web Push & API Dashboard IoT-RL.

Menguji skenario WP-01 s.d. WP-07 sesuai Tabel Pengujian di Bab III:
  WP-01: POST /api/telemetry (push data RL & KONV dari simulator ESP32)
  WP-02: POST /api/telemetry (validasi safety interlock theta >= 80%)
  WP-03: POST /api/telemetry (penolakan JSON tidak valid -> HTTP 400)
  WP-04: GET /api/latest & GET /api/history (pembaruan metrik & grafik)
  WP-05: PUT /api/config (ubah tanggal tanam, sesi evaluasi, batas jenuh)
  WP-06: GET /api/qtable & GET /api/summary (dimensi 1200x4 & evaluasi RL vs KONV)
  WP-07: GET /api/targets & GET / (kurva target mingguan & halaman utama web)
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date

import esp32_simulator as sim
import server as srv


def http_req(url, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            body = r.read().decode("utf-8")
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


class TestWebPush(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        cls.httpd = srv.make_server(cls.tmp.name, host="127.0.0.1", port=0)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.httpd.store.conn.close()
        if os.path.exists(cls.tmp.name):
            os.unlink(cls.tmp.name)

    def test_01_state_index_matches_bab3(self):
        # Contoh numerik Bab III: theta=54.8, T=28.5, RH=64.0, week=9 -> s=438
        self.assertEqual(srv.state_index(54.8, 28.5, 64.0, 9), 438)

    def test_02_wp01_push_telemetry_simulator(self):
        # Push 1 hari penuh (3 sesi) RL dan KONV via esp32_simulator
        sim.simulate_day(f"{self.base}/api/telemetry", "RL", 9, date(2026, 3, 3), 54.8)
        sim.simulate_day(f"{self.base}/api/telemetry", "KONV", 9, date(2026, 3, 3), 54.8)
        st, body = http_req(f"{self.base}/api/latest")
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertTrue(d["esp32_online"])
        self.assertIsNotNone(d["RL"])
        self.assertIsNotNone(d["KONV"])

    def test_03_wp02_safety_interlock_push(self):
        payload = {
            "device_id": "ESP32-RL-01",
            "group": "RL",
            "ts": "2026-03-04T07:00:00",
            "week": 9,
            "session": "07:00",
            "theta": 82.0,
            "temp": 27.5,
            "rh": 70.0,
            "theta_next": 82.0,
            "action_min": 0,
            "reward": -170.0,
            "safety": True,
            "q_state_index": srv.state_index(82.0, 27.5, 70.0, 9),
            "water_l": 0.0,
        }
        st, body = http_req(f"{self.base}/api/telemetry", method="POST", payload=payload)
        self.assertEqual(st, 201)
        self.assertTrue(json.loads(body).get("id"))

    def test_04_wp03_reject_invalid_payload(self):
        bad = {"device_id": "X", "group": "RL", "ts": "2026-03-04T07:00:00",
               "week": 15, "session": "07:00", "theta": 50, "temp": 28, "rh": 60,
               "theta_next": 50, "action_min": 3, "reward": 0, "safety": False,
               "q_state_index": 0, "water_l": 0}
        st, _ = http_req(f"{self.base}/api/telemetry", method="POST", payload=bad)
        self.assertEqual(st, 400)

    def test_05_wp04_history_filter(self):
        st, body = http_req(f"{self.base}/api/history?group=RL&week=9&limit=50")
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertEqual(d["group"], "RL")
        self.assertGreaterEqual(len(d["items"]), 4)

    def test_06_wp05_config_update(self):
        cfg = {"start_date": "2026-01-10", "eval_times": ["07:00", "12:00", "16:30"],
               "theta_max_jenuh": 80, "deadband": 2.0}
        st, body = http_req(f"{self.base}/api/config", method="PUT", payload=cfg)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["start_date"], "2026-01-10")

    def test_07_wp06_qtable_and_summary(self):
        st_q, body_q = http_req(f"{self.base}/api/qtable")
        self.assertEqual(st_q, 200)
        dq = json.loads(body_q)
        self.assertEqual(dq["shape"], [1200, 4])

        st_s, body_s = http_req(f"{self.base}/api/summary")
        self.assertEqual(st_s, 200)
        ds = json.loads(body_s)
        self.assertIn("RL", ds)
        self.assertIn("KONV", ds)

    def test_08_wp07_targets_and_frontend_html(self):
        st_t, body_t = http_req(f"{self.base}/api/targets")
        self.assertEqual(st_t, 200)
        self.assertEqual(len(json.loads(body_t)["weekly"]), 10)

        st_h, body_h = http_req(f"{self.base}/")
        self.assertEqual(st_h, 200)
        self.assertIn("Irigasi Smart Greenhouse", body_h)

        st_head, body_head = http_req(f"{self.base}/", method="HEAD")
        self.assertEqual(st_head, 200)
        self.assertEqual(body_head, "")

    def test_09_qtable_bins_and_trained_source(self):
        st_q, body_q = http_req(f"{self.base}/api/qtable")
        self.assertEqual(st_q, 200)
        dq = json.loads(body_q)
        self.assertTrue(dq["trained"])
        for row in dq["top_states"]:
            _, _, expected_range = srv.theta_bin_range(row["theta_bin"])
            self.assertEqual(row["theta_range"], expected_range)
            self.assertIn("temp_range", row)
            self.assertIn("rh_range", row)

    def test_10_custom_eval_times_sync_and_validation(self):
        # Tolak jadwal duplikat / tidak urut
        st_bad, _ = http_req(f"{self.base}/api/config", method="PUT",
                             payload={"eval_times": ["16:30", "07:00", "07:00"]})
        self.assertEqual(st_bad, 400)

        # Simpan jadwal kustom dan pastikan telemetry + seed menerima jadwal tersebut
        custom = ["06:30", "12:30", "17:00"]
        st_ok, _ = http_req(f"{self.base}/api/config", method="PUT", payload={"eval_times": custom})
        self.assertEqual(st_ok, 200)
        payload = {
            "device_id": "ESP32-RL-01", "group": "RL", "ts": "2026-03-05T06:30:00",
            "week": 9, "session": "06:30", "theta": 55.0, "temp": 27.0, "rh": 65.0,
            "theta_next": 57.5, "action_min": 2, "reward": 9.1, "safety": False,
            "q_state_index": srv.state_index(55.0, 27.0, 65.0, 9), "water_l": 0.3334,
        }
        st_tel, _ = http_req(f"{self.base}/api/telemetry", method="POST", payload=payload)
        self.assertEqual(st_tel, 201)

        st_seed, _ = http_req(f"{self.base}/api/seed", method="POST", payload={})
        self.assertEqual(st_seed, 201)
        _, body_hist = http_req(f"{self.base}/api/history?group=RL&limit=3")
        self.assertEqual([x["session"] for x in json.loads(body_hist)["items"]], custom)

        # Kembalikan jadwal baku
        http_req(f"{self.base}/api/config", method="PUT", payload={"eval_times": list(srv.SESSIONS)})

    def test_11_summary_normalized_per_session_and_upsert(self):
        with self.httpd.store.lock:
            self.httpd.store.conn.execute("DELETE FROM telemetry")
            self.httpd.store.conn.commit()
        # RL 2 hari (6 sesi), KONV 1 hari (3 sesi) -> tetap hemat per sesi, bukan negatif
        sim.simulate_day(f"{self.base}/api/telemetry", "RL", 3, date(2026, 2, 1), 62.0, rnd=sim.random.Random(1))
        sim.simulate_day(f"{self.base}/api/telemetry", "RL", 3, date(2026, 2, 2), 62.0, rnd=sim.random.Random(2))
        sim.simulate_day(f"{self.base}/api/telemetry", "KONV", 3, date(2026, 2, 1), 62.0, rnd=sim.random.Random(1))
        _, body_s = http_req(f"{self.base}/api/summary")
        ds = json.loads(body_s)
        self.assertEqual(ds["RL"]["n"], 6)
        self.assertEqual(ds["KONV"]["n"], 3)
        self.assertGreater(ds["water_saving_pct"], 0)

        # Kirim ulang sesi yang sama -> menimpa (jumlah baris tetap 6)
        sim.simulate_day(f"{self.base}/api/telemetry", "RL", 3, date(2026, 2, 1), 62.0, rnd=sim.random.Random(1))
        _, body_s2 = http_req(f"{self.base}/api/summary")
        self.assertEqual(json.loads(body_s2)["RL"]["n"], 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
