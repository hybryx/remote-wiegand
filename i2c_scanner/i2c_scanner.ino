/**
 * i2c_scanner.ino
 *
 * Scans the full I2C address space (0x01–0x7F) and prints every
 * address that ACKs. Run this first to confirm the GY-271 is wired
 * correctly and to identify which chip variant you have.
 *
 * Expected results:
 *   0x60 → QMC5883P  (this board — ADDR pin high)
 *   0x2C → QMC5883P  (default address)
 *   0x0D → QMC5883L  (older GY-271 boards)
 *   0x1E → HMC5883L  (genuine Honeywell part)
 *
 * Board: Arduino Uno WiFi Rev2 (ATmega4809)
 * Baud:  9600
 */

#include <Wire.h>

void setup() {
  Serial.begin(9600);
  while (!Serial) {}
  delay(100);
  Serial.println(F("# Press Enter to start..."));
  while (Serial.available()) Serial.read();
  while (!Serial.available()) {}
  while (Serial.available())  Serial.read();

  Serial.println("# I2C scanner — scanning 0x01 to 0x7F");
  Serial.println("# ------------------------------------");

  Wire.begin();
  delay(200);

  uint8_t found = 0;

  for (uint8_t addr = 1; addr < 128; addr++) {
    Wire.beginTransmission(addr);
    uint8_t err = Wire.endTransmission();

    if (err == 0) {
      Serial.print("# Device found at 0x");
      if (addr < 16) Serial.print("0");
      Serial.print(addr, HEX);

      if (addr == 0x60) Serial.print("  <-- QMC5883P (ADDR high)");
      if (addr == 0x2C) Serial.print("  <-- QMC5883P (default)");
      if (addr == 0x0D) Serial.print("  <-- QMC5883L");
      if (addr == 0x1E) Serial.print("  <-- HMC5883L");

      Serial.println();
      found++;
    }
  }

  Serial.println("# ------------------------------------");
  if (found == 0) {
    Serial.println("# No devices found.");
    Serial.println("# Check: VCC=3.3V, GND, SDA=A4, SCL=A5");
  } else {
    Serial.print("# ");
    Serial.print(found);
    Serial.println(" device(s) found.");
  }
  Serial.println("# Done. Reset board to scan again.");
}

void loop() {}
