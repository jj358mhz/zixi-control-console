"""SCTE-35 messages: build the common splice_insert cues, read pasted ones.

POST /sources/{id}/scte35 takes one Base64 splice_info_section. The console
builds immediate splice_insert cues (cue-out with an optional break
duration, cue-in) and also accepts a message made elsewhere, pasted as
Base64 or hex. Either way the bytes are checked (table_id 0xFC, length,
CRC-32) before anything is sent.

Layout per ANSI/SCTE 35: splice_info_section() and splice_insert().
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

TABLE_ID = 0xFC
SPLICE_INSERT = 0x05
TIME_SIGNAL = 0x06
COMMAND_NAMES = {
    0x00: "splice_null",
    0x04: "splice_schedule",
    0x05: "splice_insert",
    0x06: "time_signal",
    0x07: "bandwidth_reservation",
    0xFF: "private_command",
}
TICKS_PER_SECOND = 90_000
MAX_EVENT_ID = 0xFFFFFFFF
MAX_DURATION_SECONDS = 24 * 3600


class Scte35Error(ValueError):
    """The message can't be built or isn't a valid SCTE-35 section."""


def crc32_mpeg2(data: bytes) -> int:
    """CRC-32/MPEG-2: poly 0x04C11DB7, init 0xFFFFFFFF, no reflection or final XOR."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if crc & 0x80000000 else (crc << 1)
            crc &= 0xFFFFFFFF
    return crc


class _Bits:
    """Big-endian bit writer."""

    def __init__(self) -> None:
        self.value = 0
        self.length = 0

    def put(self, width: int, value: int) -> None:
        if value < 0 or value >= 1 << width:
            raise Scte35Error(f"{value} doesn't fit in {width} bits")
        self.value = (self.value << width) | value
        self.length += width

    def bytes(self) -> bytes:
        assert self.length % 8 == 0
        return self.value.to_bytes(self.length // 8, "big")


def _section(command_type: int, command: bytes) -> bytes:
    """Wrap a splice command in splice_info_section() with no descriptors."""
    body = _Bits()
    body.put(8, 0)  # protocol_version
    body.put(1, 0)  # encrypted_packet
    body.put(6, 0)  # encryption_algorithm
    body.put(33, 0)  # pts_adjustment
    body.put(8, 0)  # cw_index
    body.put(12, 0xFFF)  # tier: all
    body.put(12, len(command))  # splice_command_length
    body.put(8, command_type)
    tail = body.bytes() + command + (0).to_bytes(2, "big")  # descriptor_loop_length
    section_length = len(tail) + 4  # + CRC_32

    head = _Bits()
    head.put(8, TABLE_ID)
    head.put(1, 0)  # section_syntax_indicator
    head.put(1, 0)  # private_indicator
    head.put(2, 0b11)  # sap_type: not specified
    head.put(12, section_length)
    data = head.bytes() + tail
    return data + crc32_mpeg2(data).to_bytes(4, "big")


def splice_insert(
    event_id: int,
    *,
    out_of_network: bool,
    duration_seconds: float | None = None,
    auto_return: bool = True,
    unique_program_id: int = 1,
) -> bytes:
    """An immediate, whole-program splice_insert.

    Cue-out: out_of_network=True, usually with a break duration. Cue-in:
    out_of_network=False and no duration.
    """
    if not 0 <= event_id <= MAX_EVENT_ID:
        raise Scte35Error("Splice event ID must be between 0 and 4294967295.")
    if duration_seconds is not None and not 0 < duration_seconds <= MAX_DURATION_SECONDS:
        raise Scte35Error("Break duration must be more than 0 and at most 24 hours.")

    b = _Bits()
    b.put(32, event_id)
    b.put(1, 0)  # splice_event_cancel_indicator
    b.put(7, 0x7F)  # reserved
    b.put(1, int(out_of_network))
    b.put(1, 1)  # program_splice_flag
    b.put(1, int(duration_seconds is not None))  # duration_flag
    b.put(1, 1)  # splice_immediate_flag: no splice_time follows
    b.put(4, 0xF)  # event_id_compliance_flag + reserved
    if duration_seconds is not None:
        b.put(1, int(auto_return))
        b.put(6, 0x3F)  # reserved
        b.put(33, round(duration_seconds * TICKS_PER_SECOND))
    b.put(16, unique_program_id)
    b.put(8, 0)  # avail_num
    b.put(8, 0)  # avails_expected
    return _section(SPLICE_INSERT, b.bytes())


@dataclass(frozen=True)
class Summary:
    command: str
    event_id: int | None = None
    out_of_network: bool | None = None
    cancel: bool = False
    immediate: bool | None = None
    duration_seconds: float | None = None
    auto_return: bool | None = None

    def describe(self) -> str:
        if self.command != "splice_insert":
            return self.command
        if self.cancel:
            return f"splice_insert cancel, event {self.event_id}"
        kind = "cue-out" if self.out_of_network else "cue-in"
        parts = [f"{kind}, event {self.event_id}"]
        if self.duration_seconds is not None:
            parts.append(f"{self.duration_seconds:g}s break")
            parts.append("auto-return" if self.auto_return else "no auto-return")
        if self.immediate is False:
            parts.append("timed")
        return ", ".join(parts)


def decode_text(text: str) -> bytes:
    """A pasted message as bytes: hex (with or without 0x) or Base64."""
    cleaned = "".join(text.split())
    if not cleaned:
        raise Scte35Error("Paste a SCTE-35 message as Base64 or hex.")
    hexish = cleaned[2:] if cleaned.lower().startswith("0x") else cleaned
    if len(hexish) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in hexish):
        return bytes.fromhex(hexish)
    try:
        return base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError):
        raise Scte35Error("That isn't Base64 or hex.") from None


def check(data: bytes) -> Summary:
    """Validate a splice_info_section and summarize its command."""
    if len(data) < 17 or data[0] != TABLE_ID:
        raise Scte35Error("Not a SCTE-35 message (it must start with table_id 0xFC).")
    section_length = ((data[1] & 0x0F) << 8) | data[2]
    if section_length + 3 != len(data):
        raise Scte35Error(
            f"Length mismatch: the header says {section_length + 3} bytes, got {len(data)}."
        )
    if crc32_mpeg2(data) != 0:
        raise Scte35Error("CRC-32 check failed; the message is damaged or incomplete.")
    if data[4] & 0x80:
        return Summary("encrypted")
    command_type = data[13]
    command_length = ((data[11] & 0x0F) << 8) | data[12]
    name = COMMAND_NAMES.get(command_type, f"command 0x{command_type:02x}")
    if command_type != SPLICE_INSERT:
        return Summary(name)

    cmd = data[14 : 14 + command_length]
    if len(cmd) < 5:
        raise Scte35Error("splice_insert is truncated.")
    event_id = int.from_bytes(cmd[0:4], "big")
    if cmd[4] & 0x80:
        return Summary(name, event_id=event_id, cancel=True)
    flags = cmd[5]
    out_of_network = bool(flags & 0x80)
    program_splice = bool(flags & 0x40)
    has_duration = bool(flags & 0x20)
    immediate = bool(flags & 0x10)
    pos = 6
    if program_splice and not immediate:
        pos += 5 if cmd[pos] & 0x80 else 1  # splice_time()
    elif not program_splice:
        count = cmd[pos]
        pos += 1
        for _ in range(count):
            pos += 1
            if not immediate:
                pos += 5 if cmd[pos] & 0x80 else 1
    duration = auto_return = None
    if has_duration:
        raw = int.from_bytes(cmd[pos : pos + 5], "big")
        auto_return = bool(raw >> 39)
        duration = (raw & ((1 << 33) - 1)) / TICKS_PER_SECOND
    return Summary(
        name,
        event_id=event_id,
        out_of_network=out_of_network,
        immediate=immediate,
        duration_seconds=duration,
        auto_return=auto_return,
    )


def to_base64(data: bytes) -> str:
    return base64.b64encode(data).decode()
