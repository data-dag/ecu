"""Shared helpers: read-only command guards, value formatting, Mode 06 rules."""

from __future__ import annotations

import math
from typing import Any, Iterable, Optional

from config import (
    CATALYST_READINESS_NAMES,
    FORBIDDEN_COMMAND_NAMES,
    FORBIDDEN_MODE_PREFIXES,
    NEAR_LIMIT_FRACTION,
)


def command_wire(cmd) -> Optional[str]:
    """Return the AT/hex payload as uppercase text, or None if unknown."""
    if cmd is None:
        return None
    raw = getattr(cmd, "command", None)
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.encode("ascii", "replace")
    if not isinstance(raw, (bytes, bytearray)):
        return None
    try:
        return raw.decode("ascii", "replace").replace(" ", "").upper()
    except Exception:
        return None


def is_unknown_command(cmd) -> bool:
    """True if we cannot tell what would be sent. Never send these."""
    return command_wire(cmd) is None


def is_forbidden(cmd) -> bool:
    """True if this command would clear codes, write/control the ECU, or is unknown.

    A None or unreadable command is treated as forbidden so callers skip it
    and assert_read_only refuses to send it.
    """
    name = getattr(cmd, "name", "") or ""
    if name in FORBIDDEN_COMMAND_NAMES or "CLEAR" in str(name).upper():
        return True
    wire = command_wire(cmd)
    if not wire:
        return True
    # AT commands to the adapter are fine except we still block anything
    # that looks like Mode 04 / Mode 08 on the wire.
    if wire.startswith("AT"):
        return False
    return any(wire.startswith(prefix) for prefix in FORBIDDEN_MODE_PREFIXES)


def assert_read_only(cmd) -> None:
    if is_unknown_command(cmd) or is_forbidden(cmd):
        raise RuntimeError(
            f"Refusing to send write/clear/unknown command {getattr(cmd, 'name', cmd)!r} "
            f"({command_wire(cmd)!r}). This logger is read-only."
        )


def magnitude(value: Any) -> Any:
    """Strip pint Quantity to a plain Python number/object."""
    if value is None:
        return None
    mag = getattr(value, "magnitude", None)
    if mag is not None:
        try:
            return float(mag) if not isinstance(mag, (int, float, complex)) else mag
        except (TypeError, ValueError):
            return mag
    return value


def unit_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    units = getattr(value, "units", None)
    if units is not None:
        return str(units)
    return None


def jsonify(value: Any) -> Any:
    """JSON-serializable form of python-OBD / pint values."""
    if value is None:
        return None
    if isinstance(value, (bool, int, float, str)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return str(value)
        return value
    if isinstance(value, bytes):
        return value.decode("ascii", "replace")
    if isinstance(value, (list, tuple)):
        return [jsonify(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonify(v) for k, v in value.items()}
    mag = getattr(value, "magnitude", None)
    units = getattr(value, "units", None)
    if mag is not None and units is not None:
        try:
            mag_v = mag.tolist() if hasattr(mag, "tolist") else mag
        except Exception:
            mag_v = mag
        if hasattr(mag_v, "item") and not isinstance(mag_v, (bytes, str)):
            try:
                mag_v = mag_v.item()
            except Exception:
                pass
        return {"value": jsonify(mag_v) if not isinstance(mag_v, (int, float, bool, str, type(None))) else mag_v,
                "unit": str(units)}
    # Named tuples such as DTCs: (code, description)
    if hasattr(value, "_asdict"):
        return jsonify(value._asdict())
    module = getattr(type(value), "__module__", None) or ""
    if hasattr(value, "__dict__") and not str(module).startswith("pint"):
        try:
            items = vars(value).items()
        except TypeError:
            items = []
        public = {
            k: v for k, v in items
            if isinstance(k, str) and not k.startswith("_")
        }
        if public:
            return jsonify(public)
    return str(value)


def format_status(status: Any) -> str:
    """Readable text for a python-OBD Status object (PID 01/41).

    Example: "MIL=OFF; DTC_count=0; ignition=spark; MISFIRE_MONITORING=n/a;
    FUEL_SYSTEM_MONITORING=complete; ...". Monitor states are complete,
    incomplete, or n/a (not available on this vehicle).
    """
    parts = [
        f"MIL={'ON' if getattr(status, 'MIL', False) else 'OFF'}",
        f"DTC_count={int(getattr(status, 'DTC_count', 0) or 0)}",
    ]
    ignition = getattr(status, "ignition_type", "")
    if ignition:
        parts.append(f"ignition={ignition}")
    try:
        items = list(vars(status).items())
    except TypeError:
        items = []
    for name, test in items:
        if not isinstance(name, str) or name.startswith("_"):
            continue
        if name in ("MIL", "DTC_count", "ignition_type"):
            continue
        available = getattr(test, "available", None)
        complete = getattr(test, "complete", None)
        if available is None and complete is None:
            continue
        if not available:
            state = "n/a"
        else:
            state = "complete" if complete else "incomplete"
        parts.append(f"{name}={state}")
    return "; ".join(parts)


def csv_cell(value: Any) -> str:
    """Plain number or string for a CSV cell."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, (list, tuple)):
                parts.append(":".join(str(x) for x in item if x != ""))
            else:
                parts.append(str(magnitude(item) if not isinstance(item, str) else item))
        return " | ".join(parts)
    if hasattr(value, "MIL") and hasattr(value, "DTC_count"):
        return format_status(value)
    v = magnitude(value)
    if v is None:
        return ""
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        return f"{v:.6g}"
    if isinstance(v, (bool, int, str)):
        return str(v)
    return str(v)


def is_catalyst_mode06(name: str, desc: str = "") -> bool:
    text = f"{name} {desc}".upper()
    return "CATALYST" in text


def is_downstream_o2_mode06(name: str, desc: str = "") -> bool:
    """Post-cat (sensor 2 / sensor 4) O2 monitor tests, not heaters."""
    text = f"{name} {desc}".upper()
    if "HEATER" in text:
        return False
    # Bank N Sensor 2 or 4 are typically post-cat on a V6 with 2 sensors/bank.
    tokens = (
        "B1S2", "B2S2", "B3S2", "B4S2",
        "B1S4", "B2S4", "B3S4", "B4S4",
        "BANK 1 - SENSOR 2", "BANK 2 - SENSOR 2",
        "BANK 1 SENSOR 2", "BANK 2 SENSOR 2",
        "BANK 1 - SENSOR 4", "BANK 2 - SENSOR 4",
    )
    return any(tok in text for tok in tokens)


def is_o2_heater_mode06(name: str, desc: str = "") -> bool:
    text = f"{name} {desc}".upper()
    return "HEATER" in text and ("O2" in text or "OXYGEN" in text or "SENSOR" in text)


def is_catalyst_readiness(name: str) -> bool:
    return name in CATALYST_READINESS_NAMES or "CATALYST" in (name or "").upper()


def limit_flags(
    value: Optional[float],
    min_v: Optional[float],
    max_v: Optional[float],
    frac: float = NEAR_LIMIT_FRACTION,
) -> list[str]:
    """Repair-oriented flags. One-sided 0..max tests only flag the high end."""
    if value is None or min_v is None or max_v is None:
        return []
    try:
        value = float(value)
        min_v = float(min_v)
        max_v = float(max_v)
    except (TypeError, ValueError):
        return []
    flags: list[str] = []
    if value < min_v:
        flags.append("FAIL_BELOW_MIN")
        return flags
    if value > max_v:
        flags.append("FAIL_ABOVE_MAX")
        return flags
    span = max_v - min_v
    if span <= 0:
        return flags
    # Count-like / "lower is better" tests usually use min≈0.
    onesided_high = min_v == 0 or (max_v != 0 and abs(min_v) / max(abs(max_v), 1e-12) < 0.05)
    if (max_v - value) <= frac * span:
        flags.append("NEAR_MAX")
    if (value - min_v) <= frac * span and not onesided_high:
        flags.append("NEAR_MIN")
    return flags


def exclude_from_repair_flags(name: str, desc: str = "", cats_gutted: bool = False) -> Optional[str]:
    """Why a test is shown but not counted as a repair flag, or None."""
    if not cats_gutted:
        return None
    if is_catalyst_mode06(name, desc):
        return "excluded: catalyst test (converters are gutted; catalyst codes disabled)"
    if is_downstream_o2_mode06(name, desc):
        return (
            "excluded from flags: downstream (post-cat) O2 performance; "
            "mirroring upstream is expected with gutted converters"
        )
    return None


def parse_mode06_legacy(payload: bytes) -> list[dict]:
    """Non-CAN Mode 06: 8-byte groups TID, CID, value, min, max (raw counts)."""
    tests = []
    data = payload
    extra = len(data) % 8
    if extra:
        data = data[: len(data) - extra]
    for i in range(0, len(data), 8):
        block = data[i : i + 8]
        tid, cid = block[0], block[1]
        value = int.from_bytes(block[2:4], "big")
        min_v = int.from_bytes(block[4:6], "big")
        max_v = int.from_bytes(block[6:8], "big")
        tests.append({
            "format": "legacy_iso9141",
            "tid": tid,
            "cid": cid,
            "name": f"TID_{tid:02X}_CID_{cid:02X}",
            "desc": f"Legacy Mode 06 test ID 0x{tid:02X} component 0x{cid:02X}",
            "value": value,
            "min": min_v,
            "max": max_v,
            "unit": "raw",
            "passed": min_v <= value <= max_v,
            "raw_hex": block.hex(),
        })
    return tests


def iter_monitors(monitor) -> Iterable:
    tests = getattr(monitor, "tests", None)
    if tests:
        return tests
    return []
