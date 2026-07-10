#!/usr/bin/env python3
"""
log_receiver.py — LoRa signal attenuation test logger.

Reads CSV lines from a LoRa RX board (Heltec or RYLR998) over serial,
adds wall-clock timestamps, and writes a CSV file for post-test analysis.

CSV line format from firmware:
    CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths_db>

Output CSV columns:
    wall_time, board_ms, t_elapsed_sec, pkt_seq, rssi_dbm, snr_db

Usage:
    python log_receiver.py                        # prompts for port
    python log_receiver.py --port /dev/cu.xxx
    python log_receiver.py --port COM4
    python log_receiver.py --port COM4 --baud 115200 --out my_run.csv

Dependencies:
    pip install pyserial
"""

import argparse
import csv
import os
import sys
import time
from datetime import datetime

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    print("ERROR: pyserial not installed.")
    print("  Run:  pip install pyserial")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_BAUD     = 115200
WEAK_RSSI_DBM    = -85   # threshold for *** WEAK marker in terminal output
CSV_PREFIX       = "CSV,"
COMMENT_PREFIX   = "#"


# ---------------------------------------------------------------------------
# Port selection
# ---------------------------------------------------------------------------
def list_ports():
    ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
    return ports


def prompt_port_selection():
    ports = list_ports()
    if not ports:
        print("ERROR: No serial ports found. Is the board plugged in?")
        sys.exit(1)

    print("\nAvailable serial ports:")
    for i, p in enumerate(ports):
        desc = p.description if p.description != "n/a" else ""
        print(f"  [{i}] {p.device}  {desc}")

    while True:
        raw = input("\nSelect port number: ").strip()
        try:
            idx = int(raw)
            if 0 <= idx < len(ports):
                return ports[idx].device
        except ValueError:
            pass
        print(f"  Enter a number between 0 and {len(ports) - 1}")


# ---------------------------------------------------------------------------
# CSV output filename
# ---------------------------------------------------------------------------
def make_output_path(out_arg):
    if out_arg:
        return out_arg
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"lora_log_{ts}.csv"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
def parse_csv_line(line):
    """
    Parse a CSV line from firmware.
    Returns (board_ms, pkt_seq, rssi_dbm, snr_db) or None on error.

    Firmware emits:  CSV,<board_ms>,<pkt_seq>,<rssi_dbm>,<snr_hundredths>
    snr_db = snr_hundredths / 100.0
    """
    parts = line.strip().split(",")
    if len(parts) != 5 or parts[0] != "CSV":
        return None
    try:
        board_ms      = int(parts[1])
        pkt_seq       = int(parts[2])
        rssi_dbm      = int(parts[3])
        snr_hundredths = int(parts[4])
        snr_db        = snr_hundredths / 100.0
        return board_ms, pkt_seq, rssi_dbm, snr_db
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def fmt_snr(snr_db):
    sign = "+" if snr_db >= 0 else ""
    return f"{sign}{snr_db:.2f} dB"


def fmt_elapsed(seconds):
    m, s = divmod(int(seconds), 60)
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def run(port, baud, out_path):
    print(f"\nOpening {port} at {baud} baud...")
    try:
        ser = serial.Serial(port, baud, timeout=1)
    except serial.SerialException as e:
        print(f"ERROR: Could not open port: {e}")
        sys.exit(1)

    print(f"Waiting for first packet from RX board...")
    print(f"Output file: {out_path}")
    print(f"Press Ctrl+C to end session.\n")

    # State
    first_pkt_seq     = None
    last_pkt_seq      = None
    session_start_wall = None
    packets_received  = 0
    rssi_values       = []

    fieldnames = ["wall_time", "board_ms", "t_elapsed_sec", "pkt_seq", "rssi_dbm", "snr_db"]

    with open(out_path, "w", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        csvfile.flush()

        try:
            while True:
                raw = ser.readline()
                if not raw:
                    continue

                try:
                    line = raw.decode("utf-8", errors="replace").strip()
                except Exception:
                    continue

                if not line:
                    continue

                # Pass-through debug/boot lines from firmware
                if line.startswith(COMMENT_PREFIX):
                    print(f"  {line}")
                    continue

                # Parse CSV data line
                if not line.startswith(CSV_PREFIX):
                    # Unknown line — print for visibility
                    print(f"  [raw] {line}")
                    continue

                parsed = parse_csv_line(line)
                if parsed is None:
                    print(f"  [parse error] {line}")
                    continue

                board_ms, pkt_seq, rssi_dbm, snr_db = parsed
                wall_now = datetime.now()
                wall_str = wall_now.strftime("%H:%M:%S.%f")[:-3]  # trim to ms

                # First packet — establish sync reference
                if first_pkt_seq is None:
                    first_pkt_seq      = pkt_seq
                    session_start_wall = wall_now
                    print(f"[SYNC] First packet PKT:{pkt_seq} at {wall_str} wall time — T+0")
                    print(f"       Packet sequence number = seconds since TX power-on\n")

                # Elapsed time in seconds from TX power-on (sequence-number based)
                t_elapsed_sec = pkt_seq - first_pkt_seq

                # Detect dropped packets
                if last_pkt_seq is not None and pkt_seq > last_pkt_seq + 1:
                    dropped = pkt_seq - last_pkt_seq - 1
                    drop_range = (
                        f"PKT:{last_pkt_seq + 1}"
                        if dropped == 1
                        else f"PKT:{last_pkt_seq + 1}..PKT:{pkt_seq - 1}"
                    )
                    print(
                        f"[{wall_str}] T+{fmt_elapsed(t_elapsed_sec):>6}  "
                        f"--- DROPPED {dropped} packet{'s' if dropped > 1 else ''} "
                        f"({drop_range})"
                    )

                last_pkt_seq = pkt_seq
                packets_received += 1
                rssi_values.append(rssi_dbm)

                # Weak signal marker
                weak = "  *** WEAK" if rssi_dbm < WEAK_RSSI_DBM else ""

                print(
                    f"[{wall_str}] T+{fmt_elapsed(t_elapsed_sec):>6}  "
                    f"PKT:{pkt_seq:<6}  "
                    f"RSSI: {rssi_dbm:4d} dBm  "
                    f"SNR: {fmt_snr(snr_db)}"
                    f"{weak}"
                )

                # Write CSV row
                writer.writerow({
                    "wall_time":     wall_str,
                    "board_ms":      board_ms,
                    "t_elapsed_sec": t_elapsed_sec,
                    "pkt_seq":       pkt_seq,
                    "rssi_dbm":      rssi_dbm,
                    "snr_db":        f"{snr_db:.2f}",
                })
                csvfile.flush()

        except KeyboardInterrupt:
            pass
        finally:
            ser.close()

    # End-of-session summary
    print("\n" + "─" * 60)
    print("Session ended.")

    if packets_received == 0:
        print("No packets were received.")
    else:
        duration_s = (datetime.now() - session_start_wall).total_seconds() if session_start_wall else 0
        expected   = (last_pkt_seq - first_pkt_seq + 1) if first_pkt_seq is not None else 0
        loss_count = expected - packets_received
        loss_pct   = (loss_count / expected * 100) if expected > 0 else 0.0

        print(f"Duration:        {fmt_elapsed(duration_s)}")
        print(f"Packets:         {packets_received}/{expected} received  ({100 - loss_pct:.1f}% delivery)")
        if loss_count > 0:
            print(f"Dropped:         {loss_count} ({loss_pct:.1f}%)")
        print(f"RSSI min/avg/max: {min(rssi_values)} / {sum(rssi_values)//len(rssi_values)} / {max(rssi_values)} dBm")
        print(f"Output:          {os.path.abspath(out_path)}")

    print("─" * 60)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="LoRa RX board CSV logger — records RSSI/SNR/packet-loss data."
    )
    parser.add_argument(
        "--port", "-p",
        help="Serial port (e.g. COM4 or /dev/cu.usbserial-xxxxx). "
             "Omit to select interactively.",
    )
    parser.add_argument(
        "--baud", "-b",
        type=int,
        default=DEFAULT_BAUD,
        help=f"Baud rate (default: {DEFAULT_BAUD})",
    )
    parser.add_argument(
        "--out", "-o",
        help="Output CSV file path (default: lora_log_YYYYMMDD_HHMMSS.csv)",
    )
    args = parser.parse_args()

    port = args.port if args.port else prompt_port_selection()
    out_path = make_output_path(args.out)

    run(port, args.baud, out_path)


if __name__ == "__main__":
    main()
