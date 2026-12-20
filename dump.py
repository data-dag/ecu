#!/usr/bin/env python3
"""Offline, read-only OBD-II logger for the grey 2004 Nissan Maxima.

Logs all supported live Mode 01 PIDs plus periodic snapshots (VIN, DTCs,
freeze frame, readiness, Mode 06). Never clears codes or sends write/reset
commands. Designed to run with no network. Stop with Ctrl-C.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import signal
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

# Allow `python dump.py` from this directory or any cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
from util import (
    assert_read_only,
    command_wire,
    csv_cell,
    is_forbidden,
    is_unknown_command as is_unknown,
    jsonify,
    magnitude,
    parse_mode06_legacy,
    unit_str,
)
from mode06_legacy import (
    BITMAP_TIDS,
    is_safe_mode06_wire,
    mode06_wire,
    parse_mode06_response,
    tids_to_probe,
)

# Imported after sys.path tweak so a missing venv gives a clear error.
try:
    import obd
    from obd import OBDCommand
    from obd.decoders import dtc as dtc_decoder
    from obd.OBDResponse import Status, Monitor
except ImportError as exc:
    sys.stderr.write(
        f"Cannot import python-OBD ({exc}). Use {config.VENV_PYTHON} or ./run.sh\n"
    )
    sys.exit(1)


GET_PERM_DTC = OBDCommand(
    "GET_PERM_DTC",
    "Permanent DTCs (Mode 0A)",
    b"0A",
    0,
    dtc_decoder,
    ecu=obd.ECU.ALL,
    fast=False,
)

# Mode 01 commands that are bitmaps, not live signals.
SKIP_LIVE_NAMES = frozenset({
    "PIDS_A", "PIDS_B", "PIDS_C", "PIDS_D",
})

RECONNECT_DELAYS = (2, 3, 5, 8, 10, 15, 20)


def local_now() -> datetime:
    return datetime.now().astimezone()


def resolve_port(explicit: Optional[str] = None) -> Path:
    if explicit:
        return Path(explicit)
    port = config.default_port()
    if port.exists():
        return port
    if config.PORT_FALLBACK.exists():
        return config.PORT_FALLBACK
    return port


def check_port_access(port: Path) -> Optional[str]:
    if not port.exists():
        return (
            f"Adapter not found at {port}. Plug in the OBDLink EX and confirm "
            "it appears as /dev/serial/by-id/usb-ScanTool.net_LLC_OBDLink_EX_* "
            "or /dev/ttyUSB0."
        )
    if not os.access(port, os.R_OK | os.W_OK):
        return (
            f"No permission to open {port} (group is typically uucp). "
            "Add your user to the uucp group, then log out and back in. "
            "This logger will not use sudo."
        )
    return None


def connect(port: Path, vehicle: dict) -> Optional["obd.OBD"]:
    print(f"Connecting to {port} (protocol autodetection, fast=off, timeout={config.TIMEOUT_SEC}s)...")
    conn = obd.OBD(
        portstr=str(port),
        baudrate=None,
        protocol=None,
        fast=config.FAST_MODE,
        timeout=config.TIMEOUT_SEC,
        check_voltage=True,
        start_low_power=False,
    )
    if not conn.is_connected():
        status = conn.status()
        print(f"  Not connected to the ECU (adapter status: {status}).", flush=True)
        try:
            conn.close()
        except Exception:
            pass
        return None
    proto = conn.protocol_name() or "unknown"
    proto_id = conn.protocol_id()
    print(
        f"  Connected. Protocol: {proto} (id {proto_id}). "
        f"Expected for this vehicle: {vehicle.get('expected_protocol') or 'autodetect'} "
        "(autodetect is authoritative).",
        flush=True,
    )
    return conn


def safe_query(conn: "obd.OBD", cmd, force: bool = False):
    assert_read_only(cmd)
    return conn.query(cmd, force=force)


def live_commands(conn: "obd.OBD") -> list:
    supported = list(conn.supported_commands)
    live = []
    for cmd in supported:
        if is_forbidden(cmd):
            continue
        if getattr(cmd, "mode", None) != 1:
            continue
        if cmd.name in SKIP_LIVE_NAMES:
            continue
        live.append(cmd)
    rank = {name: i for i, name in enumerate(config.PRIORITY_LIVE)}
    live.sort(key=lambda c: (rank.get(c.name, 1000), c.name))
    return live


def response_value(resp) -> Any:
    if resp is None or resp.is_null():
        return None
    return resp.value


def collect_live(conn: "obd.OBD", commands: list) -> dict[str, Any]:
    row: dict[str, Any] = {}
    units: dict[str, str] = {}
    for cmd in commands:
        try:
            resp = safe_query(conn, cmd)
        except Exception as exc:
            row[cmd.name] = None
            row[f"{cmd.name}__error"] = str(exc)
            continue
        value = response_value(resp)
        row[cmd.name] = value
        u = unit_str(value)
        if u:
            units[cmd.name] = u
    return row, units


def dtcs_from(resp) -> list[dict]:
    value = response_value(resp)
    if not value:
        return []
    out = []
    for item in value:
        if isinstance(item, (list, tuple)) and item:
            code = str(item[0])
            desc = str(item[1]) if len(item) > 1 else ""
            out.append({"code": code, "description": desc})
        else:
            out.append({"code": str(item), "description": ""})
    return out


def status_to_dict(status: Any) -> dict:
    if status is None:
        return {}
    monitors = []
    # python-OBD 0.7.3's status decoder writes a reserved SPARK/COMPRESSION
    # test slot as __dict__[None]. Skip non-string keys.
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
        monitors.append({
            "name": name,
            "available": bool(available),
            "complete": bool(complete),
            "excluded_from_repair_flags": bool(
                name in config.CATALYST_READINESS_NAMES or "CATALYST" in name.upper()
            ),
        })
    return {
        "MIL": bool(getattr(status, "MIL", False)),
        "DTC_count": int(getattr(status, "DTC_count", 0) or 0),
        "ignition_type": getattr(status, "ignition_type", ""),
        "monitors": monitors,
    }


def monitor_to_tests(cmd, resp) -> list[dict]:
    tests = []
    value = response_value(resp)
    raw_hex = None
    if resp is not None and getattr(resp, "messages", None):
        try:
            chunks = []
            for msg in resp.messages:
                data = getattr(msg, "data", None)
                if data:
                    chunks.append(bytes(data).hex())
            raw_hex = " ".join(chunks) if chunks else None
        except Exception:
            raw_hex = None
    if isinstance(value, Monitor) or (value is not None and hasattr(value, "tests")):
        for test in value.tests:
            tests.append({
                "format": "sae_mid",
                "parent": cmd.name,
                "parent_desc": cmd.desc,
                "tid": test.tid,
                "name": test.name,
                "desc": test.desc,
                "value": jsonify(test.value),
                "min": jsonify(test.min),
                "max": jsonify(test.max),
                "passed": bool(test.passed),
                "raw_hex": raw_hex,
            })
        if not tests and raw_hex:
            tests.append({
                "format": "sae_mid",
                "parent": cmd.name,
                "parent_desc": cmd.desc,
                "tid": None,
                "name": cmd.name,
                "desc": cmd.desc,
                "value": None,
                "min": None,
                "max": None,
                "passed": None,
                "raw_hex": raw_hex,
                "note": "No decoded tests; raw payload kept.",
            })
        return tests
    # Unexpected shape: keep raw, and try legacy unpack if we can get bytes.
    payload = b""
    if resp is not None and getattr(resp, "messages", None):
        for msg in resp.messages:
            data = getattr(msg, "data", None)
            if data:
                # drop mode byte if present
                payload += bytes(data[1:] if len(data) > 1 else data)
    if payload and len(payload) >= 8:
        legacy = parse_mode06_legacy(payload)
        for item in legacy:
            item["parent"] = cmd.name
            item["parent_desc"] = cmd.desc
        if legacy:
            return legacy
    if raw_hex or value is not None:
        tests.append({
            "format": "raw",
            "parent": cmd.name,
            "parent_desc": cmd.desc,
            "tid": None,
            "name": cmd.name,
            "desc": cmd.desc,
            "value": jsonify(value),
            "min": None,
            "max": None,
            "passed": None,
            "raw_hex": raw_hex,
        })
    return tests



def is_non_can_protocol(conn: "obd.OBD") -> bool:
    pid = str(conn.protocol_id() or "").strip().upper()
    name = (conn.protocol_name() or "").upper()
    if pid in {"1", "2", "3", "4", "5"}:
        return True
    return any(s in name for s in ("ISO 9141", "ISO 14230", "KWP", "J1850"))


def _mode06_raw_response(resp) -> tuple[Optional[str], bytes]:
    raw_parts = []
    data = bytearray()
    if resp is None or not getattr(resp, "messages", None):
        return None, b""
    for msg in resp.messages:
        if hasattr(msg, "raw"):
            try:
                raw_parts.append(msg.raw())
            except Exception:
                pass
        d = getattr(msg, "data", None)
        if d:
            data.extend(bytes(d))
        for fr in getattr(msg, "frames", []) or []:
            if getattr(fr, "raw", None):
                raw_parts.append(str(fr.raw))
    # unique, keep order
    seen = set()
    lines = []
    for part in raw_parts:
        if part not in seen:
            seen.add(part)
            lines.append(part)
    return ("\n".join(lines) if lines else None), bytes(data)


def query_legacy_mode06_tid(conn: "obd.OBD", tid: int, spaced: bool = False):
    """Send a single read-only Mode 06 TID request and parse the reply."""
    wire = mode06_wire(tid, spaced=spaced)
    if not is_safe_mode06_wire(wire):
        raise RuntimeError(f"Refusing unsafe Mode 06 request {wire!r}")
    compact = wire.replace(" ", "")
    cmd = OBDCommand(
        f"MODE06_{tid:02X}",
        f"Legacy Mode 06 TID 0x{tid:02X}",
        compact.encode("ascii"),
        0,
        lambda messages: messages,
        ecu=obd.ECU.ALL,
        fast=False,
    )
    resp = safe_query(conn, cmd, force=True)
    raw_text, data = _mode06_raw_response(resp)
    parsed = parse_mode06_response(raw_text, data or None)
    parsed["tid"] = tid
    parsed["wire"] = wire
    parsed["parent"] = cmd.name
    parsed["parent_desc"] = cmd.desc
    return parsed


def collect_mode06_legacy(conn: "obd.OBD", on_error=None) -> list[dict]:
    """Pre-CAN Mode 06: TID $00 bitmap, then supported (or 01-20) TIDs."""
    tests: list[dict] = []
    supported: list[int] = []

    def record(parsed: dict, fallback_name: str):
        parsed_tests = parsed.get("tests") or []
        if parsed_tests:
            for item in parsed_tests:
                item.setdefault("parent", parsed.get("parent"))
                item.setdefault("parent_desc", parsed.get("parent_desc"))
                item["elm_status"] = parsed.get("elm_status")
                item["wire"] = parsed.get("wire")
                if not item.get("raw_hex"):
                    item["raw_hex"] = parsed.get("raw_hex")
                tests.append(item)
            return
        tests.append({
            "format": "legacy_iso9141",
            "parent": parsed.get("parent"),
            "parent_desc": parsed.get("parent_desc"),
            "tid": parsed.get("tid"),
            "cid": None,
            "name": fallback_name,
            "desc": parsed.get("parent_desc") or fallback_name,
            "value": None,
            "min": None,
            "max": None,
            "passed": None,
            "elm_status": parsed.get("elm_status"),
            "wire": parsed.get("wire"),
            "raw_text": parsed.get("raw_text"),
            "raw_hex": parsed.get("raw_hex"),
            "note": (
                "No Mode 06 data in this reply "
                f"({parsed.get('elm_status') or 'empty'})."
            ),
        })

    def ask(tid: int) -> dict:
        try:
            parsed = query_legacy_mode06_tid(conn, tid, spaced=False)
        except Exception as exc:
            tb = traceback.format_exc()
            if on_error:
                on_error(f"snapshot section 'mode06' TID 0x{tid:02X} failed: {exc}\n{tb}")
            return {
                "tid": tid,
                "wire": mode06_wire(tid),
                "parent": f"MODE06_{tid:02X}",
                "parent_desc": f"Legacy Mode 06 TID 0x{tid:02X}",
                "elm_status": "error",
                "raw_text": str(exc),
                "tests": [],
                "error": str(exc),
                "traceback": tb,
            }
        # Retry with a spaced request if the adapter bounced the compact form.
        if parsed.get("elm_status") == "?":
            try:
                spaced = query_legacy_mode06_tid(conn, tid, spaced=True)
                if spaced.get("elm_status") != "?":
                    return spaced
            except Exception:
                pass
        return parsed

    # 1) Supported-TID bitmaps (SAE J1979 non-CAN).
    for bt in BITMAP_TIDS:
        parsed = ask(bt)
        record(parsed, f"MODE06_{bt:02X}")
        supported.extend(parsed.get("supported_tids") or [])
        # If the first bitmap is empty/NO DATA/?, later bitmaps are unlikely.
        if bt == 0x00 and not (parsed.get("supported_tids") or parsed.get("elm_status") == "data"):
            break
        if bt != 0x00 and not parsed.get("supported_tids") and parsed.get("elm_status") != "data":
            break

    # 2) Request each supported TID. If the ECU gave no bitmap, walk 0x01-0x20.
    if supported:
        to_ask = tids_to_probe(supported)
    else:
        to_ask = list(range(0x01, 0x21))

    consecutive_empty = 0
    for tid in to_ask:
        parsed = ask(tid)
        record(parsed, f"MODE06_{tid:02X}")
        has_data = bool(parsed.get("tests") or parsed.get("elm_status") == "data")
        if has_data:
            consecutive_empty = 0
        else:
            consecutive_empty += 1
            # Keep going through a full 01-20 walk so a live test can see
            # which TIDs the ECU actually answers; do not abort on '?'.
    return tests


def collect_mode06(conn: "obd.OBD", on_error=None) -> list[dict]:
    tests: list[dict] = []
    # 1) python-OBD decoded monitors that the ECU listed as supported.
    mid_cmds = []
    for cmd in conn.supported_commands:
        try:
            if getattr(cmd, "mode", None) != 6:
                continue
            if is_forbidden(cmd) or is_unknown(cmd):
                continue
            if (cmd.name or "").startswith("MIDS_"):
                continue
            mid_cmds.append(cmd)
        except Exception as exc:
            if on_error:
                on_error(f"snapshot section 'mode06' skipped a command: {exc}\n{traceback.format_exc()}")
            continue
    mid_cmds.sort(key=lambda c: (
        c.pid if getattr(c, "pid", None) is not None else 999,
        c.name or "",
    ))
    queried = set()
    for cmd in mid_cmds:
        wire = command_wire(cmd)
        if not wire:
            continue
        queried.add(wire)
        try:
            resp = safe_query(conn, cmd)
            tests.extend(monitor_to_tests(cmd, resp))
        except Exception as exc:
            tb = traceback.format_exc()
            tests.append({
                "format": "error",
                "parent": getattr(cmd, "name", None),
                "name": getattr(cmd, "name", None),
                "desc": getattr(cmd, "desc", None),
                "error": str(exc),
                "traceback": tb,
            })
            if on_error:
                on_error(f"snapshot section 'mode06' MID {getattr(cmd, 'name', wire)} failed: {exc}\n{tb}")
            continue

    # 2) Pre-CAN (ISO 9141 / KWP / J1850): SAE J1979 TID bitmap + TID/CID
    #    records. Also used as a fallback when CAN-style MIDs returned nothing.
    decoded = any(
        t.get("value") is not None and t.get("format") not in ("raw", "error")
        or (t.get("raw_hex") and t.get("format") == "sae_mid")
        for t in tests
    )
    if is_non_can_protocol(conn) or not decoded:
        tests.extend(collect_mode06_legacy(conn, on_error=on_error))
    return tests


def collect_freeze_frame(conn: "obd.OBD", on_error=None) -> dict[str, Any]:
    frame: dict[str, Any] = {}
    commands = []
    for cmd in conn.supported_commands:
        try:
            if is_forbidden(cmd):
                continue
            if getattr(cmd, "mode", None) != 2:
                continue
            if (getattr(cmd, "name", None) or "").startswith("DTC_PIDS"):
                continue
            commands.append(cmd)
        except Exception as exc:
            if on_error:
                on_error(f"snapshot section 'freeze_frame' skipped a command: {exc}\n{traceback.format_exc()}")
            continue
    commands.sort(key=lambda c: c.name or "")
    for cmd in commands:
        try:
            resp = safe_query(conn, cmd)
        except Exception as exc:
            tb = traceback.format_exc()
            frame[cmd.name or "unknown"] = {"error": str(exc), "traceback": tb}
            if on_error:
                on_error(f"snapshot section 'freeze_frame' {cmd.name} failed: {exc}\n{tb}")
            continue
        value = response_value(resp)
        if value is None:
            continue
        cell = jsonify(value)
        u = unit_str(value)
        frame[cmd.name] = {"value": cell, "unit": u, "desc": cmd.desc}
    return frame


def run_snapshot_section(section: str, fn, default, errors: list, on_error=None):
    """Run one snapshot subsection; record an error and keep going on failure."""
    try:
        return fn()
    except Exception as exc:
        tb = traceback.format_exc()
        errors.append({"section": section, "error": str(exc), "traceback": tb})
        if on_error:
            on_error(f"snapshot section {section!r} failed: {exc}\n{tb}")
        if isinstance(default, dict):
            out = dict(default)
            out["error"] = str(exc)
            out["traceback"] = tb
            return out
        return default


def collect_snapshot(conn: "obd.OBD", vehicle: dict, on_error=None) -> dict[str, Any]:
    now = local_now()
    public = config.vehicle_public(vehicle)
    errors: list[dict] = []
    snap: dict[str, Any] = {
        "captured_at": now.isoformat(timespec="seconds"),
        "timezone": now.tzname() or str(now.tzinfo),
        "vehicle": public,
        "vehicle_yaml": public,
        "vehicle_yaml_path": vehicle.get("_path"),
        "adapter": {
            "port": None,
            "protocol": conn.protocol_name(),
            "protocol_id": conn.protocol_id(),
            "status": str(conn.status()),
        },
        "vin": None,
        "calibration_id": None,
        "cvn": None,
        "supported_mode01": [],
        "dtcs": {"stored": [], "pending": [], "permanent": [], "note": (
            "DTCs are emissions codes and do not, by themselves, identify "
            "needed repairs. Catalyst-related codes may be disabled in this ECU."
        )},
        "freeze_frame": {},
        "readiness": {},
        "mode06": [],
        "errors": errors,
    }

    def maybe(name: str, force: bool = False):
        cmd = obd.commands[name] if name in obd.commands else None
        if cmd is None or is_forbidden(cmd):
            return None
        return safe_query(conn, cmd, force=force)

    def decode_ident(value):
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray)):
            return value.decode("ascii", "replace").strip().strip("\x00")
        return str(value).strip()

    snap["supported_mode01"] = run_snapshot_section(
        "supported_mode01",
        lambda: [
            {"name": c.name, "pid": command_wire(c), "desc": c.desc}
            for c in live_commands(conn)
        ],
        [],
        errors,
        on_error,
    )

    def ident(key, cmd_name):
        def _run():
            resp = maybe(cmd_name, force=True)
            snap[key] = decode_ident(response_value(resp))
            return snap[key]
        run_snapshot_section(key, _run, None, errors, on_error)

    ident("vin", "VIN")
    ident("calibration_id", "CALIBRATION_ID")
    ident("cvn", "CVN")

    def elm_info():
        elm_ver = maybe("ELM_VERSION")
        if response_value(elm_ver) is not None:
            snap["adapter"]["elm_version"] = str(response_value(elm_ver))
        elm_v = maybe("ELM_VOLTAGE")
        if response_value(elm_v) is not None:
            snap["adapter"]["elm_voltage"] = jsonify(response_value(elm_v))
    run_snapshot_section("elm", elm_info, None, errors, on_error)

    def dtcs_stored():
        snap["dtcs"]["stored"] = dtcs_from(maybe("GET_DTC", force=True))
    def dtcs_pending():
        snap["dtcs"]["pending"] = dtcs_from(maybe("GET_CURRENT_DTC", force=True))
    def dtcs_permanent():
        snap["dtcs"]["permanent"] = dtcs_from(safe_query(conn, GET_PERM_DTC, force=True))
    run_snapshot_section("dtcs_stored", dtcs_stored, None, errors, on_error)
    run_snapshot_section("dtcs_pending", dtcs_pending, None, errors, on_error)
    run_snapshot_section("dtcs_permanent", dtcs_permanent, None, errors, on_error)

    def readiness():
        status_resp = maybe("STATUS", force=True)
        snap["readiness"] = status_to_dict(response_value(status_resp))
    def readiness_cycle():
        cycle_resp = maybe("STATUS_DRIVE_CYCLE", force=True)
        cycle_val = response_value(cycle_resp)
        if cycle_val is not None:
            snap["readiness_this_drive_cycle"] = status_to_dict(cycle_val)
    run_snapshot_section("readiness", readiness, {}, errors, on_error)
    run_snapshot_section("readiness_this_drive_cycle", readiness_cycle, None, errors, on_error)

    snap["freeze_frame"] = run_snapshot_section(
        "freeze_frame",
        lambda: collect_freeze_frame(conn, on_error=on_error),
        {},
        errors,
        on_error,
    )
    snap["mode06"] = run_snapshot_section(
        "mode06",
        lambda: collect_mode06(conn, on_error=on_error),
        [],
        errors,
        on_error,
    )
    return snap


def write_snapshot(path: Path, snap: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(snap, indent=2, default=str)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    # Durable write so a mid-drive disconnect keeps the latest snapshot.
    with open(path, "rb") as fh:
        os.fsync(fh.fileno())


def status_line(row: dict[str, Any], n: int, hz: float, csv_path: Path, connected: bool) -> str:
    def num(name, digits=1, suffix=""):
        v = magnitude(row.get(name))
        if v is None:
            return "--"
        try:
            return f"{float(v):.{digits}f}{suffix}"
        except (TypeError, ValueError):
            return str(v)

    def trim(name):
        v = magnitude(row.get(name))
        if v is None:
            return "--"
        try:
            return f"{float(v):+.1f}%"
        except (TypeError, ValueError):
            return str(v)

    speed = magnitude(row.get("SPEED"))
    speed_txt = "--"
    if speed is not None:
        try:
            # python-OBD reports kph; also show mph for a US driver.
            kph = float(speed)
            speed_txt = f"{kph * 0.621371:.0f}mph"
        except (TypeError, ValueError):
            speed_txt = str(speed)

    ect = magnitude(row.get("COOLANT_TEMP"))
    ect_txt = "--"
    if ect is not None:
        try:
            c = float(ect)
            ect_txt = f"{c * 9 / 5 + 32:.0f}F"
        except (TypeError, ValueError):
            ect_txt = str(ect)

    state = "LIVE" if connected else "RECONNECTING"
    fuel = row.get("FUEL_STATUS")
    fuel_txt = ""
    if fuel:
        fuel_txt = csv_cell(fuel)
        if len(fuel_txt) > 32:
            fuel_txt = fuel_txt[:29] + "..."
        fuel_txt = "  " + fuel_txt

    return (
        f"[{state}] {num('RPM', 0)} rpm  {speed_txt}  load {num('ENGINE_LOAD', 0)}%  "
        f"STFT1 {trim('SHORT_FUEL_TRIM_1')}  LTFT1 {trim('LONG_FUEL_TRIM_1')}  "
        f"STFT2 {trim('SHORT_FUEL_TRIM_2')}  LTFT2 {trim('LONG_FUEL_TRIM_2')}  "
        f"ECT {ect_txt}  batt {num('CONTROL_MODULE_VOLTAGE', 1)}V  "
        f"{hz:.2f} Hz  n={n}  {csv_path.name}{fuel_txt}"
    )


def open_csv(path: Path, fieldnames: list[str], units: dict[str, str], vehicle: dict) -> tuple:
    new = not path.exists() or path.stat().st_size == 0
    fh = path.open("a", newline="", encoding="utf-8", buffering=1)
    if new:
        unit_bits = ", ".join(f"{k}={v}" for k, v in units.items())
        title = config.vehicle_title(vehicle)
        notes = (vehicle.get("notes") or "").replace("\n", " ").strip()
        fh.write(f"# vehicle={title}\n")
        if vehicle.get("_path"):
            fh.write(f"# vehicle_yaml={vehicle.get('_path')}\n")
        if notes:
            fh.write(f"# notes={notes}\n")
        fh.write("# units are OBD-native (temps degC, speed kph, trims percent, MAF g/s).\n")
        if unit_bits:
            fh.write(f"# units: {unit_bits}\n")
        fh.flush()
    writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
    if new:
        writer.writeheader()
        fh.flush()
        os.fsync(fh.fileno())
    return fh, writer


def write_row(fh, writer, fieldnames, row: dict[str, Any]) -> None:
    out = {name: csv_cell(row.get(name)) for name in fieldnames}
    writer.writerow(out)
    fh.flush()
    os.fsync(fh.fileno())


def session_log(path: Path, message: str) -> None:
    ts = local_now().isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{ts}  {message}\n")
        fh.flush()
        os.fsync(fh.fileno())


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Offline read-only OBD-II logger. Vehicle details come from vehicle.yaml."
    )
    p.add_argument("--port", help="Serial device (default: OBDLink EX by-id path).")
    p.add_argument("--out-dir", type=Path, default=config.LOG_DIR, help="Log directory.")
    p.add_argument(
        "--vehicle",
        type=Path,
        default=None,
        help="Path to a vehicle YAML file (default: ~/ecu-dump/vehicle.yaml).",
    )
    p.add_argument(
        "--snapshot-interval",
        type=int,
        default=config.SNAPSHOT_INTERVAL_SEC,
        help="Seconds between snapshot refreshes (default 300).",
    )
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        vehicle = config.load_vehicle(args.vehicle)
    except config.VehicleConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    port = resolve_port(args.port)
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    started = local_now()
    prefix = config.session_prefix(vehicle, started)
    csv_path = out_dir / f"{prefix}_live.csv"
    snap_path = out_dir / f"{prefix}_snapshot.json"
    log_path = out_dir / f"{prefix}_session.log"

    print(f"{config.vehicle_title(vehicle)}  —  read-only dump")
    print(f"  live CSV : {csv_path}")
    print(f"  snapshot : {snap_path}")
    print(f"  session  : {log_path}")
    print(f"  Stop with Ctrl-C. Files flush after every sample.")
    session_log(log_path, f"session start, port={port}, vehicle={vehicle.get('_path')}")

    access_err = check_port_access(port)
    if access_err:
        print(access_err, file=sys.stderr)
        session_log(log_path, f"port check failed: {access_err}")
        # Keep going into the reconnect loop only if the node exists but we
        # lack permission? No — permission will not fix itself mid-run.
        if not port.exists() or not os.access(port, os.R_OK | os.W_OK):
            return 2

    stop = {"flag": False}

    def _handle_stop(signum, _frame):
        stop["flag"] = True
        # Second Ctrl-C exits immediately.
        signal.signal(signum, signal.SIG_DFL)

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    conn = None
    commands: list = []
    fieldnames: list[str] = []
    csv_fh = None
    writer = None
    units: dict[str, str] = {}
    n = 0
    last_snap = 0.0
    hz = 0.0
    delay_i = 0
    cycle_t0 = time.monotonic()

    try:
        while not stop["flag"]:
            if conn is None or not conn.is_connected():
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                    session_log(log_path, "connection lost, will retry")
                    print()  # keep the last status line
                access_err = check_port_access(port)
                if access_err:
                    print(access_err, file=sys.stderr)
                    time.sleep(RECONNECT_DELAYS[min(delay_i, len(RECONNECT_DELAYS) - 1)])
                    delay_i += 1
                    continue
                conn = connect(port, vehicle)
                if conn is None:
                    wait = RECONNECT_DELAYS[min(delay_i, len(RECONNECT_DELAYS) - 1)]
                    print(f"  Retrying in {wait}s...", flush=True)
                    session_log(log_path, f"connect failed, retry in {wait}s")
                    # Sleep in short slices so Ctrl-C stays responsive.
                    until = time.monotonic() + wait
                    while time.monotonic() < until and not stop["flag"]:
                        time.sleep(0.2)
                    delay_i += 1
                    continue
                delay_i = 0
                commands = live_commands(conn)
                session_log(
                    log_path,
                    f"connected protocol={conn.protocol_name()!r} "
                    f"id={conn.protocol_id()} live_pids={len(commands)}",
                )
                print(f"  Live Mode 01 PIDs to log: {len(commands)}", flush=True)
                try:
                    snap = collect_snapshot(conn, vehicle, on_error=lambda m: session_log(log_path, m))
                    snap["adapter"]["port"] = str(port)
                    write_snapshot(snap_path, snap)
                    last_snap = time.monotonic()
                    session_log(log_path, f"snapshot written ({len(snap.get('mode06') or [])} Mode 06 tests)")
                except Exception as exc:
                    session_log(log_path, f"snapshot failed: {exc}\n{traceback.format_exc()}")
                    print(f"  Snapshot failed: {exc}", flush=True)
                continue

            t0 = time.monotonic()
            try:
                row_vals, discovered_units = collect_live(conn, commands)
            except Exception as exc:
                session_log(log_path, f"live query failed: {exc}")
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                continue

            now = local_now()
            elapsed = (now - started).total_seconds()
            cycle = time.monotonic() - t0
            hz = 1.0 / cycle if cycle > 0 else 0.0
            units.update(discovered_units)
            n += 1
            row = {
                "timestamp": now.isoformat(timespec="milliseconds"),
                "elapsed_s": f"{elapsed:.3f}",
                "connected": "1",
                "sample_hz": f"{hz:.3f}",
            }
            row.update(row_vals)

            if writer is None:
                fieldnames = [
                    "timestamp",
                    "elapsed_s",
                    "connected",
                    "sample_hz",
                ] + [c.name for c in commands]
                csv_fh, writer = open_csv(csv_path, fieldnames, units, vehicle)

            write_row(csv_fh, writer, fieldnames, row)
            line = status_line(row, n, hz, csv_path, connected=True)
            sys.stdout.write("\r\033[K" + line)
            sys.stdout.flush()

            if time.monotonic() - last_snap >= args.snapshot_interval:
                try:
                    snap = collect_snapshot(conn, vehicle, on_error=lambda m: session_log(log_path, m))
                    snap["adapter"]["port"] = str(port)
                    snap["live_samples"] = n
                    write_snapshot(snap_path, snap)
                    last_snap = time.monotonic()
                    session_log(log_path, f"snapshot refresh at n={n}")
                except Exception as exc:
                    session_log(log_path, f"snapshot refresh failed: {exc}\n{traceback.format_exc()}")

            # If the last cycle took a long time, do not add extra sleep.
            # ISO 9141 will naturally pace us.

        print("\nStopping...", flush=True)
        session_log(log_path, f"stop requested, samples={n}")
        if conn is not None and conn.is_connected():
            try:
                snap = collect_snapshot(conn, vehicle, on_error=lambda m: session_log(log_path, m))
                snap["adapter"]["port"] = str(port)
                snap["live_samples"] = n
                write_snapshot(snap_path, snap)
                session_log(log_path, "final snapshot written")
            except Exception as exc:
                session_log(log_path, f"final snapshot failed: {exc}\n{traceback.format_exc()}")
        return 0
    finally:
        if csv_fh is not None:
            try:
                csv_fh.flush()
                os.fsync(csv_fh.fileno())
                csv_fh.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        session_log(log_path, "session end")
        print(f"Logs saved under {out_dir}", flush=True)
        if csv_path.exists():
            print(f"  {csv_path}")
        if snap_path.exists():
            print(f"  {snap_path}")
            print(f"Analyze with: {config.VENV_PYTHON} {config.ROOT / 'analyze.py'} {csv_path}")


if __name__ == "__main__":
    sys.exit(main())
