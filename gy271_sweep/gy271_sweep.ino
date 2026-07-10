/**
 * gy271_sweep.ino
 *
 * Live field-strength sweep monitor for the GY-271 (QMC5883P variant).
 *
 * Chip streams 4 bytes raw: [XLSB, XMSB, YLSB, YMSB]
 * No register addressing — raw requestFrom only.
 * No init sequence needed.
 *
 * Board: Arduino Uno WiFi Rev2 (ATmega4809)
 * Baud:  9600
 *
 * WIRING
 *   VCC → 3.3V, GND → GND, SDA → A4, SCL → A5
 *
 * CSV format:
 *   CSV,<ms>,<x_raw>,<y_raw>,<x_uT>,<y_uT>,<mag_uT>  |bar|
 */

#include <Arduino.h>
#include <Wire.h>

#define CHIP_ADDR           0x60
#define SAMPLE_INTERVAL_MS  100
#define BASELINE_SAMPLES    50
#define BASELINE_DELAY_MS   50
#define BAR_WIDTH           20
#define BAR_SCALE_FACTOR    2.0f

// ±2G full scale: 15000 LSB/G × 100 µT/G → 0.006667 µT/count
#define UT_PER_COUNT  0.006667f

static float    baselineMag  = 0.0f;
static uint32_t lastSampleMs = 0;

// ---------------------------------------------------------------------------
// Raw 4-byte read — no register address, just requestFrom
// ---------------------------------------------------------------------------

static bool readAxes(int16_t &x, int16_t &y) {
  Wire.requestFrom(CHIP_ADDR, (uint8_t)4);
  if (Wire.available() < 4) {
    // drain anything that arrived
    while (Wire.available()) Wire.read();
    return false;
  }
  uint8_t xl = Wire.read();
  uint8_t xh = Wire.read();
  uint8_t yl = Wire.read();
  uint8_t yh = Wire.read();
  x = (int16_t)(xl | ((int16_t)xh << 8));
  y = (int16_t)(yl | ((int16_t)yh << 8));
  return true;
}

// ---------------------------------------------------------------------------
// Halt with LED blink
// ---------------------------------------------------------------------------

static void haltError(const char *msg) {
  Serial.print(F("# [FATAL] "));
  Serial.println(msg);
  Serial.flush();
  pinMode(LED_BUILTIN, OUTPUT);
  while (true) {
    digitalWrite(LED_BUILTIN, HIGH); delay(100);
    digitalWrite(LED_BUILTIN, LOW);  delay(100);
  }
}

// ---------------------------------------------------------------------------
// ASCII bar graph
// ---------------------------------------------------------------------------

static void printBar(float value, float fullScale) {
  int filled = (fullScale > 0.0f)
               ? (int)((value / fullScale) * (float)BAR_WIDTH)
               : 0;
  if (filled < 0)         filled = 0;
  if (filled > BAR_WIDTH) filled = BAR_WIDTH;
  Serial.print("|");
  for (int i = 0; i < BAR_WIDTH; i++) Serial.print(i < filled ? "#" : ".");
  Serial.print("|");
}

// ---------------------------------------------------------------------------
// Collect baseline
// ---------------------------------------------------------------------------

static void collectBaseline() {
  Serial.println(F("# Collecting baseline (keep magnet away)..."));
  Serial.flush();

  float  sumMag = 0.0f;
  int    good   = 0;
  int16_t x, y;

  for (int i = 0; i < BASELINE_SAMPLES; i++) {
    if (readAxes(x, y)) {
      float xUT = x * UT_PER_COUNT;
      float yUT = y * UT_PER_COUNT;
      sumMag += sqrtf(xUT*xUT + yUT*yUT);
      good++;
    }
    delay(BASELINE_DELAY_MS);
    if ((i % 10) == 0) { Serial.print(F("#   .")); Serial.flush(); }
    if ((i % 10) == 9) { Serial.println();          Serial.flush(); }
  }
  Serial.println();

  if (good == 0) haltError("All baseline reads failed.");

  baselineMag = sumMag / (float)good;
  Serial.print(F("# Baseline: "));
  Serial.print(baselineMag, 2);
  Serial.print(F(" uT  ("));
  Serial.print(good);
  Serial.println(F(" good reads)"));
  Serial.flush();
}

// ---------------------------------------------------------------------------
// setup
// ---------------------------------------------------------------------------

void setup() {
  Serial.begin(9600);
  while (!Serial) {}
  delay(100);

  Serial.println(F("# Press Enter to start..."));
  Serial.flush();
  while (Serial.available()) Serial.read();
  while (!Serial.available()) {}
  while (Serial.available())  Serial.read();

  Serial.println(F("# GY-271 sweep | 9600 baud | raw 4-byte reads"));
  Serial.flush();

  Wire.begin();
  delay(500);

  // Confirm chip present
  bool found = false;
  for (int i = 0; i < 20; i++) {
    Wire.beginTransmission(CHIP_ADDR);
    if (Wire.endTransmission(true) == 0) { found = true; break; }
    delay(100);
  }
  if (!found) haltError("No ACK at 0x60.");

  // Verify we can get 4 bytes
  int16_t tx, ty;
  if (!readAxes(tx, ty)) haltError("Raw read failed.");
  Serial.print(F("# First read: x="));
  Serial.print(tx);
  Serial.print(F(" y="));
  Serial.println(ty);
  Serial.flush();

  delay(100);

  Serial.println(F("# CSV: CSV,ms,x_raw,y_raw,x_uT,y_uT,mag_uT |bar|"));
  Serial.flush();

  collectBaseline();

  Serial.println(F("# Sweep started. Bring magnet toward sensor."));
  Serial.flush();

  lastSampleMs = millis();
}

// ---------------------------------------------------------------------------
// loop
// ---------------------------------------------------------------------------

void loop() {
  uint32_t now = millis();
  if (now - lastSampleMs < SAMPLE_INTERVAL_MS) return;
  lastSampleMs = now;

  int16_t x, y;
  if (!readAxes(x, y)) return;

  float xUT   = x * UT_PER_COUNT;
  float yUT   = y * UT_PER_COUNT;
  float magUT = sqrtf(xUT*xUT + yUT*yUT);
  float fullScale = baselineMag * BAR_SCALE_FACTOR;

  char tsBuf[12];
  snprintf(tsBuf, sizeof(tsBuf), "%7lu", (unsigned long)now);

  Serial.print(F("CSV,"));
  Serial.print(tsBuf);
  Serial.print(F(","));
  Serial.print(x);
  Serial.print(F(","));
  Serial.print(y);
  Serial.print(F(","));
  Serial.print(xUT, 2);
  Serial.print(F(","));
  Serial.print(yUT, 2);
  Serial.print(F(","));
  Serial.print(magUT, 2);
  Serial.print(F("  "));
  printBar(magUT, fullScale);
  Serial.println();
  Serial.flush();
}
