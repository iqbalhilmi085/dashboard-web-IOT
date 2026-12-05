#!/usr/bin/env python3
"""Validasi alur sensor -> website memakai logika firmware yang sebenarnya.

firmware/esp32_qlearning/irigasi_core.h dikompilasi dengan g++ (firmware/test/test_core.cpp):
  1. uji unit C++: median & validasi ADC mentah, DHT22, pompa + pemutus darurat, jadwal,
     konfigurasi dari server, antrean kirim ulang;
  2. state & reward C++ dibandingkan dengan server.py;
  3. 70 HST data mentah (derau, lonjakan, probe tercabut, DHT gagal) diolah firmware lalu
     payload-nya dikirim ke server, kemudian kurva yang tersimpan diperiksa.

Jalankan:  python test_firmware.py    (dilewati bila g++ tidak ada)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date

import server as srv

HERE = os.path.dirname(os.path.abspath(__file__))
TEST_DIR = os.path.join(HERE, "firmware", "test")
GXX = shutil.which("g++")


def http(url, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@unittest.skipUnless(GXX, "g++ tidak ditemukan; uji firmware dilewati")
class TestFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp()
        cls.exe = os.path.join(cls.tmpdir, "test_core.exe")
        subprocess.run([GXX, "-std=c++11", "-O2", "-Wall", "-o", cls.exe, "test_core.cpp"],
                       cwd=TEST_DIR, check=True)
        cls.db = os.path.join(cls.tmpdir, "uji.db")
        cls.httpd = srv.make_server(cls.db, "127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.httpd.store.conn.close()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def run_exe(self, *args):
        r = subprocess.run([self.exe, *args], capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_01_uji_unit_firmware(self):
        code, out, err = self.run_exe("unit")
        self.assertEqual(code, 0, out + err)
        self.assertIn("0 gagal", out)

    def test_02_state_dan_reward_sama_dengan_server(self):
        code, out, _ = self.run_exe("vektor")
        self.assertEqual(code, 0)
        n = 0
        for line in out.splitlines():
            p = line.split()
            if p[0] == "S":
                th, t, rh, w, s = float(p[1]), float(p[2]), float(p[3]), int(p[4]), int(p[5])
                self.assertEqual(srv.state_index(th, t, rh, w), s, line)
            else:
                th, w, a, r = float(p[1]), int(p[2]), int(p[3]), float(p[4])
                tg = srv.target_for_week(w)
                exp = srv.reward_fn(th, tg["theta_opt"], tg["theta_min"], tg["theta_max"], a)
                self.assertAlmostEqual(exp, r, places=2, msg=line)
            n += 1
        self.assertGreater(n, 8000)

    def test_03_data_mentah_sampai_kurva_website(self):
        # konfigurasi diambil dari server, seperti sinkronKonfigurasi() di ESP32
        http(self.base + "/api/config", "PUT",
             {"start_date": "2026-09-24", "eval_times": ["06:30", "11:45", "17:00"]})
        st, cfg = http(self.base + "/api/config")
        self.assertEqual(st, 200)
        cfg_file = os.path.join(self.tmpdir, "config.json")
        with open(cfg_file, "w") as f:
            json.dump(cfg, f)

        code, out, err = self.run_exe("pipeline", cfg_file)
        self.assertEqual(code, 0, err)
        payloads = [json.loads(l) for l in out.splitlines()]
        # 70 hari x 3 sesi, satu sesi dilewati karena probe tercabut
        self.assertEqual(len(payloads), 209, err)
        self.assertIn("hari 20 sesi 1 dilewati: TERPUTUS", err)

        for p in payloads:
            st, resp = http(self.base + "/api/telemetry", "POST", p)
            self.assertEqual(st, 201, (p, resp))
        # kirim ulang semuanya (mis. antrean ESP32 setelah Wi-Fi pulih): tidak boleh menggandakan
        for p in payloads[:30]:
            self.assertEqual(http(self.base + "/api/telemetry", "POST", p)[0], 201)

        items = http(self.base + "/api/history?group=RL&limit=5000")[1]["items"]
        self.assertEqual(len(items), 209)
        start = date(2026, 9, 24)
        for it in items:
            d = date.fromisoformat(it["ts"][:10])
            self.assertEqual(it["week"], min(10, (d - start).days // 7 + 1), it["ts"])
            self.assertIn(it["ts"][11:16], cfg["eval_times"])
            self.assertTrue(it["ts"].endswith(":00"))
            # state yang dilaporkan konsisten dengan data yang dilaporkan
            self.assertEqual(it["q_state_index"], srv.state_index(it["theta"], it["temp"], it["rh"], it["week"]))
            self.assertLessEqual(it["water_l"], it["action_min"] * srv.FLOW_L_PER_MIN + 1e-3)

        # kurva bersambung: theta sesi berikutnya dekat dengan theta_next sesi sebelumnya
        for a, b in zip(items, items[1:]):
            if (date.fromisoformat(b["ts"][:10]) - date.fromisoformat(a["ts"][:10])).days <= 1:
                self.assertLess(abs(b["theta"] - a["theta_next"]), 8.0, (a["ts"], b["ts"]))

        # kebijakan Q terlatih + interlock menjaga media di bawah batas jenuh dan dekat target
        summ = http(self.base + "/api/summary")[1]["RL"]
        self.assertEqual(summ["violation_pct"], 0.0)
        self.assertLess(summ["rmse"], 8.0)
        print("\n  pipeline firmware -> server: %d baris, RMSE %.2f%%, pelanggaran %.1f%%, air %.1f L"
              % (summ["n"], summ["rmse"], summ["violation_pct"], summ["total_water_l"]))

    def test_04_sesi_yang_tidak_cocok_konfigurasi_ditolak(self):
        p = {"device_id": "X", "group": "RL", "ts": "2026-09-25T07:00:00", "week": 1, "session": "07:00",
             "theta": 60, "temp": 28, "rh": 60, "theta_next": 62, "action_min": 2, "reward": 7.0,
             "safety": False, "q_state_index": srv.state_index(60, 28, 60, 1), "water_l": 0.33}
        http(self.base + "/api/config", "PUT", {"eval_times": ["06:30", "11:45", "17:00"]})
        self.assertEqual(http(self.base + "/api/telemetry", "POST", p)[0], 400)


if __name__ == "__main__":
    sys.exit(0 if unittest.main(verbosity=2, exit=False).result.wasSuccessful() else 1)
