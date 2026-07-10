/**
 * rylr998_beacon.ino
 *
 * Arduino Uno WiFi Rev2 + REYAX RYLR998 LoRa module.
 * Configurable as TX or RX via the MODE define below.
 *
 * TX mode: transmits BS26:PKT:N every TX_INTERVAL_MS. Packet sequence number
 *          acts as elapsed-time counter (PKT:1 = T+1s from power-on).
 *
 * RX mode: receives packets continuously (RYLR998 receives passively when
 *          not transmitting — no mode-switch AT command needed). Parses
 *          incoming +RCV lines and prints a CSV line to USB Serial:
 *            CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths_db>
 *          Non-CSV lines are prefixed with # so log_receiver.py ignores them.
 *
 * Sync word: RYLR998 default (SX1276 private = 0x12). The Heltec/SX1262
 *            uses 0x1424 as its private sync word — these are the standard
 *            cross-chip pairing and interoperate on the air without config.
 *
 * Payload prefix BS26: filters out any other 915 MHz LoRa traffic nearby.
 *
 * Board:   Arduino Uno WiFi Rev2 (ATmega4809)
 * Module:  REYAX RYLR998 (SX1276, AT-command interface)
 *
 * ---------------------------------------------------------------------------
 * WIRING
 * ---------------------------------------------------------------------------
 *   Arduino Uno WiFi Rev2        RYLR998
 *   ─────────────────────        ───────
 *   3.3V                    ──►  VDD   (3.3V only — do NOT use 5V)
 *   GND                     ──►  GND
 *   D1 (TX) ──[ 1kΩ ]──────►    RXD
 *   D0 (RX)           ◄────      TXD
 *   D7 (optional)     ──────►    NRST
 * ---------------------------------------------------------------------------
 */

#include <Arduino.h>

// ---------------------------------------------------------------------------
// Role — change MODE to TX or RX
// ---------------------------------------------------------------------------
#define TX   0
#define RX   1
#define MODE TX   // <-- change this line only

// ---------------------------------------------------------------------------
// RF configuration — must match on both boards
// ---------------------------------------------------------------------------
#define RYLR_SERIAL       Serial1
#define RYLR_BAUD         115200

#define RF_FREQUENCY      915000           // kHz
#define TX_POWER          22               // dBm (0..22)
#define LORA_NETWORK_ID   18
#define LORA_ADDRESS      1
// SF7, BW125kHz, CR4/5, preamble=12
#define LORA_PARAMETER    "7,7,1,12"

#define TX_INTERVAL_MS    1000             // ms between transmissions
#define DEST_ADDRESS      1

// Payload prefix — filters own traffic from other 915 MHz LoRa devices
#define PAYLOAD_PREFIX    "BS26:"

// ---------------------------------------------------------------------------
#define RYLR_RESET_PIN    7                // set -1 to disable hardware reset

static uint32_t packetCount = 0;
static uint32_t lastTxMs    = 0;

// RX line buffer
static char     rxLine[128];
static uint8_t  rxPos = 0;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

bool atCmd(const char *cmd, uint16_t timeoutMs = 500) {
  while (RYLR_SERIAL.available()) RYLR_SERIAL.read();

  RYLR_SERIAL.print(cmd);
  RYLR_SERIAL.print("\r\n");
  Serial.print("# >> ");
  Serial.println(cmd);

  uint32_t t0 = millis();
  String resp = "";
  while (millis() - t0 < timeoutMs) {
    while (RYLR_SERIAL.available()) {
      char c = (char)RYLR_SERIAL.read();
      if (c == '\n') {
        resp.trim();
        if (resp.length() > 0) {
          Serial.print("# << ");
          Serial.println(resp);
          if (resp.startsWith("+OK") || resp.startsWith("+READY")) return true;
          if (resp.startsWith("+ERR"))                               return false;
          resp = "";
        }
      } else if (c != '\r') {
        resp += c;
      }
    }
  }
  Serial.println("# << [timeout]");
  return false;
}

void hardReset() {
  if (RYLR_RESET_PIN < 0) return;
  pinMode(RYLR_RESET_PIN, OUTPUT);
  digitalWrite(RYLR_RESET_PIN, LOW);
  delay(10);
  digitalWrite(RYLR_RESET_PIN, HIGH);
  delay(200);
}

/**
 * Parse a RYLR998 +RCV line and emit a CSV record to USB Serial.
 *
 * RYLR998 +RCV format:
 *   +RCV=<addr>,<len>,<data>,<rssi>,<snr>
 *
 * Example:
 *   +RCV=1,14,BS26:PKT:42,-67,9
 *
 * RSSI: integer dBm (already absolute, e.g. -67)
 * SNR:  integer dB  (e.g. 9 or -2)
 *
 * We emit snr * 100 as snr_hundredths so the format matches the Heltec
 * firmware (which uses snr * 25 from the 0.25 dB resolution SX1262 value).
 * The RYLR998 gives whole-dB SNR, so multiply by 100 to keep the same
 * column meaning. log_receiver.py divides by 100 to recover dB.
 */
void parseAndEmitRcv(const char *line) {
  // Expect: +RCV=addr,len,data,rssi,snr
  if (strncmp(line, "+RCV=", 5) != 0) return;

  char buf[128];
  strncpy(buf, line + 5, sizeof(buf) - 1);
  buf[sizeof(buf) - 1] = '\0';

  // Tokenise: addr, len, data, rssi, snr
  char *token;
  char *addr_s  = strtok(buf, ",");   // addr
  char *len_s   = strtok(NULL, ",");  // len
  char *data_s  = strtok(NULL, ",");  // data — may contain colons but not commas
  char *rssi_s  = strtok(NULL, ",");  // rssi
  char *snr_s   = strtok(NULL, ",");  // snr (may have trailing \r)

  if (!addr_s || !len_s || !data_s || !rssi_s || !snr_s) {
    Serial.print("# [RX] Parse error: ");
    Serial.println(line);
    return;
  }

  // Strip any trailing whitespace/CR from snr_s
  char *p = snr_s;
  while (*p && *p != '\r' && *p != '\n' && *p != ' ') p++;
  *p = '\0';

  // Only process packets with our prefix
  if (strncmp(data_s, PAYLOAD_PREFIX, strlen(PAYLOAD_PREFIX)) != 0) {
    Serial.print("# [RX] Ignored foreign packet: ");
    Serial.println(data_s);
    return;
  }

  // Parse sequence number from "BS26:PKT:N"
  const char *seqStr = data_s + strlen(PAYLOAD_PREFIX) + 4; // skip "PKT:"
  long pktSeq  = atol(seqStr);
  int  rssi    = atoi(rssi_s);
  int  snr     = atoi(snr_s);
  int  snrHundredths = snr * 100;

  // CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths>
  Serial.print("CSV,");
  Serial.print(millis());
  Serial.print(",");
  Serial.print(pktSeq);
  Serial.print(",");
  Serial.print(rssi);
  Serial.print(",");
  Serial.println(snrHundredths);
}

// ---------------------------------------------------------------------------
// setup
// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(500);

  Serial.println("# -----------------------------");
#if MODE == TX
  Serial.println("# RYLR998 — TX mode");
#else
  Serial.println("# RYLR998 — RX mode");
#endif
  Serial.println("# -----------------------------");
  Serial.print("# Freq:    "); Serial.print(RF_FREQUENCY); Serial.println(" kHz");
  Serial.print("# Power:   "); Serial.print(TX_POWER);     Serial.println(" dBm");
  Serial.print("# Param:   "); Serial.println(LORA_PARAMETER);
  Serial.print("# Net ID:  "); Serial.println(LORA_NETWORK_ID);
  Serial.print("# Address: "); Serial.println(LORA_ADDRESS);
  Serial.println("# -----------------------------");

  hardReset();
  RYLR_SERIAL.begin(RYLR_BAUD);
  delay(100);

  Serial.println("# Configuring RYLR998...");

  if (!atCmd("AT")) {
    Serial.println("# [WARN] AT test failed — check wiring / baud rate");
  }

  { char buf[32]; snprintf(buf, sizeof(buf), "AT+NETWORKID=%d", LORA_NETWORK_ID); atCmd(buf); }
  { char buf[32]; snprintf(buf, sizeof(buf), "AT+ADDRESS=%d",   LORA_ADDRESS);    atCmd(buf); }
  { char buf[32]; snprintf(buf, sizeof(buf), "AT+BAND=%d000",   RF_FREQUENCY);    atCmd(buf); }
  { char buf[48]; snprintf(buf, sizeof(buf), "AT+PARAMETER=%s", LORA_PARAMETER);  atCmd(buf); }
  { char buf[32]; snprintf(buf, sizeof(buf), "AT+CRFOP=%d",     TX_POWER);        atCmd(buf); }

  Serial.println("# -----------------------------");

#if MODE == TX
  Serial.println("# Transmitting...");
  lastTxMs = millis() - TX_INTERVAL_MS;  // fire immediately on first loop
#else
  Serial.println("# Listening — waiting for first packet...");
  Serial.println("# CSV format: CSV,board_ms,pkt_seq,rssi_dbm,snr_hundredths_db");
  // RYLR998 receives passively when not transmitting — nothing extra needed
#endif
}

// ---------------------------------------------------------------------------
// loop
// ---------------------------------------------------------------------------
void loop() {
#if MODE == TX
  // ---- transmit every TX_INTERVAL_MS ----
  uint32_t now = millis();
  if (now - lastTxMs >= TX_INTERVAL_MS) {
    lastTxMs = now;
    packetCount++;

    char payload[48];
    snprintf(payload, sizeof(payload), "%sPKT:%lu", PAYLOAD_PREFIX, packetCount);
    uint8_t payloadLen = strlen(payload);

    char cmd[64];
    snprintf(cmd, sizeof(cmd), "AT+SEND=%d,%d,%s", DEST_ADDRESS, payloadLen, payload);

    Serial.print("# [TX #"); Serial.print(packetCount);
    Serial.print("] Sending \""); Serial.print(payload); Serial.println("\"...");

    bool ok = atCmd(cmd, 3000);
    if (!ok) {
      Serial.print("# [TX #"); Serial.print(packetCount); Serial.println("] FAILED");
    }
  }

#else
  // ---- RX mode: accumulate bytes from RYLR998 into line buffer ----
  while (RYLR_SERIAL.available()) {
    char c = (char)RYLR_SERIAL.read();
    if (c == '\n') {
      rxLine[rxPos] = '\0';
      rxPos = 0;
      // Strip trailing \r if present
      int len = strlen(rxLine);
      if (len > 0 && rxLine[len - 1] == '\r') rxLine[len - 1] = '\0';
      if (strlen(rxLine) > 0) {
        parseAndEmitRcv(rxLine);
      }
    } else {
      if (rxPos < sizeof(rxLine) - 1) {
        rxLine[rxPos++] = c;
      }
    }
  }
#endif
}
