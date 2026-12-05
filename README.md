# Dashboard Web IoT — Irigasi Tetes Smart Greenhouse (Q-Learning)

Dasbor pemantauan untuk sistem penjadwalan irigasi tetes tanaman melon berbasis ESP32 dan *Q-Learning* tabular. ESP32 mengirim telemetri ke server melalui HTTP POST (*web push*); server menyimpannya di SQLite dan menampilkannya pada dasbor empat halaman.

Hanya memakai pustaka standar Python 3 (`http.server`, `sqlite3`, `json`), tanpa instalasi paket tambahan.

## Struktur

| Berkas | Fungsi |
|---|---|
| `server.py` | Server HTTP REST + SQLite dan penyaji dasbor |
| `static/` | Antarmuka dasbor (HTML, CSS, JavaScript) |
| `esp32_simulator.py` | Simulator ESP32 untuk mengirim telemetri uji |
| `test_web_push.py` | Pengujian *black-box* komunikasi *web push* |
| `firmware/esp32_qlearning.ino` | Firmware ESP32 (sensor, *Q-Learning*, *safety interlock*, HTTP POST) |
| `firmware/q_table.h` | Tabel Q hasil pelatihan luring |

## Menjalankan

```bash
python server.py --host 127.0.0.1 --port 8000
```

Buka <http://127.0.0.1:8000/>. Basis data `iot.db` dibuat otomatis saat server pertama kali berjalan.

Mengirim data uji dari simulator:

```bash
python esp32_simulator.py --week 3 --group RL
```

Menjalankan pengujian:

```bash
python test_web_push.py
```

## Firmware ESP32

Sebelum mengunggah `firmware/esp32_qlearning.ino`, ganti `WIFI_SSID` dan `WIFI_PASS` dengan jaringan Wi-Fi 2,4 GHz yang dipakai, serta `SERVER_URL` dengan alamat IP komputer yang menjalankan `server.py`.
