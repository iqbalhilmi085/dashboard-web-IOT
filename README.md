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
| `test_kurva.py` | Validasi data kurva dasbor |
| `firmware/esp32_qlearning.ino` | Firmware ESP32 (sensor, *Q-Learning*, *safety interlock*, HTTP POST) |
| `firmware/q_table.h` | Tabel Q hasil pelatihan luring |

## Menjalankan

```bash
python server.py --host 127.0.0.1 --port 8000
```

Buka <http://127.0.0.1:8000/>. Basis data `iot.db` dibuat otomatis saat server pertama kali berjalan.

Mengirim data uji dari simulator:

```bash
python esp32_simulator.py                          # hari ini, kelompok RL dan KONV
python esp32_simulator.py --group RL --date 2026-10-02
```

Minggu tanam dihitung dari tanggal tanam di halaman Konfigurasi, dan kelembapan awal melanjutkan data terakhir kelompok itu, sehingga kurva di dasbor bersambung. `--week` dan `--theta0` tetap bisa diisi manual. Kiriman ulang untuk sesi yang sama (kelompok + waktu sama) menimpa baris lama, bukan menambah baris baru.

Menjalankan pengujian:

```bash
python test_web_push.py   # pengujian black-box web push (8 skenario)
python test_kurva.py      # validasi data kurva: tanpa duplikat, minggu & θ bersambung, bin θ
```

## Firmware ESP32

Sebelum mengunggah `firmware/esp32_qlearning.ino`, ganti `WIFI_SSID` dan `WIFI_PASS` dengan jaringan Wi-Fi 2,4 GHz yang dipakai, serta `SERVER_URL` dengan alamat IP komputer yang menjalankan `server.py`.
