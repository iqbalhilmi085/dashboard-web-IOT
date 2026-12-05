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
| `test_firmware.py` | Validasi alur sensor -> website memakai logika firmware (butuh `g++`) |
| `firmware/esp32_qlearning/esp32_qlearning.ino` | Sketsa ESP32: sensor, jadwal, Wi-Fi, HTTP |
| `firmware/esp32_qlearning/irigasi_core.h` | Logika inti: validasi ADC mentah, kalibrasi, state, interlock, Q-Learning, pompa, payload, antrean |
| `firmware/esp32_qlearning/q_table.h` | Tabel Q hasil pelatihan luring |
| `firmware/test/test_core.cpp` | Uji logika inti di komputer |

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
python test_firmware.py   # data mentah sensor -> firmware -> server -> kurva (butuh g++)
```

## Firmware ESP32

Buka `firmware/esp32_qlearning/esp32_qlearning.ino` di Arduino IDE (board **ESP32 Dev Module**). Pustaka yang dibutuhkan: **RTClib** (Adafruit) dan **DHT sensor library** (Adafruit); `WiFi` dan `HTTPClient` sudah termasuk core ESP32.

Sebelum mengunggah:

1. Ganti `WIFI_SSID` dan `WIFI_PASS` (Wi-Fi 2,4 GHz), serta `SERVER_BASE` dengan alamat IP komputer yang menjalankan `server.py`.
2. Isi `KAL` dengan hasil kalibrasi dua titik pada media aktual: ADC saat media kering dan saat jenuh.

Alur tiap sesi:

| Tahap | Proses | Validasi |
|---|---|---|
| Data mentah | 15 sampel ADC, diurutkan, diambil median | Ditolak bila kabel lepas (ADC ≥ 4000), hubung singkat (≤ 100), sebaran sampel terlalu lebar, atau jauh di luar rentang kalibrasi; dibaca ulang hingga 3 kali |
| Kalibrasi | θ = 100 × (ADC kering − ADC) / (ADC kering − ADC basah) | Dipotong ke 0–100% |
| Udara | DHT22 suhu & RH | NaN / di luar rentang fisik → dibaca ulang, lalu nilai valid terakhir |
| State | indeks 0–1199 dari θ, suhu, RH, minggu | Nilai dibulatkan ke resolusi kirim agar state cocok dengan data di dasbor |
| Keputusan | interlock (θ ≥ batas jenuh atau ≥ θ maks mingguan → 0 menit), selain itu argmax Q | Sensor tidak valid → pompa tidak dinyalakan, Q tidak diperbarui, tidak ada data yang dikirim |
| Eksekusi | relai GPIO26 selama A menit | Pemutus darurat bila θ ≥ batas jenuh atau sensor gagal saat pompa menyala; volume air dihitung dari durasi nyata |
| Umpan balik | tunggu 15 menit, baca θ(t+1), reward, pembaruan Bellman | — |
| Kirim | HTTP POST `/api/telemetry`, `ts` = jam jadwal sesi | Gagal kirim → antrean (12 sesi) dan kirim ulang tiap menit; server menimpa sesi yang sama |

Tanggal tanam, jam sesi, dan batas jenuh diambil dari `GET /api/config` saat menyala dan sekali sehari, sehingga mengikuti halaman Konfigurasi dasbor. Sesi tetap dijalankan bila ESP32 terlambat hingga 30 menit dari jadwal.

Nilai Q yang diperbarui di lapangan hanya ada di RAM dan kembali ke `q_table.h` bila ESP32 dinyalakan ulang.
