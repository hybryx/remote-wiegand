"""
log_parser.py - Parse ESPKey log.txt into structured entries.

The ESPKey log format is:
    <millis_since_boot> <data>\r\n

Where <data> is either:
    - A Wiegand credential: "hex_value:bit_count" (e.g., "0044e517:26")
    - A system message: free-form text (e.g., "Starting up!", "Aux changed to 0")

The HTTP response includes a "Now" header containing the current millis() value
on the ESP, which allows us to compute approximate wall-clock timestamps.
"""

import csv
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import Optional

from wiegand import WiegandCredential, parse_credential, is_credential


@dataclass
class LogEntry:
    """A single parsed line from the ESPKey log."""

    millis: int                                    # millis_since_boot from the log line
    timestamp: Optional[datetime] = None           # Computed wall-clock time (approximate)
    raw_text: str = ""                             # The data portion of the line
    entry_type: str = "system"                     # "credential" or "system"
    credential: Optional[WiegandCredential] = None # Parsed credential (if entry_type == "credential")

    @property
    def timestamp_str(self) -> str:
        if self.timestamp:
            return self.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        return f"boot+{self.millis}ms"


def parse_log(raw_log: str, esp_now_millis: Optional[int] = None) -> list:
    """Parse raw log.txt content into a list of LogEntry objects.

    Args:
        raw_log: The raw text content of /log.txt from the ESPKey.
        esp_now_millis: The value from the "Now" HTTP header, representing
                        the ESPKey's current millis() at time of response.
                        Used to compute approximate wall-clock timestamps.

    Returns:
        List of LogEntry objects, in order of appearance.
    """
    entries = []

    # Compute the approximate boot time if we have the Now header
    boot_time = None
    if esp_now_millis is not None:
        now = datetime.now()
        boot_time = now - timedelta(milliseconds=esp_now_millis)

    lines = raw_log.strip().split("\r\n")
    if len(lines) == 1 and "\n" in lines[0]:
        # Handle Unix-style line endings too
        lines = raw_log.strip().split("\n")

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Split on first space: "<millis> <data>"
        space_idx = line.find(" ")
        if space_idx == -1:
            continue

        millis_str = line[:space_idx]
        data = line[space_idx + 1:]

        try:
            millis_val = int(millis_str)
        except ValueError:
            continue

        entry = LogEntry(millis=millis_val, raw_text=data)

        # Compute approximate wall-clock timestamp
        if boot_time is not None:
            entry.timestamp = boot_time + timedelta(milliseconds=millis_val)

        # Determine if this is a credential or system message
        if is_credential(data):
            entry.entry_type = "credential"
            try:
                entry.credential = parse_credential(data)
            except ValueError:
                entry.entry_type = "system"
        else:
            entry.entry_type = "system"

        entries.append(entry)

    return entries


def filter_credentials(entries: list) -> list:
    """Return only credential entries from a list of LogEntry objects."""
    return [e for e in entries if e.entry_type == "credential"]


def filter_system(entries: list) -> list:
    """Return only system message entries from a list of LogEntry objects."""
    return [e for e in entries if e.entry_type == "system"]


def find_new_entries(old_entries: list, new_entries: list) -> list:
    """Find entries in new_entries that weren't in old_entries.

    Uses millis + raw_text as a composite key to detect new entries.
    This is used for continuous polling / monitoring mode.
    """
    old_keys = {(e.millis, e.raw_text) for e in old_entries}
    return [e for e in new_entries if (e.millis, e.raw_text) not in old_keys]


def export_csv(entries: list, filepath: str, credentials_only: bool = True):
    """Export log entries to CSV.

    Args:
        entries: List of LogEntry objects.
        filepath: Output file path.
        credentials_only: If True, only export credential entries.
    """
    if credentials_only:
        entries = filter_credentials(entries)

    with open(filepath, "w", newline="") as f:
        writer = csv.writer(f)

        if credentials_only:
            writer.writerow([
                "timestamp", "millis", "raw", "hex", "bit_count",
                "format", "facility", "user", "card_number_no_parity",
                "parity_valid", "even_parity", "odd_parity",
            ])
            for entry in entries:
                c = entry.credential
                writer.writerow([
                    entry.timestamp_str,
                    entry.millis,
                    c.raw,
                    c.hex_value,
                    c.bit_count,
                    c.format_name or "unknown",
                    c.facility if c.facility is not None else "",
                    c.user if c.user is not None else "",
                    c.card_number_no_parity if c.card_number_no_parity is not None else "",
                    c.parity_valid,
                    c.even_parity_valid,
                    c.odd_parity_valid,
                ])
        else:
            writer.writerow(["timestamp", "millis", "type", "data"])
            for entry in entries:
                writer.writerow([
                    entry.timestamp_str,
                    entry.millis,
                    entry.entry_type,
                    entry.raw_text,
                ])


def export_json(entries: list, filepath: str, credentials_only: bool = True):
    """Export log entries to JSON.

    Args:
        entries: List of LogEntry objects.
        filepath: Output file path.
        credentials_only: If True, only export credential entries.
    """
    if credentials_only:
        entries = filter_credentials(entries)

    output = []
    for entry in entries:
        record = {
            "timestamp": entry.timestamp_str,
            "millis": entry.millis,
            "type": entry.entry_type,
            "raw": entry.raw_text,
        }
        if entry.credential:
            c = entry.credential
            record["credential"] = {
                "hex": c.hex_value,
                "bit_count": c.bit_count,
                "binary": c.binary,
                "format": c.format_name,
                "facility": c.facility,
                "user": c.user,
                "card_number_no_parity": c.card_number_no_parity,
                "parity_valid": c.parity_valid,
                "even_parity_valid": c.even_parity_valid,
                "odd_parity_valid": c.odd_parity_valid,
            }
        output.append(record)

    with open(filepath, "w") as f:
        json.dump(output, f, indent=2, default=str)
