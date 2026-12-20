"""Legacy (pre-CAN) Mode 06 helpers for ISO 9141-2 / KWP / J1850.

SAE J1979 non-CAN:
  Request  06 <TID>
  TID $00 / $20 / $40 ...  supported-TID bitmaps (same bit layout as Mode 01 PIDs)
  Other TIDs            test records: TID, CID, value, min, max (16-bit raw)

Nissan documentation follows this J1979 layout on ISO 9141 vehicles; there is
no separate request format to send. Scaling is manufacturer-specific (no CAN
UASID), so values are stored as raw counts.

This module never builds Mode 04 or Mode 08 requests.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

# SAE J1979 non-CAN TID 00 covers TIDs 01-20; 20 covers 21-40, etc.
BITMAP_TIDS = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0)

# Common SAE-ish labels used when a TID matches later J1979 test IDs.
# Pre-CAN TID/CID meaning is often manufacturer-defined; these are hints only.
LEGACY_TID_NAMES = {
    0x00: "Supported TIDs [01-20]",
    0x20: "Supported TIDs [21-40]",
    0x40: "Supported TIDs [41-60]",
    0x60: "Supported TIDs [61-80]",
    0x80: "Supported TIDs [81-A0]",
    0xA0: "Supported TIDs [A1-C0]",
    0x01: "Rich-to-lean threshold voltage (if used)",
    0x02: "Lean-to-rich threshold voltage (if used)",
    0x03: "Low voltage for switch-time calculation",
    0x04: "High voltage for switch-time calculation",
    0x05: "Rich-to-lean switch time",
    0x06: "Lean-to-rich switch time",
    0x07: "Minimum sensor voltage",
    0x08: "Maximum sensor voltage",
    0x09: "Time between transitions",
    0x0A: "Sensor period",
    0x0B: "Average misfire counts (last ten cycles)",
    0x0C: "Misfire counts (last/current cycle)",
}

ELM_ERRORS = (
    "NO DATA",
    "STOPPED",
    "UNABLE TO CONNECT",
    "CAN ERROR",
    "BUS INIT",
    "BUS ERROR",
    "FB ERROR",
    "DATA ERROR",
    "BUFFER FULL",
    "ERROR",
)


def is_safe_mode06_wire(wire: str) -> bool:
    compact = (wire or "").replace(" ", "").upper()
    if not compact.startswith("06"):
        return False
    if compact.startswith("04") or compact.startswith("08"):
        return False
    rest = compact[2:]
    return len(rest) == 2 and all(c in "0123456789ABCDEF" for c in rest)


def mode06_wire(tid: int, spaced: bool = False) -> str:
    if not 0 <= tid <= 0xFF:
        raise ValueError(f"TID out of range: {tid}")
    body = f"06 {tid:02X}" if spaced else f"06{tid:02X}"
    if not is_safe_mode06_wire(body):
        raise RuntimeError(f"Refusing unsafe Mode 06 wire {body!r}")
    return body


def extract_hex_bytes(text: Optional[str]) -> bytes:
    """Pull contiguous hex bytes out of an ELM line, ignoring prompts/errors."""
    if not text:
        return b""
    out = bytearray()
    for line in str(text).replace("\r", "\n").split("\n"):
        s = line.strip().upper()
        if not s or s in (">", "OK"):
            continue
        if s == "?" or any(err in s for err in ELM_ERRORS):
            continue
        # Keep only hex nibbles / spaces
        cleaned = "".join(ch for ch in s if ch in "0123456789ABCDEF ")
        cleaned = cleaned.replace(" ", "")
        if len(cleaned) < 2 or len(cleaned) % 2:
            continue
        try:
            out.extend(bytes.fromhex(cleaned))
        except ValueError:
            continue
    return bytes(out)


def classify_elm_raw(text: Optional[str]) -> str:
    if text is None:
        return "empty"
    s = str(text).upper()
    if "?" in s.split() or s.strip() == "?" or "\n?" in s or s.strip().startswith("?"):
        # A lone '?' is an adapter syntax / unrecognized-command response.
        if "NO DATA" not in s:
            # still allow hex and ? together to be described accurately
            if extract_hex_bytes(text):
                return "data"
            return "?"
    for err in ELM_ERRORS:
        if err in s:
            return err.lower()
    if extract_hex_bytes(text):
        return "data"
    return "empty"


def payload_from_iso_bytes(raw: bytes) -> bytes:
    """Strip an ISO 9141 / KWP header and checksum if they are present.

    With headers on, a typical frame is:
      PRI PRC ECU  46 TID ...  CKS
    (3-byte header, payload, 1-byte checksum). If the first payload byte is
    already 0x46, return from there. Otherwise return the raw bytes.
    """
    if not raw:
        return b""
    # Full frame with header + checksum (at least 3 + 1 + 2).
    if len(raw) >= 6 and raw[3] == 0x46:
        return raw[3:-1]
    # Headers already off, starts with mode-response 0x46.
    if raw[0] == 0x46:
        return raw
    # python-OBD Message.data for a parsed ISO frame already had the header
    # and checksum stripped, and starts with 0x46.
    return raw


def parse_tid_bitmap(payload: bytes) -> list[int]:
    """Parse a TID support bitmap (Mode 06 TID $00, $20, ...).

    `payload` may start with 0x46 and the bitmap TID, or be the data bytes.
    SAE J1979 (SEP97) Figures 14A and 15A lay out a support reply as
    0x46, TID, $FF, then four support bytes. A 6-byte reply after the 0x46
    whose second byte is $FF is read that way: the $FF is skipped and the
    four bytes after it are the support bytes. Other forms (TID + 4 bytes,
    or 4 bare data bytes) are read as before.
    Bit layout matches Mode 01 PID support: MSB of the first support byte is
    the first TID after the bitmap TID (e.g. 0x01 for TID 00).
    """
    data = payload_from_iso_bytes(payload)
    if data.startswith(b"\x46"):
        data = data[1:]
    if not data:
        return []
    # Optional leading bitmap TID byte (00/20/40/...).
    base = 0
    body = data
    if len(data) == 6 and data[0] in BITMAP_TIDS and data[1] == 0xFF:
        # SAE J1979 support reply: TID, $FF, four support bytes.
        base = data[0]
        body = data[2:6]
    elif len(data) in (5,) and data[0] in BITMAP_TIDS:
        base = data[0]
        body = data[1:]
    elif len(data) >= 5 and data[0] in BITMAP_TIDS and len(data) % 4 == 1:
        base = data[0]
        body = data[1:5]
    elif len(data) >= 4:
        body = data[:4]
        # If a caller already stripped the TID, base must be provided via
        # the first byte only when it looks like a bitmap TID and 5 bytes
        # were present. 4 bare data bytes start at TID 0x01 (base 0).
    else:
        return []
    supported: list[int] = []
    for i, byte in enumerate(body[:4]):
        for bit in range(8):
            if byte & (1 << (7 - bit)):
                supported.append(base + i * 8 + bit + 1)
    return supported


def _bitmap_entry(
    tid: int, body: bytes, pad: Optional[int], marker: Optional[int] = None
) -> dict[str, Any]:
    tids: list[int] = []
    for i, byte in enumerate(body[:4]):
        for bit in range(8):
            if byte & (1 << (7 - bit)):
                tids.append(tid + i * 8 + bit + 1)
    entry = {
        "format": "legacy_iso9141_bitmap",
        "tid": tid,
        "cid": None,
        "name": LEGACY_TID_NAMES.get(tid, "Supported TIDs"),
        "desc": "Supported Mode 06 TIDs (SAE J1979 non-CAN bitmap)",
        "value": tids,
        "min": None,
        "max": None,
        "unit": "tid_list",
        "passed": None,
        "raw_hex": (
            bytes([tid])
            + (bytes([marker]) if marker is not None else b"")
            + body[:4]
            + (bytes([pad]) if pad is not None else b"")
        ).hex(),
        "supported_tids": tids,
    }
    if marker is not None:
        entry["support_marker_byte"] = f"{marker:02X}"
    if pad is not None:
        entry["padding_byte"] = f"{pad:02X}"
    return entry


def parse_j1979_noncan_record(data: bytes) -> Optional[dict[str, Any]]:
    """Decode one SAE J1979 (pre-CAN) Mode 06 test result.

    `data` is the reply after the 0x46 mode byte: 6 bytes, optionally followed
    by 0x00 padding that fills the fixed 7-byte legacy message length.

      byte 0    Test ID (TID)
      byte 1    bit 7: test limit type (0 = the limit is a MAXIMUM, the test
                fails if value > limit; 1 = the limit is a MINIMUM, the test
                fails if value < limit); bits 6-0: Component ID
      bytes 2-3 test value (16-bit, big endian)
      bytes 4-5 test limit (16-bit, big endian)

    Source: SAE J1979 (SEP97) section 5.7, Figures 14A/14B. Scaling and the
    meaning of each TID/CID are manufacturer-defined, so values stay in raw
    counts. Returns None if `data` is not a 6-byte record.
    """
    if len(data) == 7 and data[6] == 0x00:
        data = data[:6]
    if len(data) != 6:
        return None
    tid, tl_cid = data[0], data[1]
    if tid in BITMAP_TIDS:
        return None
    value = int.from_bytes(data[2:4], "big")
    limit = int.from_bytes(data[4:6], "big")
    limit_is_min = bool(tl_cid & 0x80)
    cid = tl_cid & 0x7F
    min_v = limit if limit_is_min else None
    max_v = None if limit_is_min else limit
    passed = value >= limit if limit_is_min else value <= limit
    return {
        "format": "legacy_iso9141_j1979_6byte",
        "tid": tid,
        "cid": cid,
        "limit_type": "minimum" if limit_is_min else "maximum",
        "name": f"TID_{tid:02X}_CID_{cid:02X}",
        "desc": (
            f"Legacy Mode 06 test ID 0x{tid:02X} component 0x{cid:02X}; "
            f"reported limit is a {'minimum' if limit_is_min else 'maximum'} "
            "(raw counts; scaling and meaning are manufacturer-defined)"
        ),
        "value": value,
        "limit": limit,
        "min": min_v,
        "max": max_v,
        "unit": "raw",
        "passed": passed,
        "raw_hex": data.hex(),
    }


def parse_legacy_tests(payload: bytes) -> list[dict[str, Any]]:
    """Parse TID/CID records from a pre-CAN Mode 06 response.

    Handles, in order:
    * SAE J1979 non-CAN 6-byte results (TID, limit-type/CID, value, one limit),
      which is what ISO 9141-2 Nissan replies use, including a trailing pad byte;
    * supported-TID bitmaps (TID 00/20/..., $FF, then 4 support bytes per
      SAE J1979 Figure 14A; the older TID + 4 bytes form is still accepted);
    * the older 8-byte TID/CID/value/min/max grouping kept for compatibility.
    """
    data = payload_from_iso_bytes(payload)
    if data.startswith(b"F"):
        data = data[1:]
    if not data:
        return []

    # Supported-TID bitmap. SAE J1979 (SEP97) Figures 14A/15A: bitmap TID,
    # $FF, then four support bytes (six bytes after the 0x46 mode byte).
    if data[0] in BITMAP_TIDS and len(data) == 6 and data[1] == 0xFF:
        return [_bitmap_entry(data[0], data[2:6], None, marker=0xFF)]

    # Older form kept for compatibility: bitmap TID + 4 bytes (+ pad byte).
    if data[0] in BITMAP_TIDS and len(data) in (5, 6):
        pad = data[5] if len(data) == 6 else None
        return [_bitmap_entry(data[0], data[1:5], pad)]

    # SAE J1979 6-byte results, one or more, optional trailing 0x00 pad.
    body = data[:-1] if len(data) % 6 == 1 and data[-1] == 0x00 else data
    if len(body) >= 6 and len(body) % 6 == 0 and body[0] not in BITMAP_TIDS:
        out = []
        for i in range(0, len(body), 6):
            rec = parse_j1979_noncan_record(body[i:i + 6])
            if rec is None:
                out = []
                break
            out.append(rec)
        if out:
            return out

    # Compatibility: 8-byte groups TID CID VAL MIN MAX (older assumption).
    if len(data) >= 8 and len(data) % 8 == 0:
        blocks = [data[i:i + 8] for i in range(0, len(data), 8)]
    elif len(data) >= 8 and (len(data) - 1) % 7 == 0:
        tid0 = data[0]
        blocks = [bytes([tid0]) + data[i:i + 7] for i in range(1, len(data), 7)]
    else:
        return []

    tests: list[dict[str, Any]] = []
    for block in blocks:
        if len(block) < 8:
            continue
        tid, cid = block[0], block[1]
        value = int.from_bytes(block[2:4], "big")
        min_v = int.from_bytes(block[4:6], "big")
        max_v = int.from_bytes(block[6:8], "big")
        tests.append({
            "format": "legacy_iso9141",
            "tid": tid,
            "cid": cid,
            "name": LEGACY_TID_NAMES.get(tid, f"TID_{tid:02X}_CID_{cid:02X}"),
            "desc": (
                f"Legacy Mode 06 test ID 0x{tid:02X} component 0x{cid:02X} "
                f"(raw counts; pre-CAN, no UASID scaling)"
            ),
            "value": value,
            "min": min_v,
            "max": max_v,
            "unit": "raw",
            "passed": min_v <= value <= max_v,
            "raw_hex": block.hex(),
        })
    return tests


def decode_saved_reply(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Re-decode a saved legacy Mode 06 snapshot entry from its raw reply.

    Returns the decoded records, or [] when the reply carried no data.
    """
    raw_text = entry.get("raw_text")
    raw_hex = entry.get("raw_hex")
    if raw_text:
        parsed = parse_mode06_response(raw_text)
        return parsed.get("tests") or []
    if raw_hex:
        try:
            return parse_legacy_tests(bytes.fromhex(str(raw_hex).replace(" ", "")))
        except ValueError:
            return []
    return []


def redecode_snapshot_mode06(tests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return Mode 06 snapshot entries with saved legacy replies decoded.

    Entries that already carry values, CAN (sae_mid) entries, and replies with
    no data are returned unchanged. Raw replies are kept on decoded entries.
    """
    out: list[dict[str, Any]] = []
    for entry in tests or []:
        if (
            entry.get("format") == "legacy_iso9141_bitmap"
            and entry.get("raw_text")
            and "padding_byte" in entry
        ):
            # Support lists saved with the earlier layout ($FF read as the
            # first support byte, last byte kept as padding): decode again.
            decoded = decode_saved_reply(entry)
            if decoded and decoded[0].get("format") == "legacy_iso9141_bitmap":
                item = dict(decoded[0])
                for key in ("parent", "parent_desc", "elm_status", "wire", "raw_text"):
                    if entry.get(key) is not None:
                        item.setdefault(key, entry.get(key))
                item["redecoded_from_saved_reply"] = True
                out.append(item)
                continue
        if (
            entry.get("format") != "legacy_iso9141"
            or entry.get("value") is not None
            or entry.get("elm_status") != "data"
        ):
            out.append(entry)
            continue
        decoded = decode_saved_reply(entry)
        if not decoded:
            out.append(entry)
            continue
        for item in decoded:
            item = dict(item)
            for key in ("parent", "parent_desc", "elm_status", "wire", "raw_text"):
                if entry.get(key) is not None:
                    item.setdefault(key, entry.get(key))
            item["redecoded_from_saved_reply"] = True
            out.append(item)
    return out


def parse_mode06_response(raw_text: Optional[str] = None, data: Optional[bytes] = None) -> dict[str, Any]:
    """Classify and parse one Mode 06 ELM / protocol response."""
    status = classify_elm_raw(raw_text) if raw_text is not None else ("data" if data else "empty")
    payload = data or extract_hex_bytes(raw_text or "")
    payload = payload_from_iso_bytes(payload)
    result: dict[str, Any] = {
        "elm_status": status,
        "raw_text": raw_text,
        "raw_hex": payload.hex() if payload else None,
        "tests": [],
        "supported_tids": [],
    }
    if status not in ("data",) or not payload:
        return result
    tests = parse_legacy_tests(payload)
    result["tests"] = tests
    for t in tests:
        if t.get("supported_tids"):
            result["supported_tids"].extend(t["supported_tids"])
    return result


def tids_to_probe(supported: Iterable[int], include_bitmaps: bool = False) -> list[int]:
    """TIDs to request. '06 04' / '06 08' are Mode 06 TIDs, not Mode 04/08."""
    seen = set()
    ordered = []
    for tid in supported:
        if not (0 <= int(tid) <= 0xFF):
            continue
        if not include_bitmaps and tid in BITMAP_TIDS:
            continue
        if tid not in seen:
            seen.add(tid)
            ordered.append(int(tid))
    return ordered
