"""
wiegand.py - Wiegand credential parser for ESPKey data.

Ported from the ESPKey's log.js Card() constructor and related functions.
Parses hex:bitcount formatted Wiegand data into structured credential objects
with facility code, user ID, and parity validation.
"""

from dataclasses import dataclass, field
from typing import Optional


# Known Wiegand formats: bit_length -> position where facility ends and user begins.
# This maps standard card formats to their division point between facility and user fields.
# Bits layout: [even_parity] [facility_bits] [user_bits] [odd_parity]
KNOWN_FORMATS = {
    26: {"division": 9, "name": "H10301 (Standard 26-bit)"},
    33: {"division": 8, "name": "DSX 33-bit"},
    34: {"division": 17, "name": "HID 34-bit"},
    35: {"division": 14, "name": "HID Corporate 1000 35-bit"},
    37: {"division": 16, "name": "HID 37-bit with facility"},
}


@dataclass
class WiegandCredential:
    """A parsed Wiegand credential from ESPKey log data."""

    raw: str                          # Original "hex:bitcount" string
    hex_value: str                    # Hex portion (e.g., "0044e517")
    bit_count: int                    # Number of bits (e.g., 26)
    binary: str                       # Full binary string, zero-padded to bit_count length
    bits: list = field(repr=False)    # List of individual bit values as ints

    # Parity
    even_parity_valid: bool = False   # First half even parity check
    odd_parity_valid: bool = False    # Second half odd parity check
    parity_valid: bool = False        # Both parity checks passed

    # Decoded fields (only populated for known formats)
    format_name: Optional[str] = None
    facility: Optional[int] = None
    user: Optional[int] = None
    card_number_no_parity: Optional[int] = None  # Decimal value of bits without parity (DecNP)

    @property
    def is_known_format(self) -> bool:
        return self.format_name is not None


def hex_to_bin(hex_str: str) -> str:
    """Convert a hex string to binary string, 4 bits per hex digit."""
    result = ""
    for ch in hex_str:
        val = int(ch, 16)
        result += format(val, "04b")
    return result


def bin_to_hex(bin_str: str) -> str:
    """Convert a binary string to hex string, padding to nibble boundary."""
    # Pad to multiple of 4
    padded = "0" * ((4 - (len(bin_str) % 4)) % 4) + bin_str
    result = ""
    for i in range(0, len(padded), 4):
        result += format(int(padded[i:i+4], 2), "x")
    return result


def fix_parity(binary: str) -> str:
    """Fix even/odd parity bits on a binary credential string.

    First bit is even parity over the first half.
    Last bit is odd parity over the second half.
    """
    bits = [int(b) for b in binary]
    parity_size = round(len(bits) / 2)

    # Fix even parity (first half)
    first_half_sum = sum(bits[:parity_size])
    if first_half_sum % 2 != 0:
        bits[0] ^= 1

    # Fix odd parity (second half)
    second_half_sum = sum(bits[len(bits) - parity_size:])
    if second_half_sum % 2 != 1:
        bits[-1] ^= 1

    return "".join(str(b) for b in bits)


def encode_credential(facility: int, user: int, bit_count: int) -> Optional[str]:
    """Encode a facility + user into a Wiegand credential string (hex:bits).

    Returns the hex:bitcount string with correct parity, or None if bit_count
    is not a known format.
    """
    fmt = KNOWN_FORMATS.get(bit_count)
    if fmt is None:
        return None

    division = fmt["division"]

    # Build binary: [parity_placeholder] [facility] [user] [parity_placeholder]
    user_bits = bit_count - division - 1  # -1 for trailing parity bit
    facility_bits = division - 1          # -1 for leading parity bit

    user_bin = format(user, f"0{user_bits}b")
    facility_bin = format(facility, f"0{facility_bits}b")

    # Assemble with placeholder parity bits
    binary = "0" + facility_bin + user_bin + "0"

    # Fix parity
    binary = fix_parity(binary)

    return bin_to_hex(binary) + ":" + str(bit_count)


def parse_credential(raw: str) -> WiegandCredential:
    """Parse a raw Wiegand credential string from ESPKey log.

    Args:
        raw: String in format "hex_value:bit_count" (e.g., "0044e517:26")

    Returns:
        WiegandCredential with all parsed fields populated.
    """
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid credential format: {raw!r} (expected 'hex:bits')")

    hex_value = parts[0].lower()
    try:
        bit_count = int(parts[1])
    except ValueError:
        raise ValueError(f"Invalid bit count in credential: {raw!r}")

    # Convert hex to binary
    binary = hex_to_bin(hex_value)

    # Trim or pad binary to match bit_count (matches log.js logic)
    if len(binary) > bit_count:
        binary = binary[len(binary) - bit_count:]
    binary = "0" * (bit_count - len(binary)) + binary

    bits = [int(b) for b in binary]

    # Parity checks
    parity_size = round(bit_count / 2)

    first_half_sum = sum(bits[:parity_size])
    even_parity_valid = (first_half_sum % 2) == 0

    second_half_sum = sum(bits[bit_count - parity_size:])
    odd_parity_valid = (second_half_sum % 2) == 1

    parity_valid = even_parity_valid and odd_parity_valid

    # Build credential
    cred = WiegandCredential(
        raw=raw.strip(),
        hex_value=hex_value,
        bit_count=bit_count,
        binary=binary,
        bits=bits,
        even_parity_valid=even_parity_valid,
        odd_parity_valid=odd_parity_valid,
        parity_valid=parity_valid,
    )

    # Decode facility and user for known formats
    fmt = KNOWN_FORMATS.get(bit_count)
    if fmt is not None:
        division = fmt["division"]
        cred.format_name = fmt["name"]
        cred.facility = int("".join(str(b) for b in bits[1:division]), 2)
        cred.user = int("".join(str(b) for b in bits[division:-1]), 2)

    # DecNP: decimal value of all bits excluding the two parity bits
    if parity_valid and bit_count > 2:
        cred.card_number_no_parity = int("".join(str(b) for b in bits[1:-1]), 2)

    return cred


def is_credential(text: str) -> bool:
    """Check if a log line's data portion looks like a Wiegand credential.

    Credentials have the format hex:number (e.g., "0044e517:26").
    System messages don't contain colons in this format.
    """
    if ":" not in text:
        return False
    parts = text.split(":")
    if len(parts) != 2:
        return False
    hex_part, bits_part = parts
    # Hex part should be valid hex chars
    try:
        int(hex_part, 16)
        int(bits_part)
        return True
    except ValueError:
        return False
