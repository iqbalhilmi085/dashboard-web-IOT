// Uji logika firmware di komputer: g++ -std=c++11 -O2 -o test_core test_core.cpp
//   test_core unit                 -> uji unit (median, validasi sensor, pompa, jadwal, konfigurasi, antrean)
//   test_core vektor               -> vektor state & reward untuk dibandingkan dengan server.py
//   test_core pipeline <cfg.json>  -> 70 HST data mentah -> payload JSON (satu per baris)
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <string>
#include "../esp32_qlearning/q_table.h"
#include "../esp32_qlearning/irigasi_core.h"

using namespace irigasi;

static int gagal = 0, lulus = 0;
#define CEK(kond) do { if (kond) lulus++; else { gagal++; fprintf(stderr, "GAGAL %s:%d  %s\n", __FILE__, __LINE__, #kond); } } while (0)

static const Kalibrasi KAL = {3200, 1400};

// ---------------- jam & tanaman virtual ----------------
static unsigned long jamMs = 0;
static bool relaiNyala = false;
static unsigned long relaiNyalaMs = 0;
static float thetaAsli = 62.0f;       // kelembapan media sebenarnya
static float laju = 0.0f;             // kenaikan theta per menit saat pompa menyala
static unsigned int acak = 12345;

static float rnd() { acak = acak * 1103515245u + 12345u; return (float)((acak >> 8) & 0xFFFF) / 65535.0f; }
static float gauss() { float s = 0; for (int i = 0; i < 6; i++) s += rnd(); return (s - 3.0f) * 1.41f; }

static float gainIrigasi(float th) { float g = (95.0f - th) / 35.0f; return 1.6f * (g < 0.25f ? 0.25f : g); }

static unsigned long vMillis() { return jamMs; }
static void vTunda(unsigned long ms) {
  if (relaiNyala) { thetaAsli += laju * (float)ms / 60000.0f; if (thetaAsli > 95) thetaAsli = 95; }
  jamMs += ms;
}
static void vRelai(bool n) {
  if (n && !relaiNyala) { laju = gainIrigasi(thetaAsli); relaiNyalaMs = jamMs; }
  relaiNyala = n;
}

// ADC dari theta sebenarnya + derau + lonjakan sesaat; mode gangguan untuk uji validasi
static int gangguan = 0;   // 0 normal, 1 kabel lepas, 2 hubung singkat
static void sampelAdc(int* s, int n) {
  for (int i = 0; i < n; i++) {
    float adc = KAL.adcKering - thetaAsli / 100.0f * (KAL.adcKering - KAL.adcBasah) + gauss() * 12.0f;
    if (rnd() < 0.08f) adc += (rnd() < 0.5f ? -1 : 1) * 900.0f;    // lonjakan derau (impulse spike)
    if (gangguan == 1) adc = 4095;
    if (gangguan == 2) adc = 0;
    s[i] = (int)(adc < 0 ? 0 : (adc > 4095 ? 4095 : adc));
  }
}
static BacaanTanah vBacaTanah() {
  int s[15];
  BacaanTanah b;
  for (int k = 0; k < 3; k++) { sampelAdc(s, 15); b = prosesTanah(s, 15, KAL); if (b.status == SENSOR_OK) break; vTunda(2000); }
  return b;
}
static float vBacaTheta() { BacaanTanah b = vBacaTanah(); return b.status == SENSOR_OK ? b.theta : -1.0f; }

static float suhuSesi = 28, rhSesi = 65, suhuTerakhir = NAN, rhTerakhir = NAN;
static bool dhtGagal = false;
static void vBacaUdara(float& t, float& rh) {   // sama dengan bacaUdara() di .ino
  t = dhtGagal ? NAN : suhuSesi;
  rh = dhtGagal ? NAN : rhSesi;
  if (suhuValid(t) && rhValid(rh)) { suhuTerakhir = t; rhTerakhir = rh; return; }
  t = suhuValid(suhuTerakhir) ? suhuTerakhir : 28.0f;
  rh = rhValid(rhTerakhir) ? rhTerakhir : 70.0f;
}

// ---------------- uji unit ----------------
static float thetaPompaUji = 70.0f;
static float bacaUjiNaik() { thetaPompaUji += 1.0f; return thetaPompaUji; }   // naik 1%/detik
static float bacaUjiRusak() { return -1.0f; }
static int kodeKirim[16], iKirim = 0;
static std::string terkirim[16];
static int kirimPalsu(const char* p) { terkirim[iKirim] = p; return kodeKirim[iKirim++]; }

static int ujiUnit() {
  // median meredam lonjakan; validasi status
  int s1[15] = {2300, 2310, 2305, 4095, 2298, 2302, 0, 2301, 2299, 2304, 2303, 2297, 2306, 2300, 2302};
  BacaanTanah b = prosesTanah(s1, 15, KAL);
  CEK(b.status == SENSOR_OK);
  CEK(b.adcMedian >= 2299 && b.adcMedian <= 2303);
  CEK(fabsf(b.theta - 50.0f) < 0.2f);                      // (3200-2301)/1800 = 49,94%
  int s2[15]; for (int i = 0; i < 15; i++) s2[i] = 4095;
  CEK(prosesTanah(s2, 15, KAL).status == SENSOR_TERPUTUS);
  for (int i = 0; i < 15; i++) s2[i] = 3;
  CEK(prosesTanah(s2, 15, KAL).status == SENSOR_HUBUNG_SINGKAT);
  for (int i = 0; i < 15; i++) s2[i] = (i % 2) ? 1500 : 3000;
  CEK(prosesTanah(s2, 15, KAL).status == SENSOR_TIDAK_STABIL);
  for (int i = 0; i < 15; i++) s2[i] = 3700;               // jauh lebih kering dari titik kalibrasi
  CEK(prosesTanah(s2, 15, KAL).status == SENSOR_DI_LUAR_KALIBRASI);
  for (int i = 0; i < 15; i++) s2[i] = 3300;               // sedikit di luar: dipotong ke 0%
  b = prosesTanah(s2, 15, KAL);
  CEK(b.status == SENSOR_OK && b.theta == 0.0f);
  for (int i = 0; i < 15; i++) s2[i] = 1300;
  b = prosesTanah(s2, 15, KAL);
  CEK(b.status == SENSOR_OK && b.theta == 100.0f);

  // DHT22
  CEK(!suhuValid(NAN) && !suhuValid(85.0f) && suhuValid(28.5f));
  CEK(!rhValid(NAN) && !rhValid(-1.0f) && rhValid(64.0f));

  // contoh numerik Bab III: theta 54,8; T 28,5; RH 64; minggu 9 -> state 438
  CEK(indeksState(54.8f, 28.5f, 64.0f, 9) == 438);
  CEK(mingguDariHari(0) == 1 && mingguDariHari(6) == 1 && mingguDariHari(7) == 2);
  CEK(mingguDariHari(69) == 10 && mingguDariHari(200) == 10 && mingguDariHari(-3) == 1);
  CEK(interlock(80.0f, 3, 80.0f) && interlock(75.0f, 3, 80.0f) && !interlock(74.9f, 3, 80.0f));

  // pompa: durasi penuh, pemutus darurat, sensor rusak saat pompa menyala
  jamMs = 0;
  HAL h = {vMillis, vTunda, vRelai, bacaUjiNaik};
  thetaPompaUji = 0.0f;
  HAL hPenuh = {vMillis, vTunda, vRelai, [](){ return 60.0f; }};
  HasilPompa p = jalankanPompa(hPenuh, 2, 80.0f);
  CEK(p.selesai && p.durasiMs == 120000UL && !relaiNyala);
  CEK(fabsf(volumeAir(p.durasiMs) - 2 * FLOW_L_PER_MIN) < 1e-4f);
  thetaPompaUji = 70.0f;
  p = jalankanPompa(h, 8, 80.0f);                          // theta menyentuh 80 sebelum 8 menit
  CEK(!p.selesai && p.durasiMs < 8 * 60000UL && p.durasiMs > 30000UL && !relaiNyala);
  CEK(volumeAir(p.durasiMs) < 8 * FLOW_L_PER_MIN);
  HAL hRusak = {vMillis, vTunda, vRelai, bacaUjiRusak};
  p = jalankanPompa(hRusak, 5, 80.0f);
  CEK(!p.selesai && p.durasiMs <= 32000UL && !relaiNyala);
  p = jalankanPompa(h, 0, 80.0f);
  CEK(p.selesai && p.durasiMs == 0);

  // jadwal: jalan sekali per sesi per hari, dengan jendela 30 menit
  int jadwal[3] = {420, 720, 990};
  long sudah[3] = {-1, -1, -1};
  CEK(sesiJatuhTempo(100, 419, jadwal, sudah) == -1);
  CEK(sesiJatuhTempo(100, 420, jadwal, sudah) == 0);
  CEK(sesiJatuhTempo(100, 449, jadwal, sudah) == 0);       // terlambat 29 menit masih dijalankan
  CEK(sesiJatuhTempo(100, 450, jadwal, sudah) == -1);
  sudah[0] = 100;
  CEK(sesiJatuhTempo(100, 425, jadwal, sudah) == -1);      // tidak dijalankan dua kali
  CEK(sesiJatuhTempo(101, 425, jadwal, sudah) == 0);
  CEK(sesiJatuhTempo(100, 995, jadwal, sudah) == 2);

  // konfigurasi dari GET /api/config
  Konfigurasi k = {2026, 1, 5, {420, 720, 990}, {"07:00", "12:00", "16:30"}, 80.0f};
  const char* js = "{\"start_date\": \"2026-09-24\", \"eval_times\": [\"06:30\", \"11:45\", \"17:00\"], "
                   "\"theta_max_jenuh\": 78, \"deadband\": 2, \"hst\": 73, \"current_week\": 10}";
  CEK(uraiKonfigurasi(js, k));
  CEK(k.tahun == 2026 && k.bulan == 9 && k.tanggal == 24);
  CEK(k.jadwalMenit[0] == 390 && k.jadwalMenit[1] == 705 && k.jadwalMenit[2] == 1020);
  CEK(strcmp(k.namaSesi[0], "06:30") == 0 && strcmp(k.namaSesi[2], "17:00") == 0);
  CEK(k.batasJenuh == 78.0f);
  Konfigurasi k2 = k;
  CEK(!uraiKonfigurasi("{\"error\": \"x\"}", k2));
  CEK(!uraiKonfigurasi("{\"start_date\": \"2026-09-24\", \"eval_times\": [\"25:00\", \"11:45\", \"17:00\"]}", k2));
  CEK(k2.jadwalMenit[0] == 390);                            // gagal urai -> konfigurasi lama dipertahankan

  // payload
  Telemetri t = {"ESP32-RL-01", "RL", 2026, 3, 4, 7, 0, 9, "07:00", 54.8f, 28.5f, 64.0f, 57.3f, 2, 9.24f,
                 false, 438, 0.3334f};
  char buf[PAYLOAD_MAKS];
  int n = buatPayload(buf, sizeof(buf), t);
  CEK(n > 0 && n < PAYLOAD_MAKS);
  CEK(strstr(buf, "\"ts\":\"2026-03-04T07:00:00\"") != NULL);
  CEK(strstr(buf, "\"safety\":false") != NULL && strstr(buf, "\"q_state_index\":438") != NULL);

  // antrean kirim ulang
  Antrean *q = new Antrean;
  antreanKosongkan(*q);
  for (int i = 0; i < ANTREAN_KAPASITAS + 3; i++) { char x[8]; snprintf(x, 8, "p%d", i); antreanTambah(*q, x); }
  CEK(q->jumlah == ANTREAN_KAPASITAS);
  CEK(strcmp(q->isi[q->kepala], "p3") == 0);               // tiga paling lama terbuang
  int kode1[] = {201, 201, -1};
  memcpy(kodeKirim, kode1, sizeof(kode1)); iKirim = 0;
  CEK(antreanKirim(*q, kirimPalsu) == 2);                  // berhenti saat Wi-Fi putus
  CEK(q->jumlah == ANTREAN_KAPASITAS - 2 && strcmp(q->isi[q->kepala], "p5") == 0);
  int kode2[16]; for (int i = 0; i < 16; i++) kode2[i] = 201; kode2[0] = 400;
  memcpy(kodeKirim, kode2, sizeof(kode2)); iKirim = 0;
  CEK(antreanKirim(*q, kirimPalsu) == ANTREAN_KAPASITAS - 3);   // 400 dibuang, sisanya terkirim
  CEK(q->jumlah == 0);
  delete q;

  // siklus lengkap: sensor terputus -> tidak ada pompa, tidak ada data
  jamMs = 0; relaiNyala = false; thetaAsli = 50; gangguan = 1;
  HALSiklus hs = {{vMillis, vTunda, vRelai, vBacaTheta}, vBacaTanah, vBacaUdara, 15UL * 60000UL};
  Konfigurasi kc = {2026, 9, 24, {420, 720, 990}, {"07:00", "12:00", "16:30"}, 80.0f};
  HasilSiklus hsil = jalankanSiklus(hs, Q, kc, 0, 3, 2026, 9, 27, "T", "RL", 0.1f, 0.9f);
  CEK(!hsil.kirim && hsil.statusSensor == SENSOR_TERPUTUS && !relaiNyala && thetaAsli == 50);
  gangguan = 0;

  printf("unit: %d lulus, %d gagal\n", lulus, gagal);
  return gagal ? 1 : 0;
}

// ---------------- vektor perbandingan dengan server.py ----------------
static int vektor() {
  float thetas[] = {0, 35, 39.99f, 40, 44.9f, 45, 52.5f, 54.8f, 60, 64.99f, 65, 72.3f, 79.9f, 80, 80.1f, 95, 100};
  float temps[] = {20, 23.9f, 24, 27.9f, 28, 31, 31.1f, 36};
  float rhs[] = {40, 54.9f, 55, 75, 75.1f, 90};
  for (float th : thetas) for (float t : temps) for (float rh : rhs) for (int w = 1; w <= 10; w++)
    printf("S %.2f %.1f %.1f %d %d\n", th, t, rh, w, indeksState(th, t, rh, w));
  for (float th : thetas) for (int w = 1; w <= 10; w++) for (int a : ACTIONS_MIN)
    printf("R %.2f %d %d %.4f\n", th, w, a, hitungReward(th, w, a, 80.0f));
  return 0;
}

// ---------------- pipeline 70 HST ----------------
static int pipeline(const char* fileCfg) {
  FILE* f = fopen(fileCfg, "rb");
  if (!f) { fprintf(stderr, "tidak bisa membuka %s\n", fileCfg); return 2; }
  char js[2048]; size_t n = fread(js, 1, sizeof(js) - 1, f); js[n] = 0; fclose(f);
  Konfigurasi cfg = {2026, 1, 5, {420, 720, 990}, {"07:00", "12:00", "16:30"}, 80.0f};
  if (!uraiKonfigurasi(js, cfg)) { fprintf(stderr, "konfigurasi tidak valid\n"); return 2; }

  HALSiklus hs = {{vMillis, vTunda, vRelai, vBacaTheta}, vBacaTanah, vBacaUdara, 15UL * 60000UL};
  const float ET[10] = {0.6f, 0.6f, 0.8f, 0.8f, 0.9f, 1.0f, 1.0f, 1.0f, 0.7f, 0.5f};
  const float PORSI[3] = {0.35f, 0.35f, 0.30f};
  const float SUHU[3] = {26.0f, 33.0f, 30.0f};
  int dilewati = 0;
  thetaAsli = 62.0f;
  // tanggal kalender sederhana mulai dari tanggal tanam
  int y = cfg.tahun, m = cfg.bulan, d = cfg.tanggal;
  const int hariBulan[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  for (int hari = 0; hari < 70; hari++) {
    for (int sesi = 0; sesi < 3; sesi++) {
      suhuSesi = SUHU[sesi] + (rnd() - 0.5f) * 3.0f;
      rhSesi = 85.0f - (suhuSesi - 24.0f) * 2.2f + (rnd() - 0.5f) * 8.0f;
      dhtGagal = (hari == 30 && sesi == 1);                 // DHT22 gagal baca sekali
      gangguan = (hari == 20 && sesi == 1) ? 1 : 0;         // probe tercabut satu sesi
      HasilSiklus h = jalankanSiklus(hs, Q, cfg, sesi, hari, y, m, d, "ESP32-RL-HOST", "RL", 0.10f, 0.90f);
      if (h.kirim) {
        char buf[PAYLOAD_MAKS];
        buatPayload(buf, sizeof(buf), h.t);
        printf("%s\n", buf);
      } else {
        dilewati++;
        fprintf(stderr, "hari %d sesi %d dilewati: %s\n", hari, sesi, namaStatus(h.statusSensor));
      }
      int w = mingguDariHari(hari);
      thetaAsli -= PORSI[sesi] * 9.0f * ET[w - 1] * (1.0f + (suhuSesi - 28.0f) / 40.0f);
      if (thetaAsli < 20) thetaAsli = 20;
    }
    int hb = hariBulan[m - 1] + ((m == 2 && y % 4 == 0) ? 1 : 0);
    if (++d > hb) { d = 1; if (++m > 12) { m = 1; y++; } }
  }
  fprintf(stderr, "pipeline: %d sesi dilewati\n", dilewati);
  return 0;
}

int main(int argc, char** argv) {
  if (argc >= 2 && strcmp(argv[1], "unit") == 0) return ujiUnit();
  if (argc >= 2 && strcmp(argv[1], "vektor") == 0) return vektor();
  if (argc >= 3 && strcmp(argv[1], "pipeline") == 0) return pipeline(argv[2]);
  fprintf(stderr, "pakai: test_core unit | vektor | pipeline <config.json>\n");
  return 2;
}
