/*
 * irigasi_core.h
 * Logika inti irigasi Q-Learning tanpa ketergantungan Arduino, dipakai oleh
 * esp32_qlearning.ino dan diuji di komputer (firmware/test/test_core.cpp).
 *
 * Alur data mentah -> eksekusi:
 *   15 sampel ADC -> validasi + median -> kalibrasi dua titik (theta %)
 *   -> indeks state -> safety interlock -> argmax Q -> pompa (dengan pemutus darurat)
 *   -> theta_next -> reward -> pembaruan Bellman -> payload JSON /api/telemetry
 */
#pragma once
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace irigasi {

const int N_ACT = 4;
const int ACTIONS_MIN[N_ACT] = {0, 2, 5, 8};
const float FLOW_L_PER_MIN = 0.1667f;   // 5 dripper x 2,0 L/jam
const float COST_PER_MIN = 0.20f;

// Target mingguan {theta_min, theta_max, theta_opt}; indeks 0 = minggu 1 (Tabel 3.8)
const float TARGET[10][3] = {
  {60, 70, 65}, {60, 70, 65},
  {65, 75, 70}, {65, 75, 70},
  {60, 70, 65},
  {68, 78, 73}, {68, 78, 73}, {68, 78, 73},
  {52, 62, 57},
  {45, 55, 50}
};

// ======================= 1. Data mentah sensor =======================
enum StatusSensor {
  SENSOR_OK = 0,
  SENSOR_TERPUTUS,        // ADC menempel di batas atas: kabel/probe lepas
  SENSOR_HUBUNG_SINGKAT,  // ADC menempel di nol: sinyal terhubung ke GND
  SENSOR_TIDAK_STABIL,    // sebaran sampel terlalu lebar walau sudah dimedian
  SENSOR_DI_LUAR_KALIBRASI  // jauh di luar rentang kering-basah hasil kalibrasi
};

inline const char* namaStatus(int s) {
  switch (s) {
    case SENSOR_OK: return "OK";
    case SENSOR_TERPUTUS: return "TERPUTUS";
    case SENSOR_HUBUNG_SINGKAT: return "HUBUNG_SINGKAT";
    case SENSOR_TIDAK_STABIL: return "TIDAK_STABIL";
    default: return "DI_LUAR_KALIBRASI";
  }
}

struct Kalibrasi {
  int adcKering;   // ADC pada media kering udara (theta 0%)
  int adcBasah;    // ADC pada media jenuh air (theta 100%)
};

struct BacaanTanah {
  int adcMedian;
  int sebaran;     // selisih kuartil atas-bawah (IQR) sampel
  float theta;     // % (0-100), hanya bermakna bila status == SENSOR_OK
  int status;
};

const int ADC_MAKS = 4095;
const int BATAS_REL_ATAS = 4000;      // >= ini dianggap kabel terputus
const int BATAS_REL_BAWAH = 100;      // <= ini dianggap hubung singkat
const int SEBARAN_MAKS = 300;         // IQR maksimum yang masih wajar (ADC)
const float TOLERANSI_KALIBRASI = 15.0f;   // theta mentah boleh -15..115% sebelum dipotong

inline void urutkan(int* s, int n) {    // insertion sort, n kecil
  for (int i = 1; i < n; i++) {
    int v = s[i], j = i - 1;
    while (j >= 0 && s[j] > v) { s[j + 1] = s[j]; j--; }
    s[j + 1] = v;
  }
}

inline float adcKeTheta(int adc, const Kalibrasi& k) {
  return 100.0f * (float)(k.adcKering - adc) / (float)(k.adcKering - k.adcBasah);
}

inline float potong(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
inline float bulat(float v, float skala) { return roundf(v * skala) / skala; }

// n sampel mentah -> median + validasi -> theta terkalibrasi
inline BacaanTanah prosesTanah(const int* mentah, int n, const Kalibrasi& k) {
  int s[32];
  if (n > 32) n = 32;
  memcpy(s, mentah, sizeof(int) * n);
  urutkan(s, n);
  BacaanTanah b;
  b.adcMedian = s[n / 2];
  b.sebaran = s[(3 * n) / 4] - s[n / 4];
  b.theta = 0.0f;
  if (b.adcMedian >= BATAS_REL_ATAS) { b.status = SENSOR_TERPUTUS; return b; }
  if (b.adcMedian <= BATAS_REL_BAWAH) { b.status = SENSOR_HUBUNG_SINGKAT; return b; }
  if (b.sebaran > SEBARAN_MAKS) { b.status = SENSOR_TIDAK_STABIL; return b; }
  float mentahTheta = adcKeTheta(b.adcMedian, k);
  if (mentahTheta < -TOLERANSI_KALIBRASI || mentahTheta > 100.0f + TOLERANSI_KALIBRASI) {
    b.status = SENSOR_DI_LUAR_KALIBRASI;
    return b;
  }
  b.theta = potong(mentahTheta, 0.0f, 100.0f);
  b.status = SENSOR_OK;
  return b;
}

// DHT22: nilai NaN atau di luar rentang fisik greenhouse dianggap gagal baca
inline bool suhuValid(float t) { return !isnan(t) && t >= -10.0f && t <= 60.0f; }
inline bool rhValid(float rh) { return !isnan(rh) && rh >= 0.0f && rh <= 100.0f; }

// ======================= 2. State =======================
inline int mingguDariHari(long hariSejakTanam) {     // hariSejakTanam = HST - 1
  long w = hariSejakTanam / 7 + 1;
  return (int)(w < 1 ? 1 : (w > 10 ? 10 : w));
}

inline int binTheta(float theta) {
  if (theta < 40.0f) return 0;
  if (theta > 80.0f) return 9;
  if (theta == 80.0f) return 8;
  return (int)((theta - 40.0f) / 5.0f) + 1;
}

inline int indeksState(float theta, float temp, float rh, int week) {
  int t = binTheta(theta);
  int tb = (temp < 24.0f) ? 0 : (temp < 28.0f) ? 1 : (temp <= 31.0f) ? 2 : 3;
  int rb = (rh < 55.0f) ? 0 : (rh <= 75.0f) ? 1 : 2;
  return ((t * 4 + tb) * 3 + rb) * 10 + (week - 1);
}

// ======================= 3. Keputusan =======================
inline float hitungReward(float thNext, int week, int actionMin, float batasJenuh) {
  const float* tg = TARGET[week - 1];
  float rTarget = (thNext >= tg[0] && thNext <= tg[1]) ? 10.0f - fabsf(thNext - tg[2])
                                                       : -2.0f * fabsf(thNext - tg[2]);
  float pJenuh = (thNext <= batasJenuh) ? 0.0f : 100.0f + 5.0f * (thNext - batasJenuh);
  return rTarget - pJenuh - COST_PER_MIN * actionMin;
}

// Safety interlock lapis 1: media sudah jenuh atau di atas batas atas mingguan
inline bool interlock(float theta, int week, float batasJenuh) {
  return theta >= batasJenuh || theta >= TARGET[week - 1][1];
}

inline int argmaxQ(const float q[N_ACT]) {
  int best = 0;
  for (int a = 1; a < N_ACT; a++) if (q[a] > q[best]) best = a;
  return best;
}

// Sel bernilai 0 = belum pernah dipelajari; baris kosong -> aturan ambang batas
inline int pilihAksi(const float q[N_ACT], float theta, int week) {
  int best = -1;
  for (int a = 0; a < N_ACT; a++)
    if (q[a] != 0.0f && (best < 0 || q[a] > q[best])) best = a;
  if (best >= 0) return best;
  return (theta < TARGET[week - 1][0]) ? 2 : 0;   // indeks 2 = 5 menit
}

inline void perbaruiQ(float q[N_ACT], int a, float r, const float qNext[N_ACT], float alpha, float gamma) {
  q[a] += alpha * (r + gamma * qNext[argmaxQ(qNext)] - q[a]);
}

// ======================= 4. Eksekusi pompa =======================
// Antarmuka perangkat keras disuntikkan agar bisa diuji dengan jam virtual.
struct HAL {
  unsigned long (*millis)();
  void (*tunda)(unsigned long ms);
  void (*relai)(bool nyala);
  float (*bacaTheta)();      // theta terkalibrasi; < 0 jika sensor tidak valid
};

struct HasilPompa {
  bool selesai;              // false = diputus darurat (lapis 2) atau sensor gagal
  unsigned long durasiMs;    // lama relai benar-benar menyala
};

const unsigned long CEK_DARURAT_SETELAH_MS = 30000UL;

inline HasilPompa jalankanPompa(const HAL& h, int menit, float batasJenuh) {
  HasilPompa hasil = {true, 0};
  if (menit <= 0) return hasil;
  unsigned long durasi = (unsigned long)menit * 60000UL;
  unsigned long t0 = h.millis();
  h.relai(true);
  while (h.millis() - t0 < durasi) {
    h.tunda(1000);
    if (h.millis() - t0 > CEK_DARURAT_SETELAH_MS) {
      float th = h.bacaTheta();
      if (th < 0.0f || th >= batasJenuh) { hasil.selesai = false; break; }   // pemutus darurat
    }
  }
  h.relai(false);
  unsigned long jalan = h.millis() - t0;
  hasil.durasiMs = jalan < durasi ? jalan : durasi;
  return hasil;
}

inline float volumeAir(unsigned long durasiMs) {
  return (float)durasiMs / 60000.0f * FLOW_L_PER_MIN;
}

// ======================= 5. Jadwal sesi =======================
// Sesi dijalankan bila jam sekarang sudah lewat jadwal tetapi masih dalam jendela,
// sehingga sesi tidak terlewat hanya karena ESP32 sibuk tepat di menit jadwal.
const int JENDELA_SESI_MENIT = 30;

inline int sesiJatuhTempo(long hari, int menitSekarang, const int jadwalMenit[3], const long sudahHari[3]) {
  for (int i = 0; i < 3; i++) {
    int d = menitSekarang - jadwalMenit[i];
    if (d >= 0 && d < JENDELA_SESI_MENIT && sudahHari[i] != hari) return i;
  }
  return -1;
}

// ======================= 6. Konfigurasi dari server =======================
struct Konfigurasi {
  int tahun, bulan, tanggal;   // tanggal tanam (HST 1)
  int jadwalMenit[3];          // jam evaluasi, menit sejak 00:00
  char namaSesi[3][6];         // "HH:MM" persis seperti di server
  float batasJenuh;
};

inline bool ambilString(const char* json, const char* kunci, char* keluar, int n) {
  const char* p = strstr(json, kunci);
  if (!p) return false;
  p = strchr(p + strlen(kunci), ':');
  if (!p) return false;
  p = strchr(p, '"');
  if (!p) return false;
  const char* e = strchr(p + 1, '"');
  if (!e || e - p - 1 >= n) return false;
  memcpy(keluar, p + 1, e - p - 1);
  keluar[e - p - 1] = 0;
  return true;
}

// Mengurai GET /api/config: {"start_date":"2026-09-24","eval_times":["07:00",...],"theta_max_jenuh":80,...}
inline bool uraiKonfigurasi(const char* json, Konfigurasi& k) {
  Konfigurasi baru = k;
  char tgl[16];
  if (!ambilString(json, "\"start_date\"", tgl, sizeof(tgl))) return false;
  if (sscanf(tgl, "%d-%d-%d", &baru.tahun, &baru.bulan, &baru.tanggal) != 3) return false;
  const char* p = strstr(json, "\"eval_times\"");
  if (!p || !(p = strchr(p, '['))) return false;
  for (int i = 0; i < 3; i++) {
    p = strchr(p, '"');
    if (!p) return false;
    int hh, mm;
    if (sscanf(p + 1, "%d:%d", &hh, &mm) != 2 || hh < 0 || hh > 23 || mm < 0 || mm > 59) return false;
    baru.jadwalMenit[i] = hh * 60 + mm;
    snprintf(baru.namaSesi[i], sizeof(baru.namaSesi[i]), "%02d:%02d", hh, mm);
    p = strchr(p + 1, '"');
    if (!p) return false;
    p++;
  }
  const char* b = strstr(json, "\"theta_max_jenuh\"");
  if (b && (b = strchr(b, ':'))) {
    float v = (float)atof(b + 1);
    if (v >= 50.0f && v <= 100.0f) baru.batasJenuh = v;
  }
  k = baru;
  return true;
}

// ======================= 7. Payload telemetri =======================
struct Telemetri {
  const char* deviceId;
  const char* grup;
  int tahun, bulan, tanggal, jam, menit;   // jadwal sesi (bukan detik aktual), agar 1 sesi = 1 baris
  int minggu;
  const char* sesi;
  float theta, temp, rh, thetaNext;
  int aksiMenit;
  float reward;
  bool safety;
  int indeksState;
  float airL;
};

inline int buatPayload(char* buf, size_t n, const Telemetri& t) {
  return snprintf(buf, n,
    "{\"device_id\":\"%s\",\"group\":\"%s\",\"ts\":\"%04d-%02d-%02dT%02d:%02d:00\","
    "\"week\":%d,\"session\":\"%s\",\"theta\":%.2f,\"temp\":%.1f,\"rh\":%.1f,"
    "\"theta_next\":%.2f,\"action_min\":%d,\"reward\":%.2f,\"safety\":%s,"
    "\"q_state_index\":%d,\"water_l\":%.4f}",
    t.deviceId, t.grup, t.tahun, t.bulan, t.tanggal, t.jam, t.menit,
    t.minggu, t.sesi, t.theta, t.temp, t.rh, t.thetaNext, t.aksiMenit, t.reward,
    t.safety ? "true" : "false", t.indeksState, t.airL);
}

// ======================= 8. Satu siklus keputusan =======================
struct HALSiklus {
  HAL pompa;
  BacaanTanah (*bacaTanah)();                 // sudah termasuk ulang-baca bila tidak valid
  void (*bacaUdara)(float& temp, float& rh);  // sudah tervalidasi / memakai nilai terakhir
  unsigned long tungguPeresapanMs;
};

struct HasilSiklus {
  bool kirim;            // false = sensor tidak valid: pompa tidak jalan / Q tidak diperbarui
  int statusSensor;
  Telemetri t;
};

inline HasilSiklus jalankanSiklus(const HALSiklus& h, float (*Q)[N_ACT], const Konfigurasi& cfg,
                                  int sesi, long hariSejakTanam, int tahun, int bulan, int tanggal,
                                  const char* deviceId, const char* grup, float alpha, float gamma) {
  HasilSiklus hasil;
  memset(&hasil, 0, sizeof(hasil));
  int week = mingguDariHari(hariSejakTanam);

  // 1) Observasi + validasi data mentah
  BacaanTanah tanah = h.bacaTanah();
  hasil.statusSensor = tanah.status;
  if (tanah.status != SENSOR_OK) {
    h.pompa.relai(false);
    return hasil;
  }
  float temp, rh;
  h.bacaUdara(temp, rh);
  // Bulatkan ke resolusi yang dikirim (theta 0,01; DHT22 0,1) sebelum menghitung state,
  // agar indeks state di dasbor selalu cocok dengan nilai yang ditampilkan.
  float theta = bulat(tanah.theta, 100.0f);
  temp = bulat(temp, 10.0f);
  rh = bulat(rh, 10.0f);
  int s = indeksState(theta, temp, rh, week);

  // 2) Safety interlock lapis 1, selain itu kebijakan Q
  bool safety = interlock(theta, week, cfg.batasJenuh);
  int aIdx = safety ? 0 : pilihAksi(Q[s], theta, week);
  int actionMin = ACTIONS_MIN[aIdx];

  // 3) Eksekusi relai (lapis 2: pemutus darurat) lalu tunggu peresapan
  float thNext = theta;
  HasilPompa pompa = jalankanPompa(h.pompa, actionMin, cfg.batasJenuh);
  if (actionMin > 0) {
    if (!pompa.selesai) safety = true;
    h.pompa.tunda(h.tungguPeresapanMs);
    BacaanTanah sesudah = h.bacaTanah();
    hasil.statusSensor = sesudah.status;
    if (sesudah.status != SENSOR_OK) return hasil;
    thNext = bulat(sesudah.theta, 100.0f);
  }

  // 4) Reward dan pembaruan Bellman
  float r = hitungReward(thNext, week, actionMin, cfg.batasJenuh);
  int sNext = indeksState(thNext, temp, rh, week);
  perbaruiQ(Q[s], aIdx, r, Q[sNext], alpha, gamma);

  // 5) Telemetri; ts = jadwal sesi agar kirim ulang menimpa baris yang sama di server
  int jadwal = cfg.jadwalMenit[sesi];
  Telemetri t = {deviceId, grup, tahun, bulan, tanggal, jadwal / 60, jadwal % 60, week,
                 cfg.namaSesi[sesi], theta, temp, rh, thNext, actionMin, r, safety, s,
                 volumeAir(pompa.durasiMs)};
  hasil.t = t;
  hasil.kirim = true;
  return hasil;
}

// ======================= 9. Antrean kirim ulang =======================
// Payload yang gagal terkirim (Wi-Fi putus / server mati) disimpan dan dikirim ulang.
// Server menimpa baris dengan kelompok+waktu sama, jadi kirim ulang tidak menggandakan data.
const int ANTREAN_KAPASITAS = 12;      // 4 hari x 3 sesi
const int PAYLOAD_MAKS = 400;

struct Antrean {
  char isi[ANTREAN_KAPASITAS][PAYLOAD_MAKS];
  int kepala, jumlah;
};

inline void antreanKosongkan(Antrean& q) { q.kepala = 0; q.jumlah = 0; }

inline void antreanTambah(Antrean& q, const char* payload) {
  if (q.jumlah == ANTREAN_KAPASITAS) {        // penuh: buang yang paling lama
    q.kepala = (q.kepala + 1) % ANTREAN_KAPASITAS;
    q.jumlah--;
  }
  int ekor = (q.kepala + q.jumlah) % ANTREAN_KAPASITAS;
  strncpy(q.isi[ekor], payload, PAYLOAD_MAKS - 1);
  q.isi[ekor][PAYLOAD_MAKS - 1] = 0;
  q.jumlah++;
}

// kirim(payload) mengembalikan kode HTTP; berhenti pada kegagalan pertama agar urutan terjaga
inline int antreanKirim(Antrean& q, int (*kirim)(const char*)) {
  int terkirim = 0;
  while (q.jumlah > 0) {
    int kode = kirim(q.isi[q.kepala]);
    if (kode == 400) {
      // ditolak validasi server: kirim ulang tidak akan berhasil, buang
    } else if (kode < 200 || kode >= 300) {
      break;
    } else {
      terkirim++;
    }
    q.kepala = (q.kepala + 1) % ANTREAN_KAPASITAS;
    q.jumlah--;
  }
  return terkirim;
}

}  // namespace irigasi
