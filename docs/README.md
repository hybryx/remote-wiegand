# ESPKey Field Deployment — Access Control Credential Capture

## Project Overview

This project is a portable access control credential capture platform built for physical security assessments. It combines an [ESPKey](https://github.com/octosavvi/ESPKey) Wiegand implant device with a Raspberry Pi that collects credentials over WiFi and remains remotely accessible to the operator over a cellular backhaul via Tailscale — regardless of what network the Pi is on or whether WiFi is available.

The platform has three hardware components:

1. **ESPKey** — A Wiegand implant device that sits on the access control wiring between a card reader and a panel. It captures every credential presented to the reader and stores it in an onboard log, accessible over its own WiFi AP.

2. **Raspberry Pi 4** — A field-deployed single-board computer running the credential collection software. It connects to the ESPKey's WiFi AP to pull credentials and logs them continuously. A cellular HAT provides an always-on out-of-band management channel.

3. **LoRa beacons** (supplementary) — Arduino/ESP32 firmware for RF signal attenuation testing during site surveys, using the 915 MHz LoRa band.

---

## Repository Structure

```
lora/
├── docs/                          # Project documentation (you are here)
│   └── README.md
│
├── espKey_interface/              # Pi-side credential collection software
│   ├── espkey.py                  # Main CLI — fetch, monitor, replay, export
│   ├── espkey_client.py           # HTTP client for the ESPKey device API
│   ├── config.py                  # Configuration loader (config.ini + CLI args)
│   ├── log_parser.py              # ESPKey log.txt parser → structured entries
│   ├── wiegand.py                 # Wiegand credential decoder (26/33/34/35/37-bit)
│   ├── requirements.txt           # Python deps: requests, rich
│   ├── config.ini.example         # Configuration template — copy to config.ini
│   ├── deploy.sh                  # One-command deployment script for the Pi
│   └── exports/                   # CSV/JSON credential exports (gitignored)
│
├── raspberryPi/                   # Raspberry Pi setup documentation
│   └── README.md                  # Full setup guide: cellular HAT, NM, Tailscale
│
├── lora_beacon/                   # LoRa firmware for Heltec WiFi LoRa 32 V3 (TX or RX)
│   ├── lora_beacon.ino
│   └── heltec_unofficial.h
│
├── rylr998_beacon/                # LoRa firmware for Arduino + REYAX RYLR998 (TX or RX)
│   └── rylr998_beacon.ino
│
├── tools/                         # Host-side tooling
│   └── log_receiver.py            # Serial CSV logger for attenuation test runs
│
├── gy271_sweep/                   # Magnetometer field-strength sweep (in progress)
│   └── gy271_sweep.ino            # GY-271 analog sweep sketch — hardware pending arrival
│
└── tools/                         # Host-side tooling
    └── log_receiver.py            # Serial CSV logger for attenuation test runs
```

---

## Component 1 — ESPKey Interface

### What it does

The `espKey_interface/` Python package connects to a deployed ESPKey device over its HTTP API and provides:

- **Credential fetching** — Pull the full Wiegand log in one shot
- **Continuous monitoring** — Poll every N seconds, print new credentials as they arrive
- **Credential replay** — Transmit a captured credential back through the Wiegand bus
- **Export** — Dump the log to CSV or JSON for offline analysis
- **Device management** — Read/write device config, restart, list files

### ESPKey device

The ESPKey runs its own 802.11 access point (`ESPKey-XXXXXX`) and serves a simple HTTP API on `192.168.4.1:80`. No internet connectivity is involved — it is a direct WiFi link between the Pi and the implant device.

### Wiegand decoding

The `wiegand.py` module decodes raw `hex:bitcount` log entries into structured credentials. Supported formats:

| Bits | Format |
|------|--------|
| 26   | H10301 Standard 26-bit |
| 33   | DSX 33-bit |
| 34   | HID 34-bit |
| 35   | HID Corporate 1000 35-bit |
| 37   | HID 37-bit with facility |

For each decoded credential: facility code, user ID, even/odd parity validation, and the card number without parity bits (DecNP) are extracted.

### CLI usage

```bash
# Activate the venv first
source /opt/espkey/venv/bin/activate

python espkey.py status                          # Device info and connectivity
python espkey.py fetch                           # One-shot fetch and display log
python espkey.py fetch --credentials-only        # Credentials only, no system messages
python espkey.py monitor                         # Continuous polling (default: 5s interval)
python espkey.py monitor --interval 2            # Poll every 2 seconds
python espkey.py replay 0044e517:26              # Replay a captured credential
python espkey.py export --format csv             # Export to CSV
python espkey.py export --format json            # Export to JSON
python espkey.py config get                      # Show ESPKey device configuration
python espkey.py config set station_ssid MyNet   # Set a device config value

# Override the device address at runtime
python espkey.py --host 192.168.4.1 status
```

### Configuration

Copy `config.ini.example` to `config.ini` and fill in your values. The file is gitignored and never committed.

```ini
[wifi]
ssid = ESPKey-XXXXXX        # SSID visible on the device label
password = yourpassword     # WPA2 passphrase
route_metric = 200          # NM route metric for wlan0 (see network section)

[espkey]
host = 192.168.4.1          # Always 192.168.4.1 when connected to the ESPKey AP
port = 80
username =                  # Leave blank if no HTTP auth configured on device
password =
timeout = 10
poll_interval = 5
export_dir = /opt/espkey/exports
```

The `[wifi]` section is consumed only by `deploy.sh` — the Python application reads `[espkey]` only.

Configuration priority (highest to lowest):
1. CLI flags (`--host`, `--port`, `--timeout`, etc.)
2. `config.ini` in the same directory as the script
3. `/opt/espkey/config.ini`
4. Built-in defaults

---

## Component 2 — Raspberry Pi Field Platform

### Hardware

| Component | Details |
|-----------|---------|
| SBC | Raspberry Pi 4 |
| Cellular HAT | Waveshare SIM7600X 4G HAT (B) |
| Modem chip | SIMCOM SIM7600G-H |
| SIM | T-Mobile prepaid data-only |
| OS | Debian GNU/Linux 13 (Trixie) |
| Kernel | 6.18.34+rpt-rpi-v8 (aarch64) |

### Network architecture

The Pi maintains three simultaneous network connections with a strict route metric priority ladder:

```
Interface   Metric   Subnet              Role
─────────────────────────────────────────────────────────────────
eth0          100    (wired LAN)         Dev/bench management
wlan0         200    192.168.4.0/24      ESPKey AP — data collection
usb0          700    192.168.225.0/24    T-Mobile cellular — Tailscale backhaul
```

**eth0** is the operator's management interface during setup and bench work. It is bound to the Pi's MAC address in the NetworkManager/netplan config to prevent it from claiming other interfaces.

**wlan0** connects to the ESPKey device's WiFi AP. This is the data path — the Python monitor service uses this link to reach `192.168.4.1`. The ESPKey AP does not provide internet connectivity; the kernel host route for `192.168.4.0/24` is what matters.

**usb0** is the cellular modem in RNDIS mode. It is the lowest-priority default route, used only when eth0 and wlan0 have no internet path. Tailscale rides over whatever the current best default route is — in the field, that will be usb0.

**Tailscale** provides the operator's persistent SSH access from anywhere on the tailnet:

```
Tailnet hostname:  <your-device-hostname>
Tailscale IPv4:    100.x.x.x (assigned by Tailscale on authentication)
```

From any device on the tailnet:

```bash
ssh <your-username>@<your-device-hostname>
```

### NetworkManager profiles

| Profile name | Interface | Notes |
|---|---|---|
| `netplan-eth0` | eth0 | MAC-bound to eth0's hardware address |
| `espkey-ap` | wlan0 | ESPKey WiFi AP, autoconnect, metric 200 |
| `tmobile-rndis` | usb0 | Cellular RNDIS, autoconnect-priority 10, metric 700 |

### Cellular modem — RNDIS mode

The SIM7600G-H is configured in **RNDIS mode (USB PID 9011)**, not QMI/MBIM. This makes the modem appear as a standard USB Ethernet adapter (`usb0`) — no ModemManager, no USB re-enumeration churn, no custom startup scripts. The modem connects in under 30 seconds from power-on. ModemManager is masked (`systemctl mask ModemManager`).

Full cellular setup documentation is in `raspberryPi/README.md`.

### The monitoring service

The credential monitor runs as a systemd service under a dedicated `espkey` system user:

```
Service:     espkey-monitor.service
Install:     /opt/espkey/
User:        espkey (system, no login shell)
Binary:      /opt/espkey/venv/bin/python espkey.py --host 192.168.4.1 monitor
Restart:     on-failure, 10s back-off
Log:         journald (SyslogIdentifier=espkey-monitor)
```

The service starts after NetworkManager. If the ESPKey AP is not yet in range when the Pi boots, the service fails and retries every 10 seconds until it can connect.

Useful commands:

```bash
# Live credential stream
journalctl -u espkey-monitor -f

# Last 50 lines
journalctl -u espkey-monitor -n 50

# Service control
systemctl status espkey-monitor
systemctl stop espkey-monitor
systemctl start espkey-monitor
```

---

## Deployment

### Prerequisites

- Raspberry Pi 4 running Debian 13 (Trixie) with NetworkManager
- Python 3.x and `python3-venv` installed
- Tailscale installed and authenticated (see `raspberryPi/README.md`)
- Cellular HAT installed and in RNDIS mode (see `raspberryPi/README.md`)
- Run as root on the Pi

### Steps

**1. Clone the repo onto the Pi (or rsync from your operator machine):**

```bash
rsync -av --exclude='venv/' --exclude='__pycache__/' --exclude='*.pyc' \
  --exclude='exports/*.csv' --exclude='exports/*.json' \
  espKey_interface/ <your-username>@<your-device-hostname>:/tmp/espkey_deploy/
```

**2. Create `config.ini` from the example:**

```bash
cp /tmp/espkey_deploy/config.ini.example /tmp/espkey_deploy/config.ini
nano /tmp/espkey_deploy/config.ini   # fill in your ESPKey SSID and password
```

**3. Run the deploy script as root:**

```bash
sudo bash /tmp/espkey_deploy/deploy.sh
```

The script is idempotent — safe to re-run for updates. It:

1. Creates `/opt/espkey/` and `exports/` directories
2. Copies all source files and `config.ini`
3. Creates the `espkey` system user (skips if already exists)
4. Adds the ESPKey WiFi NM profile (recreates if already exists)
5. Creates the Python venv and installs `requests` and `rich`
6. Writes and enables the `espkey-monitor` systemd unit

**4. Start the service:**

```bash
systemctl start espkey-monitor
journalctl -u espkey-monitor -f
```

The service enables on boot automatically. It will connect to the ESPKey AP whenever the SSID is visible and begin monitoring.

---

## Component 3 — LoRa RF Attenuation Testing

Two firmware files and a host-side logger for measuring RF signal attenuation through housing materials during site surveys. The system records RSSI (dBm), SNR (dB), and packet loss rate over time with wall-clock timestamps, producing a CSV for post-test analysis.

### Purpose

Each housing under test is placed over one board at a fixed distance from the other. The TX board fires a numbered packet every second. The RX board decodes each packet and reports RSSI/SNR over USB serial to `log_receiver.py` on a laptop. Gaps in the packet sequence number indicate lost packets (complete signal loss events). The resulting CSV can be compared across housings to quantify attenuation.

### Hardware

| Role | Board | Radio chip |
|---|---|---|
| TX or RX (configurable) | Heltec WiFi LoRa 32 V3 | SX1262 |
| TX or RX (configurable) | Arduino Uno WiFi Rev2 + REYAX RYLR998 | SX1276 |

Either board can be TX or RX — controlled by `#define MODE TX` / `#define MODE RX` at the top of each firmware file. For a test run, one board is TX and the other is RX. Swap the housing under test between runs.

### RF Configuration

Both boards are configured with matching parameters. These values must be identical on TX and RX or packets will not decode.

| Parameter | Value | Notes |
|---|---|---|
| Frequency | 915 MHz | US ISM band |
| Spreading Factor | SF7 | |
| Bandwidth | 125 Hz | |
| Coding Rate | 4/5 | |
| Preamble length | 12 | Set to 12 on both — RYLR998 AT+PARAMETER default |
| TX Power | 22 dBm | Maximum for both chips |
| Interval | 1000 ms | One packet per second |
| Sync word | Private | SX1262: `0x1424`, SX1276: `0x12` — cross-chip private pairing |
| Payload prefix | `BS26:` | Filters own traffic from other 915 MHz LoRa devices nearby |

### Known Hardware Gotchas

These issues were discovered during bring-up and are already fixed in the current firmware. Documented here for future reference.

**1. Heltec board package v3 defaults to public sync word**

The Heltec ESP32 Dev-Boards package version 3 sets the SX1262 sync word to `0x3444` (public/LoRaWAN) by default. The RYLR998/SX1276 uses `0x12` (private) by default. These do not match — packets arrive at the radio but are silently discarded before `OnRxDone` is called. Fix already applied: `Radio.SetPublicNetwork(false)` is called after `Radio.Init()` in `lora_beacon.ino`, forcing `0x1424` (private).

**2. Preamble length mismatch**

The Heltec firmware originally used preamble length `8`. The RYLR998 `AT+PARAMETER` string `"7,7,1,12"` sets preamble to `12`. A receiver cannot decode packets with a shorter preamble than the transmitter. Fix already applied: `LORA_PREAMBLE_LENGTH` is `12` in `lora_beacon.ino`.

**3. Heltec LoRaWan_APP library prepends a 5-byte header**

The `LoRaWan_APP` library on the Heltec prepends 5 bytes of internal header to the payload buffer before calling `OnRxDone`. If you read `payload` from byte 0, you get the header, not the data — `%s` prints nothing because the first byte is not printable ASCII. Fix already applied: `OnRxDone` in `lora_beacon.ino` skips the first 5 bytes (`payload + 5`) before processing.

**4. C preprocessor `#define MODE TX` / `#if MODE == TX` pattern**

Using `#define MODE TX` and `#if MODE == TX` does not work — both `TX` and `RX` are undefined identifiers in the preprocessor, which evaluates them both as `0`, making every `#if MODE == TX` branch true regardless of what `MODE` is set to. Fix already applied: `TX` and `RX` are explicitly defined as integer values (`#define TX 0` / `#define RX 1`) before any `#if` comparison.

### Firmware Files

#### `lora_beacon/lora_beacon.ino` — Heltec WiFi LoRa 32 V3

```
Board:   Heltec WiFi LoRa 32 V3
Library: Heltec ESP32 Dev-Boards (v3, install via Arduino IDE Boards Manager)
URL:     https://resource.heltec.cn/download/package_heltec_esp32_index.json
Select:  Tools → Board → Heltec ESP32 Arduino → WiFi LoRa 32 (V3)
Baud:    115200
```

Change role at the top of the file:
```c
#define MODE RX   // change to TX to transmit
```

In RX mode, prints to USB serial:
```
CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths>
```
All other output (boot messages, errors) is prefixed with `#`.

#### `rylr998_beacon/rylr998_beacon.ino` — Arduino Uno WiFi Rev2 + RYLR998

```
Board:   Arduino Uno WiFi Rev2
Module:  REYAX RYLR998 (SX1276, AT-command interface)
Baud:    115200
```

Change role at the top of the file:
```c
#define MODE TX   // change to RX to receive
```

The RYLR998 receives passively when not transmitting — no AT mode-switch command is needed. In RX mode, the firmware reads `+RCV=addr,len,data,rssi,snr` lines from the module over Serial1 and re-emits the same `CSV,...` format to USB serial.

**Wiring:**

```
Arduino Uno WiFi Rev2        RYLR998
─────────────────────        ───────
3.3V                    ──►  VDD   (3.3V only — do NOT use 5V)
GND                     ──►  GND
D1 (TX) ──[ 1kΩ ]──────►    RXD
D0 (RX)           ◄────      TXD
D7 (optional)     ──────►    NRST
```

The 1 kΩ series resistor on the D1 → RXD line is required — the RYLR998 is 3.3V logic and the Uno WiFi Rev2 drives 5V. The TXD → D0 direction is safe as-is.

### Host Logger — `tools/log_receiver.py`

Reads `CSV,...` lines from the RX board over USB serial, adds wall-clock timestamps, detects dropped packets, and writes a CSV file.

**Dependencies:**
```bash
pip install pyserial
```

**Usage:**
```bash
python log_receiver.py                            # interactive port picker
python log_receiver.py --port COM4                # Windows
python log_receiver.py --port /dev/cu.usbserial-x # macOS
python log_receiver.py --port COM4 --out run1.csv  # explicit output path
```

Output file is written to the current working directory as `lora_log_YYYYMMDD_HHMMSS.csv` unless `--out` is specified. The full absolute path is printed at session end.

**Output CSV columns:**

| Column | Type | Description |
|---|---|---|
| `wall_time` | HH:MM:SS.mmm | Wall-clock timestamp when packet was received by logger |
| `board_ms` | integer | `millis()` from the RX board at time of receipt |
| `t_elapsed_sec` | integer | Seconds since TX power-on (`pkt_seq - first_pkt_seq`) |
| `pkt_seq` | integer | Packet sequence number from TX (`PKT:N`) |
| `rssi_dbm` | integer | Received signal strength in dBm (more negative = weaker) |
| `snr_db` | float | Signal-to-noise ratio in dB (negative = below noise floor) |

**Timing / sync model:**

The TX board fires `BS26:PKT:1`, `PKT:2`, `PKT:3`... exactly once per second from power-on. The packet sequence number is the elapsed-time counter:

- `PKT:1` = T+1s after TX powered on
- `PKT:N` = T+Ns after TX powered on
- `t_elapsed_sec = pkt_seq - first_pkt_seq` (computed by logger, column in CSV)

**Walk test procedure:**

1. Flash RX board, connect to laptop, run `log_receiver.py` — it idles waiting
2. Power on TX board and start a stopwatch simultaneously
3. Logger prints sync marker when first packet arrives: `[SYNC] First packet PKT:N at HH:MM:SS`
4. Conduct the test (walk away and back, or place housing over one board)
5. Note stopwatch times for events against packet sequence numbers
6. Press Ctrl+C to end — summary and CSV path are printed

**Dropped packet detection:**

Gaps in the sequence number are detected and printed to terminal in real time:
```
[14:23:47] T+46s  --- DROPPED 3 packets (PKT:44..PKT:46)
```
Dropped packets do not appear as rows in the CSV — the gap in `pkt_seq` values is the record.

**End-of-session summary (terminal only, not in CSV):**
```
Duration:         3m 22s
Packets:          189/202 received  (93.6% delivery)
Dropped:          13 (6.4%)
RSSI min/avg/max: -97 / -71 / -52 dBm
Output:           C:\Users\...\lora_log_20260708_142301.csv
```

### Analysis Notes for Downstream Agents

The CSV produced by `log_receiver.py` is designed for programmatic analysis. Key points:

- **RSSI is in dBm** — values are negative integers. -50 dBm is strong, -90 dBm is weak, below -100 dBm is typically undecodable at SF7/BW125.
- **SNR is in dB** — positive SNR means signal is above the noise floor. Negative SNR means the signal is below the noise floor but LoRa's spread-spectrum encoding can still decode it (down to approximately -20 dB at SF12, approximately -7.5 dB at SF7).
- **Dropped packets** appear as gaps in `pkt_seq`. To compute total packet loss for a run: `(max(pkt_seq) - min(pkt_seq) + 1 - row_count) / (max(pkt_seq) - min(pkt_seq) + 1)`.
- **`t_elapsed_sec`** is the canonical time axis. `wall_time` is the host clock at receipt and may jitter slightly due to serial buffering and OS scheduling. Use `t_elapsed_sec` for signal-vs-time plots.
- **Housing comparison** — run one CSV per housing at the same TX power and distance. Compare mean RSSI, packet loss rate, and the RSSI floor (min RSSI) across runs.
- **TX power** is fixed at 22 dBm (max) for all current test runs. If comparing runs at different power levels, note the `TX_OUTPUT_POWER` define from the firmware.

---

## Component 4 — Magnetometer Field-Strength Research (In Progress)

### Purpose

The GY-271 triple-axis magnetometer sweep is an active research thread investigating whether a passive magnetic sensor can be used to characterize the physical environment around a concealed implant — for example, detecting proximity of metallic door frames, magnetic latches, or other environmental markers relevant to placement and concealment.

The immediate practical question: can an analog field-strength measurement give useful signal about what material is surrounding the sensor? The LoRa attenuation tests showed that enclosure material matters significantly for RF propagation. A magnetometer sweep provides a complementary analog characterization of the physical installation environment without requiring active RF transmission.

### Hardware

| Component | Details |
|---|---|
| Sensor | GY-271 triple-axis magnetometer breakout |
| Chip variants | QMC5883L (I2C 0x0D) or HMC5883L (I2C 0x1E) — auto-detected at boot |
| Host board | Arduino Uno WiFi Rev2 (ATmega4809) |
| Interface | I2C (A4/A5) |

The GY-271 requires **3.3V only** — do not connect to 5V.

**Note on chip selection:** An earlier iteration of this research used an HW-477 Hall effect sensor. The HW-477 produces a digital output (field present / not present) which proved insufficient — a threshold trigger does not capture the gradient of field strength needed for distance and material characterization. The GY-271 magnetometer produces a continuous analog vector measurement, which is the correct output type for this work.

### What the sketch does

`gy271_sweep/gy271_sweep.ino` streams analog field-strength data at 10 Hz over USB serial. On boot it collects a 50-sample zero-field baseline, then continuously outputs:

```
CSV,<timestamp_ms>,<x>,<y>,<z>,<mag_raw>,<mag_uT>  |<bar>|
```

- `mag_uT` — vector magnitude in microtesla (µT), calibrated to the detected chip variant
- Bar graph auto-scales to 2× the baseline magnitude for real-time visual feedback
- All diagnostic output is prefixed with `#` so a CSV parser can ignore it

The output is designed for a manual distance sweep: move an object of interest (magnet, metal sheet, door hardware) toward/away from the sensor, record `mag_uT` at each distance, and build a field-vs-distance profile.

### Current status

**Hardware pending.** The GY-271 sensor board has not yet arrived. The sketch is complete and ready to flash once hardware is available. No test data has been collected yet.

Next steps once hardware arrives:
1. Flash `gy271_sweep.ino` to the Arduino Uno WiFi Rev2
2. Collect a zero-field baseline
3. Sweep at measured distances from materials of interest (aluminum, steel, door frame hardware)
4. Log CSV output and plot field strength vs. distance for each material
5. Assess whether the sensor output is useful as a passive environmental probe in the concealment context

---

## AI Analysis — LoRa RF Attenuation Test Results

> **Note:** This section was generated by AI (Claude Sonnet 4.5) based on programmatic analysis of `lora_log_aluminum.xlsx` and `lora_log_steel.xlsx`. It is provided as a starting point for interpretation. Several areas are flagged for further investigation.

### Test Overview

Two housing materials were evaluated as potential enclosures for the ESPKey/Pi implant platform. Each housing was placed over one of the LoRa boards (TX or RX) while the other board was carried through a walk-away/walk-back pattern. Signal quality (RSSI, SNR) and packet delivery were recorded continuously at 1 packet/second on the 915 MHz ISM band at SF7/BW125/CR4-5, TX power 22 dBm.

### Test Structure

**Aluminum (`lora_log_aluminum.xlsx`)** — 2 scenario tabs, single TX session, 515 packets total (~8.5 min):

| Sheet | Scenario | t_elapsed range |
|---|---|---|
| `Enclosed` | Board inside sealed aluminum enclosure, walk out + back | 187–292 s |
| `External` | Board outside (bare, no housing), same walk pattern | 354–496 s |

**Steel (`lora_log_steel.xlsx`)** — 2 scenario tabs, single TX session, 331 packets total (~5.5 min):

| Sheet | Scenario | t_elapsed range |
|---|---|---|
| `Lid On` | Steel box fully closed, walk out + back | 9–143 s |
| `Lid Off` | Steel box open/lid removed, walk out + back | 180–297 s |

---

### Aluminum Results — Enclosed vs External

This is the most controlled comparison in the dataset: the same board at (approximately) the same walking distance, with and without the aluminum enclosure. The baseline RSSI with the board stationary and unenclosed was **-37 dBm mean**.

| Metric | Enclosed | External | Delta |
|---|---|---|---|
| Run mean RSSI | -81.3 dBm | -62.2 dBm | **-19.2 dB** |
| RSSI at furthest point (±5 samples) | -95.6 dBm | -76.9 dBm | **-18.7 dB** |
| Min RSSI observed | -107 dBm | -93 dBm | |
| SNR mean | +2.8 dB | +3.1 dB | |
| Packet loss | **0 / 515 = 0.0%** | — (same run) | |

The aluminum enclosure consistently imposed **approximately 19 dB of additional path loss** at 915 MHz across the full walk. Despite this, zero packets were dropped — however the signal floor reached -107 dBm, which is within a few dB of the SF7/BW125 decode limit (~-100 dBm). The link survived, but with very little margin remaining at the tested distance.

---

### Steel Results — Lid On vs Lid Off

> **Caveat for further investigation:** The lid-on and lid-off walks started at different distances from the receiver. The lid-on test began at very close range (RSSI -11 to -18 dBm, nearly touching) while the lid-off test started further out (-42 to -54 dBm). This means the run-mean comparison is misleading. The furthest-point comparison is more reliable but still imperfect since total walk distances may differ.

| Metric | Lid On | Lid Off |
|---|---|---|
| Run mean RSSI | -70.4 dBm | -75.6 dBm (biased by starting distance) |
| RSSI at furthest point (±5 samples) | -94.5 dBm | -83.8 dBm |
| Delta at furthest point | **-10.7 dB** | |
| RSSI stdev (full run) | **25.0 dB** | 12.9 dB |
| SNR mean | +1.75 dB | +2.39 dB |
| Min RSSI observed | -98 dBm | -97 dBm |
| Packet loss | **8 / 331 = 2.4%** | 0 (lid-off portion) |

All 8 dropped packets occurred during the **Lid On** phase at t=74–110 s (the walk-away portion), with RSSI ranging -87 to -98 dBm. The SNR dropped below zero (-2.25 dB minimum) at this point — the signal was below the noise floor and LoRa's spread-spectrum was working at the edge of its capability. The closed steel lid pushed the signal below the decode threshold at that distance.

The high stdev for the Lid On run (25.0 dB vs 12.9 dB for Lid Off) is notable and warrants further investigation — it may indicate resonance effects, multipath inside the steel box, or orientation sensitivity.

---

### Cross-Material Comparison

| Material | Scenario | Attenuation at furthest pt | Packet loss |
|---|---|---|---|
| Aluminum | Sealed enclosure | ~18–19 dB | 0.0% |
| Steel | Closed lid (walls present in both tests) | ~10–11 dB | 2.4% |

**Aluminum attenuates more than steel by ~8 dB** in these tests — but note this compares a fully sealed aluminum box against only the incremental effect of the steel lid (the steel box walls were present in both lid-on and lid-off conditions). The true total attenuation of a sealed steel enclosure was not isolated in this test and should be measured directly.

Despite attenuating harder, aluminum produced zero packet loss while steel produced drops. This is likely explained by the higher signal variance in the steel lid-on test (stdev 25.0 dB) — irregular attenuation creates unpredictable nulls even when the mean is acceptable.

---

### Baseline Signal Reference

| Condition | RSSI (mean) | Notes |
|---|---|---|
| No housing, stationary (aluminum test) | -37.0 dBm | t=0..186, ~same distance |
| No housing, stationary (steel test) | -22.7 dBm | t=0..8, very close proximity |
| Between aluminum tests (no housing) | -35.1 dBm | t=293..353 |
| Between steel tests (lid removed) | -47.7 dBm | t=144..179 |

---

### Operational Conclusions

1. **Both materials allow LoRa transmission through the enclosure at close-to-medium range.** Neither material causes a complete blackout at 915 MHz.

2. **Aluminum (~19 dB loss) is more attenuating than the steel lid (~11 dB loss)** in these configurations, but the comparison is not perfectly apples-to-apples. Direct measurement of a fully sealed steel box is needed for a clean comparison.

3. **Steel with lid closed produces packet loss at distance; aluminum does not.** The higher variance of the steel lid-on test suggests the steel enclosure creates less predictable RF behavior than aluminum.

4. **The link is operating near its SF7 decode limit at max tested distance.** Baseline RSSI was -22 to -37 dBm. With material in place at the furthest walk point, RSSI reached -94 to -107 dBm — within 0–7 dB of the SF7/BW125 sensitivity floor. Any additional range, material thickness, or stacking of materials will cause sustained packet loss.

5. **If antenna routing outside the enclosure is viable, it eliminates the attenuation penalty entirely.** Even a short external stub antenna would recover the full 10–19 dB and dramatically extend operational range.

---

### Areas Flagged for Further Investigation

- [ ] **Steel total enclosure attenuation** — the current steel test only isolated lid contribution. Run a test with fully sealed steel box (lid on, all walls) vs no enclosure at the same distance to get a true baseline.
- [ ] **Steel RSSI variance** — why is stdev 25.0 dB for lid-on vs 12.9 dB for lid-off? Possible causes: resonance, orientation sensitivity, multipath inside the box. Reproduce with the box stationary to isolate.
- [ ] **Aluminum at SF12** — at the tested distance, SF7 survived. Would stepping down to SF12 (deeper spreading) recover margin enough to allow a fully sealed aluminum box at longer range? Trade-off: SF12 is ~16x slower.
- [ ] **Orientation sensitivity** — the test walked in a single direction. RSSI may vary significantly with antenna orientation relative to enclosure walls. A stationary test rotating the enclosure would reveal this.
- [ ] **Distance calibration** — the walk distances were not measured. Pairing RSSI data with GPS or measured step distances would allow path loss exponent calculation and range prediction.

---

## Security Notes

- `config.ini` is gitignored. It contains WiFi credentials for the ESPKey AP. Never commit it.
- The ESPKey AP password (`config.ini [wifi] password`) is the WPA2 passphrase for the implant device's access point — not a credential captured from the target access control system.
- The `espkey` system user has no login shell (`/usr/sbin/nologin`) and no home directory. It can only execute the monitor service.
- `/opt/espkey/config.ini` is mode 640, owned by `root:root`. The `espkey` user cannot read it directly — the Python process inherits it as root spawns the service, but the file is not world-readable.
- SSH access to the Pi is via a key pair you generate separately — never commit SSH private keys to this repository.
- Tailscale mutual WireGuard auth is the only remote access path over cellular. There are no exposed ports on the cellular interface.

---

## Diagnostics

### Check the full network stack

```bash
nmcli device status              # interface states and active profiles
ip route show                    # full route table — verify metric ladder
ip addr show wlan0               # confirm 192.168.4.x from ESPKey AP
ping -c 3 192.168.4.1            # ESPKey reachability
```

### Check Tailscale

```bash
tailscale status
tailscale ip -4                  # 100.x.x.x tailnet address
tailscale netcheck               # DERP relay latency, UDP reachability
```

### Check cellular

```bash
ip addr show usb0                # 192.168.225.x from T-Mobile CGNAT
ping -4 -I usb0 -c 4 8.8.8.8    # cellular internet path
nmcli connection show tmobile-rndis
```

### Check the ESPKey service

```bash
systemctl status espkey-monitor
journalctl -u espkey-monitor -f              # live stream
journalctl -u espkey-monitor --since today   # today's captures
```

### Manual ESPKey interaction (from the Pi)

```bash
cd /opt/espkey
source venv/bin/activate

python espkey.py status                      # device info
python espkey.py fetch --credentials-only    # show only captured cards
python espkey.py export --format json        # dump to exports/
```

---

## Future Work & Open Research

This project is a proof of concept, not a finished product. The following threads are active areas for further development and community exploration.

### 1. Environmental Durability — Materials and Thermal Tolerance

Current state: all 3D-printed mounting and concealment parts are printed in **PLA, in white**. White was chosen intentionally during development to make components visible and easy to inspect on the bench. PLA was chosen for its ease of printing.

For field deployment, both choices are wrong:

- **Thermal stability:** PLA has a glass transition temperature of approximately 60°C. A bait box sitting in direct sunlight — on a building exterior, in a parked car, or on a south-facing wall — can easily exceed this. Printed parts may warp, sag, or deform. The fix is to reprint in a thermally stable filament: **PETG** (glass transition ~80°C) or **ASA** (glass transition ~100°C, also UV-resistant). ASA is the better choice for any outdoor deployment.

- **Visual concealment:** White parts are conspicuous inside a dark bait box or against dark surfaces. Production parts should be printed in black or matched to the enclosure color.

A full outdoor field test — sustained sun exposure, temperature cycling — has not been conducted. This is a prerequisite before treating this as a deployable platform rather than a lab proof of concept.

---

### 2. Antenna Exfiltration — Routing LoRa Antenna Outside the Metal Housing

The central finding of the LoRa attenuation tests: **aluminum imposed ~19 dB of additional path loss; steel imposed ~10–11 dB with high variance.** Both materials pushed the link near its SF7/BW125 sensitivity floor at the tested distances.

The key insight from the data: **the attenuation penalty is imposed by the enclosure, not by the radio.** If the antenna element itself exits the housing — even a short stub routed through a small gap or seam — the full attenuation penalty disappears. The radio module stays inside the enclosure (protected, hidden), but the antenna radiates into free space.

In the context of this platform, the REYAX RYLR998 is a compact module that could potentially be integrated inline with the ESPKey implant. The antenna wire could be routed behind the card reader fascia, through the gap between the reader and the wall, or along the wiring raceway — remaining hidden while operating in free space. The ESPKey itself already sits on the Wiegand wiring; an attached LoRa module with an externally routed antenna would not meaningfully increase the implant's footprint in the wiring cavity.

This is the most promising path to making embedded LoRa viable. It requires:
- Hardware integration: RYLR998 (or similar) wired to the ESPKey or its power rail
- Physical antenna routing trial in a representative door frame mockup
- RF testing to confirm the attenuation penalty is eliminated (or substantially reduced) with the antenna outside the frame

---

### 3. LoRa Relay Architecture vs. Cellular — Lessons Learned

The LoRa tests were framed as a binary pass/fail against the cellular solution, but the data tells a more nuanced story.

**What LoRa actually achieved:** Even through a sealed aluminum housing, the link survived at the tested walk distances. The effective range from the implant to a receiving operator was extended from the ESPKey's ~10–15 ft WiFi range to approximately **150–200 ft** — more than enough to retrieve credentials from a parking lot, adjacent floor, or nearby vehicle without ever approaching the door.

**The longer-range question:** True long-range LoRa (hundreds of meters to miles) from inside a metal housing is not viable with current test data — the sensitivity floor is too close. However, the antenna exfiltration path described above changes this calculus entirely. A properly antenna-routed embedded unit could achieve the full theoretical LoRa range.

**A relay architecture:** One concept worth exploring is a two-hop LoRa relay: the ESPKey-embedded LoRa node communicates to a nearby relay (e.g., a second bait box with a LoRa transceiver and a larger antenna), which then relays to the operator at long range or via internet backhaul. This would decouple the constrained-antenna near-field link from the long-range operator link.

**The honest assessment:** This relay architecture ultimately serves the same operational purpose as the currently working cellular bait box solution — it provides internet-accessible remote credential retrieval. The cellular approach is simpler, more reliable, and already deployed. The LoRa relay path adds mechanical complexity and an additional failure point without a clear operational advantage in most engagement scenarios.

The broader lesson: **there are many valid backhaul options** (LoRa relay, LoRa direct, cellular, WiFi bridge, Bluetooth LE, etc.), and the "right" answer depends on the specific engagement environment. The cellular+Tailscale solution is the current working answer. LoRa — especially with antenna exfiltration — remains a compelling avenue for scenarios where cellular is unavailable or undesirable (e.g., no SIM procurement, environments with cellular jammers, or where a cellular device on premises creates more risk than a passive RF emitter).

---

### 4. Credential Spraying — Brute-Forcing User IDs

The ESPKey's `/txid` endpoint transmits arbitrary Wiegand credentials on the D0/D1 bus. The `wiegand.py` module already implements `encode_credential(facility, user, bit_count)` with automatic parity calculation.

The operational implication: once a facility code is known from a captured credential, a script could iterate all possible user IDs within that facility code and replay each one via the ESPKey — effectively brute-forcing the access control system from the implant already on the wiring. This does not require any additional hardware.

Open questions:
- **Rate limiting / lockout:** Many access control panels implement lockout on repeated failed presentations. The safe replay rate is unknown and likely panel-specific.
- **Noise:** Repeated Wiegand traffic may be logged or alerted on by the access control system. This is a high-noise approach.
- **Door unlock confirmation:** The Wiegand protocol is one-way (reader → controller). There is no response on D0/D1 to indicate whether a door unlocked. Confirming a successful spray result requires an out-of-band method (e.g., physical observation, camera feed, or a door position sensor on the target side).

This capability is present in the codebase but has not been tested against a live panel.

---

### 5. Detection Gap — Confirming Door Unlock

The Wiegand protocol carries credential data in one direction only: from the card reader to the access controller. The ESPKey sits on this bus and can both capture and replay, but it cannot read the controller's response — because there is no response on the Wiegand bus. The controller makes an unlock decision internally and actuates the door hardware directly.

This means the operator has no in-band way to confirm whether a replayed credential actually unlocked a door. This is an unsolved problem for this platform and for Wiegand-based implants generally.

Potential approaches worth investigating:
- **Door position sensor** — a secondary sensor (magnetic reed switch, Hall effect) monitoring the door or latch state, reporting back through the same cellular/LoRa channel
- **Audio/vibration** — a microphone or accelerometer detecting the mechanical click of a latch or strike plate
- **Camera integration** — a small camera on the Pi or a separate ESP32-CAM feeding a stream back over Tailscale

None of these have been implemented. This remains an open research area.
