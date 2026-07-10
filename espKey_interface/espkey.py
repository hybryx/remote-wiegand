#!/usr/bin/env python3
"""
espkey.py - CLI interface for the ESPKey Wiegand implant device.

A scraper and interaction tool for the ESPKey access control implant.
Connects to the ESPKey's HTTP interface to fetch captured Wiegand
credentials, monitor for new captures, replay credentials, and manage
the device configuration.

Usage:
    python espkey.py status                         # Device info & connectivity
    python espkey.py fetch                          # One-shot fetch & display log
    python espkey.py fetch --credentials-only       # Show only captured credentials
    python espkey.py monitor                        # Continuous polling for new data
    python espkey.py monitor --interval 3           # Poll every 3 seconds
    python espkey.py replay 0044e517:26             # Replay a credential
    python espkey.py export --format csv            # Export to CSV
    python espkey.py export --format json           # Export to JSON
    python espkey.py config get                     # Show ESPKey configuration
    python espkey.py config set station_ssid MyWiFi # Set a config value

Global options:
    --host HOST         ESPKey IP address (default: 192.168.4.1)
    --port PORT         HTTP port (default: 80)
    --username USER     Basic auth username
    --password PASS     Basic auth password
    --timeout SECS      Request timeout (default: 10)
"""

import argparse
import os
import sys
import time
import json
from datetime import datetime

from config import ESPKeyConfig
from espkey_client import ESPKeyClient
from log_parser import parse_log, filter_credentials, find_new_entries, export_csv, export_json
from wiegand import KNOWN_FORMATS, encode_credential

# Try to import rich for nice terminal output; fall back to plain text
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box
    HAS_RICH = True
except ImportError:
    HAS_RICH = False


# ─── Output Helpers ───────────────────────────────────────────────────

if HAS_RICH:
    console = Console()

    def print_error(msg):
        console.print(f"[bold red]ERROR:[/bold red] {msg}")

    def print_warning(msg):
        console.print(f"[bold yellow]WARNING:[/bold yellow] {msg}")

    def print_success(msg):
        console.print(f"[bold green]OK:[/bold green] {msg}")

    def print_info(msg):
        console.print(f"[dim]{msg}[/dim]")

else:
    def print_error(msg):
        print(f"ERROR: {msg}", file=sys.stderr)

    def print_warning(msg):
        print(f"WARNING: {msg}", file=sys.stderr)

    def print_success(msg):
        print(f"OK: {msg}")

    def print_info(msg):
        print(msg)


def make_client(cfg: ESPKeyConfig) -> ESPKeyClient:
    """Create an ESPKeyClient from config."""
    return ESPKeyClient(
        host=cfg.host,
        port=cfg.port,
        username=cfg.username or None,
        password=cfg.password or None,
        timeout=cfg.timeout,
    )


# ─── Subcommand: status ──────────────────────────────────────────────

def cmd_status(args, cfg: ESPKeyConfig):
    """Show ESPKey device status and connectivity."""
    client = make_client(cfg)

    print_info(f"Connecting to ESPKey at {client.base_url} ...")

    # Version
    ver_resp = client.get_version()
    if not ver_resp.success:
        print_error(f"Cannot reach ESPKey at {client.base_url}")
        if ver_resp.error:
            print_error(ver_resp.error)
        return 1

    ver = ver_resp.json_data or {}

    # Device status
    status_resp = client.get_status()
    status = status_resp.json_data or {}

    # File list
    files_resp = client.list_files()

    if HAS_RICH:
        table = Table(title="ESPKey Device Status", box=box.ROUNDED)
        table.add_column("Property", style="bold")
        table.add_column("Value")

        table.add_row("Address", client.base_url)
        table.add_row("Firmware Version", ver.get("version", "?"))
        table.add_row("Log Name", ver.get("log_name", "?"))
        table.add_row("Chip ID", ver.get("ChipID", "?"))
        table.add_row("Free Heap", f"{status.get('heap', '?')} bytes")
        table.add_row("Analog", str(status.get("analog", "?")))
        table.add_row("GPIO", str(status.get("gpio", "?")))
        table.add_row("Response Time", f"{ver_resp.response_time_ms:.0f}ms")

        if files_resp.success and files_resp.json_data:
            file_list = ", ".join(f["name"] for f in files_resp.json_data)
            table.add_row("Files", file_list)

        console.print(table)
    else:
        print("=== ESPKey Device Status ===")
        print(f"  Address:          {client.base_url}")
        print(f"  Firmware Version: {ver.get('version', '?')}")
        print(f"  Log Name:         {ver.get('log_name', '?')}")
        print(f"  Chip ID:          {ver.get('ChipID', '?')}")
        print(f"  Free Heap:        {status.get('heap', '?')} bytes")
        print(f"  Analog:           {status.get('analog', '?')}")
        print(f"  GPIO:             {status.get('gpio', '?')}")
        print(f"  Response Time:    {ver_resp.response_time_ms:.0f}ms")

        if files_resp.success and files_resp.json_data:
            file_list = ", ".join(f["name"] for f in files_resp.json_data)
            print(f"  Files:            {file_list}")

    return 0


# ─── Subcommand: fetch ───────────────────────────────────────────────

def cmd_fetch(args, cfg: ESPKeyConfig):
    """Fetch and display the ESPKey log."""
    client = make_client(cfg)

    print_info(f"Fetching log from {client.base_url} ...")

    raw_log, esp_now = client.get_log_with_millis()
    if raw_log is None or raw_log.strip() == "":
        resp = client.get_log()
        if not resp.success:
            print_error(f"Failed to fetch log: {resp.error or resp.status_code}")
            return 1
        if resp.text.strip() == "":
            print_warning("Log is empty. No data captured yet.")
            return 0
        raw_log = resp.text

    entries = parse_log(raw_log, esp_now)

    if args.credentials_only:
        entries = filter_credentials(entries)
        if not entries:
            print_warning("No credentials found in log.")
            return 0

    display_entries(entries, title="ESPKey Log")
    return 0


def display_entries(entries, title="Log"):
    """Display log entries in a formatted table."""
    creds = [e for e in entries if e.entry_type == "credential"]
    sys_msgs = [e for e in entries if e.entry_type == "system"]

    if HAS_RICH:
        table = Table(title=title, box=box.SIMPLE_HEAVY)
        table.add_column("#", style="dim", width=4)
        table.add_column("Timestamp", width=20)
        table.add_column("Type", width=6)
        table.add_column("Raw Data", width=18)
        table.add_column("Format", width=12)
        table.add_column("Facility", width=8, justify="right")
        table.add_column("User", width=8, justify="right")
        table.add_column("Parity", width=7, justify="center")

        for i, entry in enumerate(entries, 1):
            if entry.entry_type == "credential":
                c = entry.credential
                parity_str = "[green]PASS[/green]" if c.parity_valid else "[red]FAIL[/red]"
                table.add_row(
                    str(i),
                    entry.timestamp_str,
                    "[cyan]CRED[/cyan]",
                    c.raw,
                    c.format_name or "unknown",
                    str(c.facility) if c.facility is not None else "-",
                    str(c.user) if c.user is not None else "-",
                    parity_str,
                )
            else:
                table.add_row(
                    str(i),
                    entry.timestamp_str,
                    "[dim]SYS[/dim]",
                    entry.raw_text,
                    "", "", "", "",
                )

        console.print(table)
        console.print(
            f"\n[bold]{len(entries)}[/bold] total entries: "
            f"[cyan]{len(creds)}[/cyan] credentials, "
            f"[dim]{len(sys_msgs)}[/dim] system messages"
        )
    else:
        print(f"\n=== {title} ===")
        print(f"{'#':>4}  {'Timestamp':<20}  {'Type':<6}  {'Raw Data':<18}  "
              f"{'Format':<12}  {'Facility':>8}  {'User':>8}  {'Parity':>7}")
        print("-" * 95)

        for i, entry in enumerate(entries, 1):
            if entry.entry_type == "credential":
                c = entry.credential
                parity_str = "PASS" if c.parity_valid else "FAIL"
                print(f"{i:>4}  {entry.timestamp_str:<20}  {'CRED':<6}  {c.raw:<18}  "
                      f"{(c.format_name or 'unknown'):<12}  "
                      f"{(str(c.facility) if c.facility is not None else '-'):>8}  "
                      f"{(str(c.user) if c.user is not None else '-'):>8}  "
                      f"{parity_str:>7}")
            else:
                print(f"{i:>4}  {entry.timestamp_str:<20}  {'SYS':<6}  {entry.raw_text}")

        print(f"\n{len(entries)} total entries: {len(creds)} credentials, "
              f"{len(sys_msgs)} system messages")


# ─── Subcommand: monitor ─────────────────────────────────────────────

def cmd_monitor(args, cfg: ESPKeyConfig):
    """Continuously poll the ESPKey for new credentials."""
    client = make_client(cfg)
    interval = cfg.poll_interval

    if hasattr(args, "interval") and args.interval:
        interval = args.interval

    print_info(f"Monitoring ESPKey at {client.base_url} (poll every {interval}s)")
    print_info("Press Ctrl+C to stop.\n")

    previous_entries = []
    poll_count = 0

    try:
        while True:
            poll_count += 1
            raw_log, esp_now = client.get_log_with_millis()

            if raw_log is None or raw_log.strip() == "":
                resp = client.get_log()
                if not resp.success:
                    print_error(f"Poll #{poll_count}: Connection failed - {resp.error}")
                    time.sleep(interval)
                    continue
                raw_log = resp.text

            current_entries = parse_log(raw_log, esp_now)
            new_entries = find_new_entries(previous_entries, current_entries)

            if new_entries:
                new_creds = [e for e in new_entries if e.entry_type == "credential"]
                new_sys = [e for e in new_entries if e.entry_type == "system"]

                now_str = datetime.now().strftime("%H:%M:%S")

                for entry in new_entries:
                    if entry.entry_type == "credential":
                        c = entry.credential
                        parity = "PASS" if c.parity_valid else "FAIL"

                        if HAS_RICH:
                            fac_str = str(c.facility) if c.facility is not None else "?"
                            usr_str = str(c.user) if c.user is not None else "?"
                            fmt_str = c.format_name or "unknown"
                            parity_color = "green" if c.parity_valid else "red"
                            console.print(
                                f"[bold yellow][{now_str}][/bold yellow] "
                                f"[bold cyan]NEW CREDENTIAL[/bold cyan]  "
                                f"Raw: [bold]{c.raw}[/bold]  "
                                f"Facility: [bold]{fac_str}[/bold]  "
                                f"User: [bold]{usr_str}[/bold]  "
                                f"Format: {fmt_str}  "
                                f"Parity: [{parity_color}]{parity}[/{parity_color}]"
                            )
                        else:
                            fac_str = str(c.facility) if c.facility is not None else "?"
                            usr_str = str(c.user) if c.user is not None else "?"
                            print(f"[{now_str}] NEW CREDENTIAL  "
                                  f"Raw: {c.raw}  Facility: {fac_str}  "
                                  f"User: {usr_str}  Parity: {parity}")
                    else:
                        if HAS_RICH:
                            console.print(
                                f"[dim][{now_str}] SYS: {entry.raw_text}[/dim]"
                            )
                        else:
                            print(f"[{now_str}] SYS: {entry.raw_text}")

                previous_entries = current_entries
            else:
                if poll_count == 1:
                    # First poll - show existing count
                    creds = filter_credentials(current_entries)
                    print_info(f"Initial state: {len(current_entries)} entries "
                               f"({len(creds)} credentials). Watching for new data...")
                    previous_entries = current_entries

            time.sleep(interval)

    except KeyboardInterrupt:
        print_info("\nMonitoring stopped.")
        creds = filter_credentials(previous_entries)
        print_info(f"Final state: {len(previous_entries)} total entries, "
                   f"{len(creds)} credentials.")
        return 0

    return 0


# ─── Subcommand: replay ──────────────────────────────────────────────

def cmd_replay(args, cfg: ESPKeyConfig):
    """Replay a Wiegand credential via the ESPKey."""
    client = make_client(cfg)
    credential = args.credential

    # Validate format
    if ":" not in credential:
        print_error(f"Invalid credential format: {credential!r}")
        print_error("Expected format: HEX:BITS (e.g., 0044e517:26)")
        return 1

    parts = credential.split(":")
    if len(parts) != 2:
        print_error(f"Invalid credential format: {credential!r}")
        return 1

    hex_val, bits_str = parts
    try:
        int(hex_val, 16)
        bit_count = int(bits_str)
    except ValueError:
        print_error(f"Invalid credential: hex={hex_val!r}, bits={bits_str!r}")
        return 1

    # Confirm before sending
    print_warning(f"About to transmit credential: {credential}")
    print_warning(f"  Hex:  {hex_val}")
    print_warning(f"  Bits: {bit_count}")

    fmt_info = KNOWN_FORMATS.get(bit_count)
    if fmt_info:
        print_info(f"  Format: {fmt_info['name']}")

    if not args.force:
        try:
            answer = input("\nProceed? [y/N] ").strip().lower()
            if answer != "y":
                print_info("Cancelled.")
                return 0
        except (EOFError, KeyboardInterrupt):
            print_info("\nCancelled.")
            return 0

    print_info(f"Transmitting {credential} ...")
    resp = client.transmit_raw(credential)

    if resp.success:
        print_success(f"Credential transmitted ({resp.response_time_ms:.0f}ms)")
        return 0
    else:
        print_error(f"Transmit failed: {resp.error or resp.status_code}")
        return 1


# ─── Subcommand: export ──────────────────────────────────────────────

def cmd_export(args, cfg: ESPKeyConfig):
    """Export captured credentials to CSV or JSON."""
    client = make_client(cfg)

    print_info(f"Fetching log from {client.base_url} ...")

    raw_log, esp_now = client.get_log_with_millis()
    if raw_log is None or raw_log.strip() == "":
        resp = client.get_log()
        if not resp.success:
            print_error(f"Failed to fetch log: {resp.error or resp.status_code}")
            return 1
        raw_log = resp.text

    entries = parse_log(raw_log, esp_now)
    creds = filter_credentials(entries)

    if not entries:
        print_warning("Log is empty. Nothing to export.")
        return 0

    # Create export directory
    export_dir = cfg.export_dir
    os.makedirs(export_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    creds_only = not args.all_entries

    fmt = args.format.lower()
    if fmt == "csv":
        filename = f"espkey_{'creds' if creds_only else 'full'}_{timestamp}.csv"
        filepath = os.path.join(export_dir, filename)
        export_csv(entries, filepath, credentials_only=creds_only)
    elif fmt == "json":
        filename = f"espkey_{'creds' if creds_only else 'full'}_{timestamp}.json"
        filepath = os.path.join(export_dir, filename)
        export_json(entries, filepath, credentials_only=creds_only)
    else:
        print_error(f"Unsupported format: {fmt} (use csv or json)")
        return 1

    what = "credentials" if creds_only else "entries"
    count = len(creds) if creds_only else len(entries)
    print_success(f"Exported {count} {what} to {filepath}")
    return 0


# ─── Subcommand: config ──────────────────────────────────────────────

def cmd_config(args, cfg: ESPKeyConfig):
    """Get or set ESPKey device configuration."""
    client = make_client(cfg)

    if args.config_action == "get":
        print_info(f"Fetching config from {client.base_url} ...")
        resp = client.get_config()

        if not resp.success:
            print_error(f"Failed to fetch config: {resp.error or resp.status_code}")
            return 1

        config_data = resp.json_data
        if config_data is None:
            # config.json might be served as text, try parsing
            try:
                config_data = json.loads(resp.text)
            except (json.JSONDecodeError, ValueError):
                print_error("Failed to parse config response")
                return 1

        if HAS_RICH:
            table = Table(title="ESPKey Configuration", box=box.ROUNDED)
            table.add_column("Key", style="bold")
            table.add_column("Value")

            for key, value in sorted(config_data.items()):
                # Mask passwords in display
                if "psk" in key or "password" in key:
                    display_val = "****" if value else "(empty)"
                else:
                    display_val = str(value)
                table.add_row(key, display_val)

            console.print(table)
        else:
            print("=== ESPKey Configuration ===")
            for key, value in sorted(config_data.items()):
                if "psk" in key or "password" in key:
                    display_val = "****" if value else "(empty)"
                else:
                    display_val = str(value)
                print(f"  {key}: {display_val}")

    elif args.config_action == "set":
        if not args.key or not args.value:
            print_error("Usage: espkey.py config set <key> <value>")
            return 1

        # First fetch current config
        resp = client.get_config()
        if not resp.success:
            print_error(f"Failed to fetch current config: {resp.error or resp.status_code}")
            return 1

        config_data = resp.json_data
        if config_data is None:
            try:
                config_data = json.loads(resp.text)
            except (json.JSONDecodeError, ValueError):
                print_error("Failed to parse config response")
                return 1

        key = args.key
        value = args.value

        if key not in config_data:
            print_warning(f"Key {key!r} does not exist in current config. Adding it.")

        old_value = config_data.get(key, "(not set)")
        config_data[key] = value

        print_info(f"Setting {key}: {old_value!r} -> {value!r}")

        set_resp = client.set_config(config_data)
        if set_resp.success:
            print_success(f"Config updated. Restart the ESPKey for changes to take effect.")
            print_info("Run: python espkey.py --host <ip> restart")
        else:
            print_error(f"Failed to write config: {set_resp.error or set_resp.status_code}")
            return 1

    return 0


# ─── Subcommand: restart ─────────────────────────────────────────────

def cmd_restart(args, cfg: ESPKeyConfig):
    """Restart the ESPKey device."""
    client = make_client(cfg)

    if not args.force:
        print_warning(f"About to restart ESPKey at {client.base_url}")
        try:
            answer = input("Proceed? [y/N] ").strip().lower()
            if answer != "y":
                print_info("Cancelled.")
                return 0
        except (EOFError, KeyboardInterrupt):
            print_info("\nCancelled.")
            return 0

    print_info("Restarting ESPKey ...")
    resp = client.restart()
    if resp.success:
        print_success("Restart command sent.")
    else:
        print_error(f"Restart failed: {resp.error or resp.status_code}")
        return 1

    return 0


# ─── Subcommand: debug ───────────────────────────────────────────────

def cmd_debug(args, cfg: ESPKeyConfig):
    """Dump raw HTTP responses from all ESPKey endpoints for debugging."""
    client = make_client(cfg)

    endpoints = [
        ("GET /version", lambda: client.get_version()),
        ("GET /all", lambda: client.get_status()),
        ("GET /config.json", lambda: client.get_config()),
        ("GET /list?dir=/", lambda: client.list_files()),
        ("GET /log.txt", lambda: client.get_log()),
    ]

    for name, fetch_fn in endpoints:
        print(f"\n{'='*60}")
        print(f"  {name}")
        print(f"{'='*60}")

        resp = fetch_fn()
        print(f"  Status:        {resp.status_code}")
        print(f"  Response Time: {resp.response_time_ms:.0f}ms")

        if resp.error:
            print(f"  Error:         {resp.error}")
            continue

        if resp.headers:
            print(f"  Content-Type:  {resp.headers.get('Content-Type', '?')}")
            if "Now" in resp.headers:
                print(f"  Now (millis):  {resp.headers['Now']}")

        print(f"  --- Raw Body ({len(resp.text)} bytes) ---")
        # Truncate very long responses
        body = resp.text
        if len(body) > 2000:
            print(body[:2000])
            print(f"  ... (truncated, {len(body)} bytes total)")
        else:
            print(body)

        if resp.json_data is not None:
            print(f"  --- Parsed JSON ---")
            print(f"  {json.dumps(resp.json_data, indent=2)}")

    return 0


# ─── Argument Parser ─────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="espkey",
        description="ESPKey Interface - Wiegand credential scraper and device management tool",
        epilog="Source: https://github.com/octosavvi/ESPKey",
    )

    # Global options
    parser.add_argument("--host", "-H", default=None,
                        help="ESPKey IP address (default: 192.168.4.1)")
    parser.add_argument("--port", "-P", type=int, default=None,
                        help="HTTP port (default: 80)")
    parser.add_argument("--username", "-u", default=None,
                        help="Basic auth username")
    parser.add_argument("--password", "-p", default=None,
                        help="Basic auth password")
    parser.add_argument("--timeout", "-t", type=float, default=None,
                        help="Request timeout in seconds (default: 10)")
    parser.add_argument("--debug", "-d", action="store_true",
                        help="Show raw HTTP responses for debugging")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # status
    sub_status = subparsers.add_parser("status", help="Show device status and connectivity")
    sub_status.set_defaults(func=cmd_status)

    # fetch
    sub_fetch = subparsers.add_parser("fetch", help="Fetch and display the credential log")
    sub_fetch.add_argument("--credentials-only", "-c", action="store_true",
                           help="Show only credentials, hide system messages")
    sub_fetch.set_defaults(func=cmd_fetch)

    # monitor
    sub_monitor = subparsers.add_parser("monitor", help="Continuously poll for new credentials")
    sub_monitor.add_argument("--interval", "-i", type=float, default=None,
                             help="Poll interval in seconds (default: 5)")
    sub_monitor.set_defaults(func=cmd_monitor)

    # replay
    sub_replay = subparsers.add_parser("replay", help="Replay a Wiegand credential")
    sub_replay.add_argument("credential",
                            help="Credential to replay (format: HEX:BITS, e.g., 0044e517:26)")
    sub_replay.add_argument("--force", "-f", action="store_true",
                            help="Skip confirmation prompt")
    sub_replay.set_defaults(func=cmd_replay)

    # export
    sub_export = subparsers.add_parser("export", help="Export credentials to CSV or JSON")
    sub_export.add_argument("--format", "-f", choices=["csv", "json"], default="csv",
                            help="Export format (default: csv)")
    sub_export.add_argument("--all-entries", "-a", action="store_true",
                            help="Export all log entries, not just credentials")
    sub_export.set_defaults(func=cmd_export)

    # config
    sub_config = subparsers.add_parser("config", help="Get or set ESPKey device configuration")
    sub_config.add_argument("config_action", choices=["get", "set"],
                            help="Get or set config values")
    sub_config.add_argument("key", nargs="?", default=None,
                            help="Config key to set")
    sub_config.add_argument("value", nargs="?", default=None,
                            help="Value to set")
    sub_config.set_defaults(func=cmd_config)

    # restart
    sub_restart = subparsers.add_parser("restart", help="Restart the ESPKey device")
    sub_restart.add_argument("--force", "-f", action="store_true",
                             help="Skip confirmation prompt")
    sub_restart.set_defaults(func=cmd_restart)

    # debug
    sub_debug = subparsers.add_parser("debug", help="Dump raw HTTP responses from all endpoints")
    sub_debug.set_defaults(func=cmd_debug)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    cfg = ESPKeyConfig.from_args(args)

    # If --debug is set, force the debug subcommand behavior for non-debug commands
    # by printing raw responses alongside normal output
    if hasattr(args, 'debug') and args.debug and args.command != 'debug':
        print_info("[DEBUG MODE] Raw responses will be shown after normal output.")

    return args.func(args, cfg)


if __name__ == "__main__":
    sys.exit(main() or 0)
