/**
 * lora_beacon.ino
 *
 * Heltec WiFi LoRa 32 V3 — LoRa signal attenuation test beacon / receiver.
 * Configurable as TX or RX via the MODE define below.
 *
 * TX mode: transmits BS26:PKT:N every TX_INTERVAL_MS. Packet sequence number
 *          acts as elapsed-time counter (PKT:1 = T+1s from power-on).
 *
 * RX mode: receives packets continuously. On each received packet prints a
 *          CSV line to Serial for log_receiver.py to capture:
 *            CSV,<board_ms>,<pkt_seq>,<rssi>,<snr_tenth_db>
 *          Non-CSV lines (boot messages, errors) are prefixed with # so the
 *          logger ignores them.
 *
 * Sync word: library default (0x1424 on SX1262). The RYLR998/SX1276 uses
 *            0x12 — these two values are the standard cross-chip private
 *            sync word pairing and interoperate on the air without any
 *            configuration change.
 *
 * Payload prefix BS26: filters out any other 915 MHz LoRa traffic nearby.
 *
 * Board:   Heltec WiFi LoRa 32 (V3)
 * Library: Heltec ESP32 Dev-Boards
 */

#include "LoRaWan_APP.h"

// ---------------------------------------------------------------------------
// Role — change MODE to TX or RX
// ---------------------------------------------------------------------------
#define TX   0
#define RX   1
#define MODE RX   // <-- change this line only

// ---------------------------------------------------------------------------
// RF configuration — must match on both boards
// ---------------------------------------------------------------------------
#define RF_FREQUENCY          915000000  // Hz
#define TX_OUTPUT_POWER       22         // dBm (-9 to 22 for SX1262)
#define LORA_BANDWIDTH        0          // 0=125kHz, 1=250kHz, 2=500kHz
#define LORA_SPREADING_FACTOR 7          // SF7..SF12
#define LORA_CODINGRATE       1          // 1=4/5, 2=4/6, 3=4/7, 4=4/8
#define LORA_PREAMBLE_LENGTH  12
#define LORA_FIX_LENGTH_ON    false
#define LORA_IQ_INVERSION_ON  false

// TX-only
#define TX_INTERVAL_MS        1000       // ms between transmissions

// Payload prefix — filters own traffic from other 915 MHz LoRa devices
#define PAYLOAD_PREFIX        "BS26:"
// ---------------------------------------------------------------------------

#define BUFFER_SIZE 64

char txpacket[BUFFER_SIZE];
char rxpacket[BUFFER_SIZE];

static RadioEvents_t RadioEvents;

typedef enum { STATUS_TX, STATUS_RX_WAIT, STATUS_LOWPOWER } States_t;
States_t state;

uint32_t packetCount = 0;

// ---------------------------------------------------------------------------
// TX callbacks
// ---------------------------------------------------------------------------
void OnTxDone(void) {
  Serial.printf("# [TX #%lu] Sent OK\n", packetCount);
  state = STATUS_TX;
}

void OnTxTimeout(void) {
  Radio.Sleep();
  Serial.printf("# [TX #%lu] TIMEOUT\n", packetCount);
  state = STATUS_TX;
}

// ---------------------------------------------------------------------------
// RX callbacks
// ---------------------------------------------------------------------------
void OnRxDone(uint8_t *payload, uint16_t size, int16_t rssi, int8_t snr) {
  // The Heltec LoRaWan_APP library prepends a 5-byte internal header to the
  // payload buffer before calling OnRxDone. Skip it to get to the actual data.
  const uint8_t HEADER_BYTES = 5;
  if (size <= HEADER_BYTES) {
    Serial.println("# [RX] Packet too short (header only)");
    Radio.Rx(0);
    return;
  }
  uint8_t  *data    = payload + HEADER_BYTES;
  uint16_t  dataLen = size - HEADER_BYTES;

  // Null-terminate and copy
  uint16_t copyLen = (dataLen < BUFFER_SIZE - 1) ? dataLen : BUFFER_SIZE - 1;
  memcpy(rxpacket, data, copyLen);
  rxpacket[copyLen] = '\0';

  // Only process packets with our prefix
  if (strncmp(rxpacket, PAYLOAD_PREFIX, strlen(PAYLOAD_PREFIX)) != 0) {
    Serial.printf("# [RX] Ignored foreign packet: %s\n", rxpacket);
    Radio.Rx(0);
    return;
  }

  // Parse sequence number from "BS26:PKT:N"
  // Pointer advances past "BS26:PKT:"
  const char *seqStr = rxpacket + strlen(PAYLOAD_PREFIX) + 4; // skip "PKT:"
  long pktSeq = atol(seqStr);

  // SNR is in units of 0.25 dB from the radio; multiply by 25 to get
  // hundredths of dB, then print as tenths for the CSV (divide by 10 later).
  // Simpler: just cast snr directly — the SX1262 driver returns it already
  // in units of 0.25 dB as int8_t. Multiply by 25 gives hundredths.
  // For CSV we emit snr * 25 as an integer; log_receiver.py divides by 100
  // to get dB with two decimal places.
  int16_t snrRaw = (int16_t)snr * 25;  // hundredths of dB

  // CSV line: CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths>
  Serial.printf("CSV,%lu,%ld,%d,%d\n", millis(), pktSeq, rssi, snrRaw);

  // Return to receive
  Radio.Rx(0);
}

void OnRxTimeout(void) {
  Serial.println("# [RX] Timeout — resuming");
  Radio.Rx(0);
}

void OnRxError(void) {
  Serial.println("# [RX] Error — resuming");
  Radio.Rx(0);
}

// ---------------------------------------------------------------------------
// setup
// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(500);

  Serial.println("# -----------------------------");
#if MODE == TX
  Serial.println("# LoRa Heltec — TX mode");
#else
  Serial.println("# LoRa Heltec — RX mode");
#endif
  Serial.println("# -----------------------------");
  Serial.printf("# Freq:   %d Hz\n",  RF_FREQUENCY);
  Serial.printf("# Power:  %d dBm\n", TX_OUTPUT_POWER);
  Serial.printf("# SF:     %d\n",     LORA_SPREADING_FACTOR);
  Serial.printf("# BW:     %s kHz\n", LORA_BANDWIDTH == 0 ? "125" : LORA_BANDWIDTH == 1 ? "250" : "500");
  Serial.printf("# CR:     4/%d\n",   LORA_CODINGRATE + 4);
  Serial.println("# -----------------------------");

  Mcu.begin(HELTEC_BOARD, SLOW_CLK_TPYE);

  RadioEvents.TxDone    = OnTxDone;
  RadioEvents.TxTimeout = OnTxTimeout;
  RadioEvents.RxDone    = OnRxDone;
  RadioEvents.RxTimeout = OnRxTimeout;
  RadioEvents.RxError   = OnRxError;

  Radio.Init(&RadioEvents);
  Radio.SetChannel(RF_FREQUENCY);
  // Explicitly set private sync word (0x1424 on SX1262 = 0x12 on SX1276/RYLR998).
  // Heltec board package v3 defaults to 0x3444 (public/LoRaWAN) which will never
  // match the RYLR998 default. This must be set after Radio.Init().
  Radio.SetPublicNetwork(false);

#if MODE == TX
  Radio.SetTxConfig(
    MODEM_LORA,
    TX_OUTPUT_POWER,
    0,
    LORA_BANDWIDTH,
    LORA_SPREADING_FACTOR,
    LORA_CODINGRATE,
    LORA_PREAMBLE_LENGTH,
    LORA_FIX_LENGTH_ON,
    true,   // CRC on
    0, 0,   // freq hop off
    LORA_IQ_INVERSION_ON,
    3000    // TX timeout ms
  );
  Serial.println("# Transmitting...");
  state = STATUS_TX;

#else
  Radio.SetRxConfig(
    MODEM_LORA,
    LORA_BANDWIDTH,
    LORA_SPREADING_FACTOR,
    LORA_CODINGRATE,
    0,                      // AFC bandwidth (unused for LoRa)
    LORA_PREAMBLE_LENGTH,
    0,                      // symbol timeout (0 = disabled, use continuous RX)
    LORA_FIX_LENGTH_ON,
    0,                      // payload length (unused when fix length off)
    true,                   // CRC on
    0, 0,                   // freq hop off
    LORA_IQ_INVERSION_ON,
    true                    // continuous RX
  );
  Serial.println("# Listening — waiting for first packet...");
  Serial.println("# CSV format: CSV,board_ms,pkt_seq,rssi_dbm,snr_hundredths_db");
  Radio.Rx(0);
  state = STATUS_RX_WAIT;
#endif
}

// ---------------------------------------------------------------------------
// loop
// ---------------------------------------------------------------------------
void loop() {
#if MODE == TX
  switch (state) {
    case STATUS_TX:
      delay(TX_INTERVAL_MS);
      packetCount++;
      snprintf(txpacket, sizeof(txpacket), "%sPKT:%lu", PAYLOAD_PREFIX, packetCount);
      Serial.printf("# [TX #%lu] Sending \"%s\"...\n", packetCount, txpacket);
      Radio.Send((uint8_t *)txpacket, strlen(txpacket));
      state = STATUS_LOWPOWER;
      break;

    case STATUS_LOWPOWER:
      Radio.IrqProcess();
      break;

    default:
      break;
  }

#else
  // RX mode — just service IRQ, callbacks do the work
  Radio.IrqProcess();
#endif
}
