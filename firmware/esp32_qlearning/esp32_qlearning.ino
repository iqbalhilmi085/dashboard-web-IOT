/*
 * esp32_qlearning.ino
 * Optimasi Jadwal Irigasi Smart Greenhouse (melon) - Q-Learning tabular pada ESP32.
 * Pustaka Arduino: WiFi, HTTPClient (bawaan core ESP32), RTClib, DHT sensor library.
 * Logika pengolahan data ada di irigasi_core.h dan diuji di komputer (firmware/test).
 *
 * Perangkat keras:
 *   Sensor kelembapan media kapasitif v1.2 -> GPIO34 (ADC1)
 *   DHT22                                  -> GPIO4
 *   RTC DS3231 (I2C)                       -> SDA GPIO21, SCL GPIO22
 *   Relai pompa 12V                        -> GPIO26 (aktif HIGH)
 *
 * Siklus tiap sesi evaluasi (jam diambil dari halaman Konfigurasi dasbor):
 *   15 sampel ADC -> validasi + median -> kalibrasi -> state -> interlock -> argmax Q
 *   -> relai A_t menit (pemutus darurat >= batas jenuh) -> tunggu 15 menit -> theta_next
 *   -> reward -> update Q -> antrean -> HTTP POST /api/telemetry
 */
#include <WiFi.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <RTClib.h>
#include <DHT.h>
#include "q_table.h"          // float Q[1200][4], diisi dari pre-training Python
#include "irigasi_core.h"

using namespace irigasi;

// ---------- Konfigurasi jaringan ----------
const char* WIFI_SSID = "GANTI_SSID";
const char* WIFI_PASS = "GANTI_PASSWORD";
const char* SERVER_BASE = "http://192.168.1.10:8000";   // IP komputer yang menjalankan server.py
const char* DEVICE_ID = "ESP32-RL-01";
const char* GROUP     = "RL";

// ---------- Pin ----------
const int PIN_SOIL  = 34;
const int PIN_DHT   = 4;
const int PIN_RELAY = 26;

// ---------- Kalibrasi dua titik (isi dari pengukuran media aktual) ----------
// Sensor kapasitif v1.2: ADC makin kecil = media makin basah.
const Kalibrasi KAL = {3200, 1400};   // {ADC kering (0%), ADC jenuh (100%)}

// ---------- Parameter RL ----------
const float ALPHA = 0.10f;
const float GAMMA = 0.90f;
const unsigned long WAIT_AFTER_MS = 15UL * 60UL * 1000UL;   // tunggu peresapan 15 menit
const int N_SAMPEL = 15;

// Nilai bawaan; ditimpa GET /api/config saat Wi-Fi tersedia
Konfigurasi cfg = {2026, 1, 5, {7 * 60, 12 * 60, 16 * 60 + 30}, {"07:00", "12:00", "16:30"}, 80.0f};

DHT dht(PIN_DHT, DHT22);
RTC_DS3231 rtc;
Antrean antrean;
long sudahHari[3] = {-1, -1, -1};     // hari terakhir tiap sesi dijalankan
long hariSinkron = -1;                // hari terakhir konfigurasi berhasil diambil
unsigned long terakhirKirimUlang = 0;
float suhuTerakhir = NAN, rhTerakhir = NAN;

// ======================= Perangkat keras =======================
unsigned long halMillis() { return millis(); }
void halTunda(unsigned long ms) { delay(ms); }
void halRelai(bool nyala) { digitalWrite(PIN_RELAY, nyala ? HIGH : LOW); }

BacaanTanah bacaTanahSekali() {
  int s[N_SAMPEL];
  for (int i = 0; i < N_SAMPEL; i++) { s[i] = analogRead(PIN_SOIL); delay(10); }
  return prosesTanah(s, N_SAMPEL, KAL);
}

// Ulangi hingga 3 kali bila tidak valid (derau sesaat); status terakhir dikembalikan
BacaanTanah bacaTanah() {
  BacaanTanah b = bacaTanahSekali();
  for (int i = 0; i < 2 && b.status != SENSOR_OK; i++) { delay(2000); b = bacaTanahSekali(); }
  if (b.status != SENSOR_OK)
    Serial.printf("Sensor tanah %s (ADC median %d, IQR %d)\n", namaStatus(b.status), b.adcMedian, b.sebaran);
  return b;
}

float halBacaTheta() {             // untuk pemutus darurat saat pompa menyala
  BacaanTanah b = bacaTanahSekali();
  return b.status == SENSOR_OK ? b.theta : -1.0f;
}

void bacaUdara(float& temp, float& rh);
const HALSiklus hal = {{halMillis, halTunda, halRelai, halBacaTheta}, bacaTanah, bacaUdara, WAIT_AFTER_MS};

// DHT22: minimal 2 detik antarbaca; gagal -> pakai nilai valid terakhir
void bacaUdara(float& temp, float& rh) {
  for (int i = 0; i < 3; i++) {
    temp = dht.readTemperature();
    rh = dht.readHumidity();
    if (suhuValid(temp) && rhValid(rh)) { suhuTerakhir = temp; rhTerakhir = rh; return; }
    delay(2100);
  }
  Serial.println("DHT22 gagal dibaca, memakai nilai terakhir");
  temp = suhuValid(suhuTerakhir) ? suhuTerakhir : 28.0f;
  rh = rhValid(rhTerakhir) ? rhTerakhir : 70.0f;
}

// ======================= Komunikasi =======================
bool connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) delay(500);
  return WiFi.status() == WL_CONNECTED;
}

int kirimPayload(const char* body) {
  if (!connectWifi()) return -1;
  HTTPClient http;
  http.begin(String(SERVER_BASE) + "/api/telemetry");
  http.addHeader("Content-Type", "application/json");
  int code = http.POST((uint8_t*)body, strlen(body));
  if (code == 400) Serial.printf("Ditolak server (400): %s\n", http.getString().c_str());
  http.end();
  Serial.printf("POST -> %d\n", code);
  return code;
}

void sinkronKonfigurasi(long hari) {
  if (!connectWifi()) return;
  HTTPClient http;
  http.begin(String(SERVER_BASE) + "/api/config");
  if (http.GET() == 200) {
    String body = http.getString();
    if (uraiKonfigurasi(body.c_str(), cfg)) {
      hariSinkron = hari;
      Serial.printf("Konfigurasi: tanam %04d-%02d-%02d, sesi %s %s %s, batas %.0f%%\n",
                    cfg.tahun, cfg.bulan, cfg.tanggal, cfg.namaSesi[0], cfg.namaSesi[1],
                    cfg.namaSesi[2], cfg.batasJenuh);
    }
  }
  http.end();
}

// ======================= Satu siklus keputusan =======================
void runCycle(int sesi, const DateTime& now) {
  DateTime tanam(cfg.tahun, cfg.bulan, cfg.tanggal, 0, 0, 0);
  long hariSejakTanam = ((long)now.unixtime() - (long)tanam.unixtime()) / 86400L;
  HasilSiklus h = jalankanSiklus(hal, Q, cfg, sesi, hariSejakTanam, now.year(), now.month(), now.day(),
                                 DEVICE_ID, GROUP, ALPHA, GAMMA);
  if (!h.kirim) {   // sensor tidak valid: pompa tidak dinyalakan, tidak ada data palsu ke dasbor
    Serial.printf("[%s] dilewati, sensor %s\n", cfg.namaSesi[sesi], namaStatus(h.statusSensor));
    return;
  }
  char body[PAYLOAD_MAKS];
  buatPayload(body, sizeof(body), h.t);
  antreanTambah(antrean, body);
  antreanKirim(antrean, kirimPayload);
  Serial.printf("[%s] M%d s=%d A=%d mnt theta=%.1f->%.1f R=%.2f antrean=%d\n", h.t.sesi, h.t.minggu,
                h.t.indeksState, h.t.aksiMenit, h.t.theta, h.t.thetaNext, h.t.reward, antrean.jumlah);
}

// ======================= Arduino =======================
void setup() {
  Serial.begin(115200);
  pinMode(PIN_RELAY, OUTPUT);
  halRelai(false);                       // pompa mati saat boot
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_SOIL, ADC_11db);
  dht.begin();
  Wire.begin(21, 22);
  if (!rtc.begin()) Serial.println("RTC DS3231 tidak ditemukan");
  antreanKosongkan(antrean);
  DateTime now = rtc.now();
  sinkronKonfigurasi((long)(now.unixtime() / 86400L));
}

void loop() {
  DateTime now = rtc.now();
  long hari = (long)(now.unixtime() / 86400L);
  // ambil ulang konfigurasi tiap hari; bila gagal, coba lagi paling cepat 10 menit kemudian
  static unsigned long terakhirCobaSinkron = 0;
  if (hariSinkron != hari && millis() - terakhirCobaSinkron > 600000UL) {
    terakhirCobaSinkron = millis();
    sinkronKonfigurasi(hari);
  }

  int sesi = sesiJatuhTempo(hari, now.hour() * 60 + now.minute(), cfg.jadwalMenit, sudahHari);
  if (sesi >= 0) {
    sudahHari[sesi] = hari;
    runCycle(sesi, now);
  }

  if (antrean.jumlah > 0 && millis() - terakhirKirimUlang > 60000UL) {   // kirim ulang tiap menit
    terakhirKirimUlang = millis();
    antreanKirim(antrean, kirimPayload);
  }
  delay(5000);
}
