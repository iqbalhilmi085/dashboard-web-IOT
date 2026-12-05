/*
 * esp32_qlearning.ino
 * Optimasi Jadwal Irigasi Smart Greenhouse (melon) - Q-Learning tabular pada ESP32.
 * Sketsa firmware (belum dikompilasi). Pustaka: WiFi, HTTPClient, DHT sensor library, RTClib, ArduinoJson.
 *
 * Perangkat keras:
 *   Sensor kelembapan media kapasitif v1.2 -> GPIO34 (ADC1)
 *   DHT22                                  -> GPIO4
 *   RTC DS3231 (I2C)                       -> SDA GPIO21, SCL GPIO22
 *   Relai pompa 12V                        -> GPIO26 (aktif HIGH)
 *
 * Siklus tiap sesi evaluasi (07.00, 12.00, 16.30 WIB):
 *   baca theta -> state -> interlock -> argmax Q -> relai A_t menit -> tunggu 15 menit
 *   -> baca theta_next -> reward -> update Q -> kirim ke server.
 */
#include <WiFi.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <RTClib.h>
#include <DHT.h>
#include <ArduinoJson.h>
#include "q_table.h"          // float Q[1200][4], diisi dari pre-training Python

// ---------- Konfigurasi jaringan ----------
const char* WIFI_SSID = "GANTI_SSID";
const char* WIFI_PASS = "GANTI_PASSWORD";
const char* SERVER_URL = "http://192.168.1.10:8000/api/telemetry";  // IP komputer server
const char* DEVICE_ID = "ESP32-RL-01";
const char* GROUP     = "RL";

// ---------- Pin ----------
const int PIN_SOIL  = 34;
const int PIN_DHT   = 4;
const int PIN_RELAY = 26;

// ---------- Kalibrasi dua titik (isi dari pengukuran) ----------
// Sensor kapasitif v1.2: ADC makin kecil = media makin basah.
const int ADC_KERING = 3200;   // ADC saat media kering (theta = 0%)
const int ADC_BASAH  = 1400;   // ADC saat media jenuh air (theta = 100%)

// ---------- Parameter RL ----------
const float ALPHA = 0.10f;
const float GAMMA = 0.90f;
const int   ACTIONS_MIN[N_ACTIONS] = {0, 2, 5, 8};
const float COST_PER_MIN = 0.20f;
const float THETA_JENUH  = 80.0f;          // batas jenuh media (%)
const float FLOW_L_PER_MIN = 0.1667f;      // 5 dripper x 2.0 L/jam = 0.1667 L/menit
const unsigned long WAIT_AFTER_MS = 15UL * 60UL * 1000UL;   // tunggu 15 menit

// Jam evaluasi (WIB) dan tanggal tanam
const char* SESSION_NAMES[3] = {"07:00", "12:00", "16:30"};
const int SESSION_H[3] = {7, 12, 16};
const int SESSION_M[3] = {0, 0, 30};
DateTime PLANT_DATE(2026, 1, 5, 0, 0, 0);  // HST 1 (samakan dengan konfigurasi dashboard)

// Target mingguan: {theta_min, theta_max, theta_opt}; indeks 0 = minggu 1
const float TARGET[10][3] = {
  {60, 70, 65}, {60, 70, 65},            // M1-2
  {65, 75, 70}, {65, 75, 70},            // M3-4
  {60, 70, 65},                          // M5
  {68, 78, 73}, {68, 78, 73}, {68, 78, 73},  // M6-8
  {52, 62, 57},                          // M9
  {45, 55, 50}                           // M10
};

DHT dht(PIN_DHT, DHT22);
RTC_DS3231 rtc;
int lastDoneKey = -1;   // hari*10+sesi agar satu sesi hanya dijalankan sekali

// ======================= Sensor =======================
// Median 15 sampel ADC untuk meredam derau
int readAdcMedian() {
  int s[15];
  for (int i = 0; i < 15; i++) { s[i] = analogRead(PIN_SOIL); delay(10); }
  for (int i = 1; i < 15; i++) {            // insertion sort
    int v = s[i], j = i - 1;
    while (j >= 0 && s[j] > v) { s[j + 1] = s[j]; j--; }
    s[j + 1] = v;
  }
  return s[7];
}

float readTheta() {
  int adc = readAdcMedian();
  float th = 100.0f * (float)(ADC_KERING - adc) / (float)(ADC_KERING - ADC_BASAH);
  return constrain(th, 0.0f, 100.0f);
}

// ======================= State & Reward =======================
int currentWeek(const DateTime& now) {
  long days = (now.unixtime() - PLANT_DATE.unixtime()) / 86400L;   // HST-1
  return constrain((int)(days / 7) + 1, 1, 10);
}

// State 10 (theta) x 4 (suhu) x 3 (RH) x 10 (minggu) = 1200 (sesuai Tabel Bab III)
int stateIndex(float theta, float temp, float rh, int week) {
  int t;
  if (theta < 40.0f) t = 0;
  else if (theta > 80.0f) t = 9;
  else if (theta == 80.0f) t = 8;
  else t = (int)((theta - 40.0f) / 5.0f) + 1;
  int tb = (temp < 24.0f) ? 0 : (temp < 28.0f) ? 1 : (temp <= 31.0f) ? 2 : 3;
  int rb = (rh < 55.0f) ? 0 : (rh <= 75.0f) ? 1 : 2;
  return ((t * 4 + tb) * 3 + rb) * 10 + (week - 1);
}

float thetaMaxWeek(int week) { return TARGET[week - 1][1]; }

// R = R_target - P_jenuh - 0.20*A
float computeReward(float thNext, int week, int actionMin) {
  float tmin = TARGET[week - 1][0], tmax = TARGET[week - 1][1], opt = TARGET[week - 1][2];
  float rTarget = (thNext >= tmin && thNext <= tmax) ? 10.0f - fabsf(thNext - opt)
                                                     : -2.0f * fabsf(thNext - opt);
  float pJenuh = (thNext <= THETA_JENUH) ? 0.0f : 100.0f + 5.0f * (thNext - THETA_JENUH);
  return rTarget - pJenuh - COST_PER_MIN * actionMin;
}

int argmaxQ(int s) {
  int best = 0;
  for (int a = 1; a < N_ACTIONS; a++) if (Q[s][a] > Q[s][best]) best = a;
  return best;
}

// Inferensi: sel bernilai 0 = belum pernah dipelajari; baris kosong -> aturan ambang batas
int pilihAksi(int s, float theta, int week) {
  int best = -1;
  for (int a = 0; a < N_ACTIONS; a++)
    if (Q[s][a] != 0.0f && (best < 0 || Q[s][a] > Q[s][best])) best = a;
  if (best >= 0) return best;
  return (theta < TARGET[week - 1][0]) ? 2 : 0;   // indeks 2 = 5 menit
}

// ======================= Aktuator =======================
// Nyalakan relai selama durasi; pemutus darurat bila theta >= 80 (cek tiap detik)
bool runPump(int minutes) {
  if (minutes <= 0) return true;
  digitalWrite(PIN_RELAY, HIGH);
  unsigned long t0 = millis(), dur = (unsigned long)minutes * 60000UL;
  bool completed = true;
  while (millis() - t0 < dur) {
    delay(1000);
    if (millis() - t0 > 30000UL && readTheta() >= THETA_JENUH) {   // pemutus darurat
      completed = false;
      break;
    }
  }
  digitalWrite(PIN_RELAY, LOW);
  return completed;
}

// ======================= Komunikasi =======================
void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) delay(500);
}

void sendTelemetry(const DateTime& t, int week, const char* sess, float theta, float temp, float rh,
                   float thNext, int actionMin, float reward, bool safety, int sIdx, float waterL) {
  connectWifi();
  if (WiFi.status() != WL_CONNECTED) return;     // data tetap tersimpan di Q lokal
  char ts[25];
  snprintf(ts, sizeof(ts), "%04d-%02d-%02dT%02d:%02d:%02d", t.year(), t.month(), t.day(), t.hour(), t.minute(), t.second());
  StaticJsonDocument<512> doc;
  doc["device_id"] = DEVICE_ID;  doc["group"] = GROUP;  doc["ts"] = ts;
  doc["week"] = week;  doc["session"] = sess;
  doc["theta"] = theta;  doc["temp"] = temp;  doc["rh"] = rh;  doc["theta_next"] = thNext;
  doc["action_min"] = actionMin;  doc["reward"] = reward;  doc["safety"] = safety;
  doc["q_state_index"] = sIdx;  doc["water_l"] = waterL;
  String body; serializeJson(doc, body);
  HTTPClient http;
  http.begin(SERVER_URL);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST(body);
  Serial.printf("POST -> %d\n", code);
  http.end();
}

// ======================= Satu siklus keputusan =======================
void runCycle(int sessIdx) {
  DateTime now = rtc.now();
  int week = currentWeek(now);

  // 1) Observasi
  float theta = readTheta();
  float temp = dht.readTemperature();
  float rh = dht.readHumidity();
  if (isnan(temp)) temp = 28.0f;     // nilai aman bila DHT22 gagal baca
  if (isnan(rh)) rh = 70.0f;
  int s = stateIndex(theta, temp, rh, week);

  // 2) Safety interlock: theta >= 80 atau >= theta_max(minggu) -> aksi 0
  bool safety = (theta >= THETA_JENUH) || (theta >= thetaMaxWeek(week));
  int aIdx = safety ? 0 : pilihAksi(s, theta, week);
  int actionMin = ACTIONS_MIN[aIdx];

  // 3) Eksekusi (relai GPIO26) lalu tunggu 15 menit hanya jika pompa menyala (A_t > 0)
  float thNext = theta;
  if (actionMin > 0) {
    bool full = runPump(actionMin);
    if (!full) safety = true;
    delay(WAIT_AFTER_MS);
    thNext = readTheta();
  }

  // 4) reward, update Q
  float r = computeReward(thNext, week, actionMin);
  int sNext = stateIndex(thNext, temp, rh, week);
  float maxNext = Q[sNext][argmaxQ(sNext)];
  Q[s][aIdx] += ALPHA * (r + GAMMA * maxNext - Q[s][aIdx]);

  // 5) Kirim ke server
  sendTelemetry(now, week, SESSION_NAMES[sessIdx], theta, temp, rh, thNext, actionMin, r, safety, s,
                actionMin * FLOW_L_PER_MIN);
  Serial.printf("[%s] s=%d A=%d mnt theta=%.1f->%.1f R=%.2f\n", SESSION_NAMES[sessIdx], s, actionMin, theta, thNext, r);
}

// ======================= Arduino =======================
void setup() {
  Serial.begin(115200);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_RELAY, LOW);          // pompa mati saat boot
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_SOIL, ADC_11db);
  dht.begin();
  Wire.begin(21, 22);
  if (!rtc.begin()) { Serial.println("RTC DS3231 tidak ditemukan"); }
  connectWifi();
}

void loop() {
  DateTime now = rtc.now();
  for (int i = 0; i < 3; i++) {
    int key = (int)(now.unixtime() / 86400L) * 10 + i;
    if (now.hour() == SESSION_H[i] && now.minute() == SESSION_M[i] && key != lastDoneKey) {
      lastDoneKey = key;
      runCycle(i);
    }
  }
  delay(5000);
}
