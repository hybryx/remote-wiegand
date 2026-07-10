# Raspberry Pi 4 — Cellular Remote Access via SIM7600X + Tailscale

## Project Overview

This project documents the setup of a Raspberry Pi 4 as a remotely accessible field device using a SIM7600X 4G HAT for cellular connectivity and Tailscale for secure remote access.

**Use case:** The Pi is deployed at a client site where it connects to a local WiFi network to collect data. Cellular provides an always-on out-of-band management channel — the device is reachable via SSH over Tailscale regardless of whether WiFi is up or what network the operator is on.

---

## Hardware

| Component | Details |
|---|---|
| SBC | Raspberry Pi 4 |
| Cellular HAT | Waveshare SIM7600X 4G HAT (B) |
| Modem chip | SIMCOM SIM7600G-H |
| SIM card | T-Mobile prepaid data-only |
| ICCID | `<your SIM ICCID>` |
| IMEI | `<your modem IMEI>` |

### SIM Details

- Carrier: T-Mobile USA (MCC/MNC: 310-260)
- Plan: Prepaid data-only (no voice, no SMS)
- APN: `fast.t-mobile.com` (auto-provisioned by carrier)
- IP type: IPv4 (CGNAT `192.168.225.x`) + IPv6 in RNDIS mode

### USB Mode

The modem is configured in **RNDIS mode (USB PID 9011)**. This makes the modem appear as a standard USB Ethernet adapter (`usb0`) rather than a QMI/MBIM device. This setting persists in modem firmware across reboots.

To verify:
```bash
lsusb | grep 1e0e
# Expected: ID 1e0e:9011 Qualcomm / Option SimTech, Incorporated
```

---

## Software Stack

| Component | Version | Role |
|---|---|---|
| OS | Debian GNU/Linux 13 (Trixie) | Base OS |
| Kernel | 6.18.34+rpt-rpi-v8 | aarch64 |
| NetworkManager | 1.52.1 | Connection management |
| Tailscale | 1.98.8 | Secure remote access tunnel |

Note: ModemManager is **masked** (`systemctl mask ModemManager`). It is not needed in RNDIS mode.

---

## Architecture

```
[Internet]
    |
    |--- T-Mobile LTE (IPv4 CGNAT + IPv6) --- [SIM7600G-H RNDIS] --- USB --- [Raspberry Pi 4]
    |                                                  usb0                        |
    |--- WiFi (production primary) --------------------------------------------- |
    |                                                                              |
    |--- Wired LAN (dev/bench) ------------------------------------------------- |
    |                                                                              |
    +--- Tailscale DERP relay -------------------------------------------------- |
                                                                                   |
                                                          [Operator laptop, tailnet]
```

**Connectivity priority (route metrics — lower = preferred):**

| Interface | Role | Metric |
|---|---|---|
| eth0 | Dev/bench (wired LAN) | 100 |
| wlan0 | Production primary (client WiFi) | 200 |
| usb0 | Cellular fallback (always-on) | 700 |

Tailscale's WireGuard tunnel rides over whichever interface currently holds the best default route. When all higher-priority interfaces are down, traffic automatically shifts to cellular. No intervention needed.

**Why Tailscale over raw cellular SSH?**

T-Mobile's cellular network uses Carrier-Grade NAT (CGNAT). The Pi gets a private IPv4 address (`192.168.225.x`) with no reachable public address. Port forwarding is impossible. Tailscale punches through CGNAT using its DERP relay infrastructure, gives the Pi a stable `100.x.x.x` tailnet address, and authenticates both ends with WireGuard mutual auth. The Pi is reachable from anywhere on the tailnet with a simple `ssh <your-username>@<your-device-hostname>` — no IP address needed, no exposed ports.

---

## Setup Steps

### Prerequisites

- Raspberry Pi 4 running Debian 13 (Trixie)
- SIM7600X HAT physically installed and Pi booted with it attached
- Active internet connection for package installation (eth0 or WiFi)
- Existing Tailscale account

---

### Step 1 — Switch modem to RNDIS mode

The modem ships in QMI/MBIM mode (USB PID 9001). Switch it to RNDIS mode (PID 9011) so Linux sees it as a standard USB Ethernet adapter. This setting is stored in the modem firmware and survives reboots.

```bash
# Stop ModemManager if running (it holds ttyUSB2 otherwise)
sudo systemctl stop ModemManager

# Send mode switch command
python3 -c "
import serial, time
s = serial.Serial('/dev/ttyUSB2', 115200, timeout=3)
time.sleep(0.5)
s.write(b'AT+CUSBPIDSWITCH=9011,1,1\r\n')
time.sleep(3)
print(s.read(200).decode(errors='replace'))
s.close()
"
```

Expected response: `OK` followed by the modem rebooting.

Wait ~15 seconds, then verify:

```bash
lsusb | grep 1e0e
# Expected: ID 1e0e:9011
ls /dev/usb*
# Expected: /dev/usb0 or similar; also check:
ip link show usb0
```

---

### Step 2 — Mask ModemManager

ModemManager is not needed in RNDIS mode. Mask it so it never starts:

```bash
sudo systemctl disable ModemManager
sudo systemctl mask ModemManager
```

---

### Step 3 — Create cellular connection in NetworkManager

```bash
sudo nmcli connection add \
  type ethernet \
  ifname usb0 \
  con-name "tmobile-rndis" \
  connection.autoconnect yes \
  connection.autoconnect-priority 10 \
  ipv4.method auto \
  ipv4.route-metric 700 \
  ipv4.may-fail yes \
  ipv6.method auto \
  ipv6.route-metric 700 \
  ipv6.may-fail no
```

**Key parameters:**

| Parameter | Value | Reason |
|---|---|---|
| `type ethernet` | Standard ethernet | RNDIS modem appears as USB Ethernet |
| `ifname usb0` | Bound to usb0 | Only activates on the cellular interface |
| `autoconnect yes` | Always-on | NM connects automatically at boot and after re-enumeration |
| `autoconnect-priority 10` | Higher than default (0) | Wins over any catch-all ethernet profiles |
| `ipv4.route-metric 700` | High metric = low priority | Cellular is fallback only |
| `ipv6.route-metric 700` | Same for IPv6 | |
| `ipv4.may-fail yes` | IPv4 optional | Works even if carrier only provides IPv6 |
| `ipv6.may-fail no` | IPv6 required | Must have IPv6 for connection to succeed |

---

### Step 4 — Bind eth0's NM profile to its MAC address

Debian/netplan generates a catch-all ethernet profile (`netplan-eth0`) with no interface binding. Without fixing this, it may claim `usb0` at boot instead of eth0. Bind it to eth0's MAC address.

Find eth0's MAC:
```bash
ip link show eth0 | grep ether
# e.g.: aa:bb:cc:dd:ee:ff
```

Edit `/etc/netplan/90-NM-<uuid>.yaml` (the file whose uuid matches the `netplan-eth0` connection):
```bash
sudo nmcli connection show netplan-eth0 | grep uuid
# note the UUID, then:
sudo nano /etc/netplan/90-NM-<uuid>.yaml
```

Change `match: {}` to:
```yaml
      match:
        macaddress: aa:bb:cc:dd:ee:ff   # replace with your eth0 MAC
```

Apply:
```bash
sudo chmod 600 /etc/netplan/90-NM-<uuid>.yaml
sudo netplan apply
```

Verify the NM profile now has the MAC binding:
```bash
nmcli connection show netplan-eth0 | grep mac-address
# Expected: 802-3-ethernet.mac-address: AA:BB:CC:DD:EE:FF
```

---

### Step 5 — Configure WiFi route metric

```bash
sudo nmcli connection modify "netplan-wlan0-<SSID>" \
  ipv4.route-metric 200 \
  ipv6.route-metric 200
```

**Route priority ladder:**

```
eth0   metric 100  (wired LAN — bench/dev use)
wlan0  metric 200  (production primary — client WiFi)
usb0   metric 700  (cellular fallback — always-on remote access)
```

---

### Step 6 — Install and configure Tailscale

```bash
curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo tailscale up --qr
```

The `--qr` flag prints a QR code and URL for authentication. Visit the URL in a browser and authorize the device against your existing tailnet account. `tailscaled.service` is automatically enabled for boot by the installer.

**Verify:**
```bash
tailscale status           # shows tailnet peers and own IP
tailscale ip -4            # 100.x.x.x address
tailscale netcheck         # UDP/IPv4/IPv6 connectivity, DERP relay latency
```

**Tailscale addresses for this device:**
- IPv4 tailnet: `100.x.x.x` (assigned by Tailscale on authentication)
- IPv6 tailnet: `fd7a:...` (assigned by Tailscale on authentication)
- Hostname on tailnet: `<your-device-hostname>` (set in Tailscale admin console)

From any device on the tailnet:
```bash
ssh <your-username>@<your-device-hostname>
# or
ssh <your-username>@<tailscale-ipv4>
```

---

## Boot Sequence (nominal)

On a clean boot, the expected sequence is:

```
+2s    kernel: usb0 registers (RNDIS, PID 9011) — single event, no churn
+3s    NetworkManager: usb0 appears, activates tmobile-rndis
       DHCP lease obtained on usb0
       IPv4 + IPv6 addresses assigned at metric 700
+Xs    tailscaled connects to DERP relay
       Pi reachable at <tailscale-ipv4> from tailnet
```

Total time from power-on to cellular+Tailscale ready: **under 30 seconds**.

There is no USB re-enumeration churn in RNDIS mode. The modem registers as a stable USB Ethernet device immediately and stays up.

---

## Known Issues

### 1. systemd-resolved / resolv.conf warning in Tailscale logs

**Status:** Not a problem.

Tailscale logs `health(warnable=resolv-conf-overwritten)` because it writes directly to `/etc/resolv.conf` (setting it to `100.100.100.100` for MagicDNS) and detects that NM has also written to it. Since `systemd-resolved` is not running on this system, direct `/etc/resolv.conf` management is the correct approach. DNS resolution works correctly.

### 2. netplan permissions warning at boot

**Status:** Cosmetic only, not a functional issue.

Netplan logs a warning about `/lib/netplan/00-network-manager-all.yaml` having overly open permissions. This is a system-provided file that we do not manage. It has no effect on behavior.

---

## Useful Diagnostics

### Check cellular interface
```bash
nmcli device status
ip addr show usb0
ip route show dev usb0
ping -4 -I usb0 -c 4 8.8.8.8
ping -6 -I usb0 -c 4 2606:4700:4700::1111
```

### Check route priority ladder
```bash
ip route show          # IPv4 defaults — eth0@100 should win over usb0@700
ip -6 route show       # IPv6 defaults — same
```

### Check Tailscale
```bash
tailscale status
tailscale netcheck
journalctl -u tailscaled --since "5 minutes ago"
```

### Manual cellular reconnect (if needed)
```bash
sudo nmcli connection down tmobile-rndis
sudo nmcli connection up tmobile-rndis
```

### Check modem USB mode
```bash
lsusb | grep 1e0e
# 9011 = RNDIS (current/correct)
# 9001 = QMI/MBIM (old mode — do not use)
```

### AT commands (diagnostic only — MM not running)
```bash
# ttyUSB2 is still available for AT commands even in RNDIS mode
python3 -c "
import serial, time
s = serial.Serial('/dev/ttyUSB2', 115200, timeout=3)
for cmd in ['ATI', 'AT+CSQ', 'AT+CREG?', 'AT+CEREG?', 'AT+COPS?', 'AT+CUSBPIDSWITCH?']:
    s.write((cmd + '\r\n').encode())
    time.sleep(1.5)
    print(cmd, s.read(200).decode(errors='replace').strip())
s.close()
"
```

---

## File Inventory

| Path | Purpose |
|---|---|
| `/etc/netplan/90-NM-75a1216a-*.yaml` | Netplan config binding eth0 to its MAC — prevents it claiming usb0 |

**Removed from original setup (no longer needed):**

| Path | Reason removed |
|---|---|
| `/usr/local/bin/cellular-wait.sh` | Not needed — RNDIS autoconnects cleanly |
| `/etc/systemd/system/cellular-wait.service` | Not needed — RNDIS autoconnects cleanly |
| `/etc/systemd/system/ModemManager.service.d/udev-wait.conf` | Not needed — MM is masked |

---

## Why RNDIS Instead of QMI/ModemManager

The original setup used QMI mode (PID 9001) with ModemManager managing the modem lifecycle. This required significant custom infrastructure:

- A `cellular-wait.sh` stabilization script that polled ModemManager state before activating the NM connection, to avoid races during the modem's 3-5 minute USB re-enumeration churn at boot
- A systemd service to run that script at boot
- A ModemManager drop-in to delay MM startup until udev settled
- `autoconnect=no` on the cellular NM profile to prevent NM racing with the hardware

The root cause of all of this was the SIM7600G-H performing 5-6 USB re-enumeration cycles over ~2 minutes during firmware initialization in QMI mode. Even with the stabilization script, the timing was fragile: the script would declare stability during the 5th of 6 re-enumeration cycles, NM would activate the connection, and the 6th re-enumeration (arriving ~20 seconds later) would tear it down with no recovery path, since the oneshot service had already exited.

**In RNDIS mode, none of this exists.** The modem firmware initialization still happens, but the USB device presents as a stable Ethernet adapter from the first enumeration. A single `New USB device found` event at boot+2s, no churn, NM attaches and gets a DHCP lease within seconds.

RNDIS mode is what Waveshare's own Linux documentation recommends for Raspberry Pi data connectivity.

---

## References

- [Waveshare SIM7600E-H Wiki](https://www.waveshare.com/wiki/SIM7600E-H_4G_HAT)
- [Waveshare RNDIS Dial-Up Guide](https://www.waveshare.com/wiki/Raspberry_Pi_RNDIS_dial-up_Internet_access)
- [NetworkManager GSM connection properties](https://networkmanager.dev/docs/api/latest/settings-gsm.html)
- [Tailscale on Linux](https://tailscale.com/kb/1031/install-linux)
- [SIM7600 Series AT Command Manual](https://www.simcom.com/product/SIM7600G-H.html)
