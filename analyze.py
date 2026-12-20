#!/usr/bin/env python3
"""Offline analysis of a grey 2004 Maxima dump, focused on needed repairs.

DTCs are treated as emissions context only. Catalyst Mode 06 tests and
catalyst readiness are excluded from repair flags (converters are gutted
and those codes are disabled). Downstream O2 mirroring upstream is
expected, not a fault. Upstream O2 and fuel trims are the priority.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
from mode06_legacy import redecode_snapshot_mode06
from util import (
    exclude_from_repair_flags,
    is_catalyst_readiness,
    limit_flags,
    magnitude,
)


def resolve_vehicle(snap: dict, vehicle_path: Optional[Path] = None) -> dict:
    """Prefer vehicle details stored in the snapshot; fall back to YAML."""
    for key in ("vehicle", "vehicle_yaml"):
        block = snap.get(key)
        if isinstance(block, dict) and block:
            return block
    path = vehicle_path or config.DEFAULT_VEHICLE_PATH
    if path and Path(path).exists():
        try:
            return config.vehicle_public(config.load_vehicle(path))
        except config.VehicleConfigError:
            return {}
    return {}


def cats_gutted(vehicle: dict) -> bool:
    if vehicle.get("cats_gutted") is not None:
        return bool(vehicle.get("cats_gutted"))
    if vehicle.get("cats_codes_disabled"):
        return True
    notes = (vehicle.get("notes") or "").lower()
    return "gutted" in notes


def _float(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return float(v)
    if isinstance(v, dict) and "value" in v:
        return _float(v["value"])
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _plain(v: Any) -> Any:
    if isinstance(v, dict) and "value" in v:
        return v["value"]
    return v


def load_csv(path: Path) -> tuple[list[dict], list[str]]:
    comments = []
    rows = []
    with path.open(encoding="utf-8") as fh:
        data_lines = []
        for line in fh:
            if line.startswith("#"):
                comments.append(line[1:].strip())
            else:
                data_lines.append(line)
    reader = csv.DictReader(data_lines)
    for row in reader:
        rows.append(row)
    return rows, comments


def load_snapshot(path: Optional[Path]) -> dict:
    if path is None or not path.exists():
        return {}
    snap = json.loads(path.read_text(encoding="utf-8"))
    # Snapshots saved before the 6-byte non-CAN decoder existed kept the raw
    # replies but marked them "No Mode 06 data". Decode them on load.
    if isinstance(snap.get("mode06"), list):
        snap["mode06"] = redecode_snapshot_mode06(snap["mode06"])
    return snap


def find_snapshot(csv_path: Path, explicit: Optional[Path]) -> Optional[Path]:
    if explicit:
        return explicit
    name = csv_path.name
    if name.endswith("_live.csv"):
        cand = csv_path.with_name(name.replace("_live.csv", "_snapshot.json"))
        if cand.exists():
            return cand
    # Any snapshot in the same directory with a matching prefix.
    stem = csv_path.stem.replace("_live", "")
    for p in sorted(csv_path.parent.glob(f"{stem}*_snapshot.json")):
        return p
    return None


def col(rows: list[dict], name: str) -> list[float]:
    vals = []
    for row in rows:
        v = _float(row.get(name))
        if v is not None:
            vals.append(v)
    return vals


def mean_or_none(vals: list[float]) -> Optional[float]:
    return statistics.mean(vals) if vals else None


def fmt(v: Optional[float], digits: int = 2, suffix: str = "") -> str:
    if v is None:
        return "n/a"
    return f"{v:.{digits}f}{suffix}"


def fmt_trim(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.1f}%"


def c_to_f(c: Optional[float]) -> Optional[float]:
    if c is None:
        return None
    return c * 9 / 5 + 32


def kph_to_mph(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    return v * 0.621371


def bin_label(edges: tuple, value: float, unit: str) -> str:
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        if lo <= value < hi:
            return f"{lo}–{hi} {unit}"
    return f">={edges[-1]} {unit}"


def trim_grid(rows: list[dict], trim_name: str) -> list[tuple[str, str, int, float, float]]:
    """(rpm_bin, load_bin, n, mean, stdev) for a trim column."""
    buckets: dict[tuple[str, str], list[float]] = defaultdict(list)
    for row in rows:
        rpm = _float(row.get("RPM"))
        load = _float(row.get("ENGINE_LOAD"))
        trim = _float(row.get(trim_name))
        if rpm is None or load is None or trim is None:
            continue
        buckets[(bin_label(config.RPM_BINS, rpm, "rpm"),
                 bin_label(config.LOAD_BINS, load, "% load"))].append(trim)
    out = []
    for key in sorted(buckets, key=lambda k: (k[0], k[1])):
        vals = buckets[key]
        st = statistics.stdev(vals) if len(vals) > 1 else 0.0
        out.append((key[0], key[1], len(vals), statistics.mean(vals), st))
    return out


def crossings(vals: list[float], threshold: float) -> int:
    if len(vals) < 2:
        return 0
    n = 0
    prev = vals[0]
    for v in vals[1:]:
        if (prev - threshold) * (v - threshold) < 0:
            n += 1
        prev = v
    return n


def pearson(xs: list[float], ys: list[float]) -> Optional[float]:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    denx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    deny = math.sqrt(sum((y - my) ** 2 for y in ys))
    if denx == 0 or deny == 0:
        return None
    return num / (denx * deny)


def paired(rows: list[dict], a: str, b: str) -> tuple[list[float], list[float]]:
    xs, ys = [], []
    for row in rows:
        va, vb = _float(row.get(a)), _float(row.get(b))
        if va is not None and vb is not None:
            xs.append(va)
            ys.append(vb)
    return xs, ys


def describe_o2(name: str, vals: list[float], elapsed: Optional[float]) -> dict:
    if not vals:
        return {"name": name, "n": 0}
    vmin, vmax = min(vals), max(vals)
    mid = 0.45  # typical narrowband switch threshold, volts
    # A/F / wideband sensors sit well above a narrowband mid or report lambda.
    looks_narrowband = 0.05 <= vmin <= 0.4 and 0.5 <= vmax <= 1.2
    looks_af_voltage = (0.8 <= statistics.mean(vals) <= 3.5) and (vmax - vmin) < 2.5 and not looks_narrowband
    xcount = crossings(vals, mid) if looks_narrowband else crossings(vals, statistics.mean(vals))
    duration = elapsed if elapsed and elapsed > 0 else None
    freq = (xcount / 2.0 / duration) if duration else None
    return {
        "name": name,
        "n": len(vals),
        "mean": statistics.mean(vals),
        "stdev": statistics.stdev(vals) if len(vals) > 1 else 0.0,
        "min": vmin,
        "max": vmax,
        "range": vmax - vmin,
        "crossings": xcount,
        "switch_hz": freq,
        "looks_narrowband": looks_narrowband,
        "looks_af": looks_af_voltage or "WR_" in name or "CURRENT" in name or "EQUIV" in name,
    }


def trim_assessment(name: str, vals: list[float]) -> list[str]:
    notes = []
    if not vals:
        return [f"{name}: no data"]
    avg = statistics.mean(vals)
    abs_avg = abs(avg)
    if abs_avg >= 15:
        notes.append(
            f"{name} average {avg:+.1f}% is well outside a healthy ±10% window "
            f"(concern at ±15%). Look at MAF, intake leaks, fuel pressure, or injectors."
        )
    elif abs_avg >= 10:
        notes.append(
            f"{name} average {avg:+.1f}% is outside the typical ±10% window "
            f"and is worth investigating (MAF, vacuum leak, fuel delivery)."
        )
    elif abs_avg >= 7:
        notes.append(
            f"{name} average {avg:+.1f}% is slightly elevated (watch; not by itself a repair call)."
        )
    else:
        notes.append(f"{name} average {avg:+.1f}% is within a typical ±7–10% window.")
    return notes


def bank_imbalance(b1: list[float], b2: list[float], label: str) -> Optional[str]:
    if not b1 or not b2:
        return None
    d = statistics.mean(b1) - statistics.mean(b2)
    if abs(d) >= 8:
        return (
            f"{label} bank-to-bank difference is {d:+.1f}% (bank 1 minus bank 2). "
            f"A split this large often points to a bank-specific leak, injector, or "
            f"upstream O2/A/F issue rather than a shared MAF/fuel-pressure problem."
        )
    if abs(d) >= 5:
        return (
            f"{label} bank-to-bank difference is {d:+.1f}%. Worth watching; not a strong flag."
        )
    return f"{label} bank-to-bank difference is {d:+.1f}% (banks agree)."


def analyze_trims(rows: list[dict]) -> list[str]:
    lines = ["FUEL TRIMS (priority)", "---------------------"]
    names = [
        "SHORT_FUEL_TRIM_1",
        "LONG_FUEL_TRIM_1",
        "SHORT_FUEL_TRIM_2",
        "LONG_FUEL_TRIM_2",
    ]
    present = [n for n in names if col(rows, n)]
    if not present:
        lines.append("No fuel-trim columns found in this log.")
        return lines
    for n in present:
        vals = col(rows, n)
        lines.append(
            f"  {n}: n={len(vals)}  mean={fmt_trim(mean_or_none(vals))}  "
            f"min={fmt_trim(min(vals) if vals else None)}  "
            f"max={fmt_trim(max(vals) if vals else None)}"
        )
    lines.append("")
    for n in present:
        for note in trim_assessment(n, col(rows, n)):
            lines.append("  " + note)
    imb_lt = bank_imbalance(col(rows, "LONG_FUEL_TRIM_1"), col(rows, "LONG_FUEL_TRIM_2"), "LTFT")
    imb_st = bank_imbalance(col(rows, "SHORT_FUEL_TRIM_1"), col(rows, "SHORT_FUEL_TRIM_2"), "STFT")
    if imb_lt:
        lines.append("  " + imb_lt)
    if imb_st:
        lines.append("  " + imb_st)
    lines.append("")
    lines.append("  Averages by RPM and calculated load (only bins with samples):")
    header = f"    {'RPM':<16} {'Load':<14} {'n':>5}  STFT1    LTFT1    STFT2    LTFT2"
    lines.append(header)
    # Union of bins across the four trims.
    grids = {n: {(a, b): (cnt, mu) for a, b, cnt, mu, _ in trim_grid(rows, n)} for n in names}
    keys = sorted({k for g in grids.values() for k in g})
    if not keys:
        lines.append("    (not enough rows with RPM, load, and trim together)")
    for key in keys:
        def cell(n):
            item = grids[n].get(key)
            return f"{item[1]:+6.1f}%" if item else "    n/a"
        n_used = max((grids[n][key][0] for n in names if key in grids[n]), default=0)
        lines.append(f"    {key[0]:<16} {key[1]:<14} {n_used:>5}  {cell('SHORT_FUEL_TRIM_1')} {cell('LONG_FUEL_TRIM_1')} {cell('SHORT_FUEL_TRIM_2')} {cell('LONG_FUEL_TRIM_2')}")
    return lines


def analyze_o2(rows: list[dict], elapsed: Optional[float], vehicle: Optional[dict] = None) -> list[str]:
    lines = ["UPSTREAM O2 / A/F (priority)", "------------------------------"]
    up_names = [n for n in config.UPSTREAM_O2 if col(rows, n)]
    down_names = [n for n in config.DOWNSTREAM_O2 if col(rows, n)]
    if not up_names and not down_names:
        # Fall back to any O2-like columns actually present.
        for key in rows[0].keys() if rows else []:
            if key.startswith("O2_") or "WR_" in key or "O2_TRIM" in key:
                if "S2" in key or "S4" in key or "O2_TRIM" in key:
                    down_names.append(key)
                else:
                    up_names.append(key)
    if not up_names:
        lines.append("No upstream O2 / A/F columns found. The 2004 Maxima VQ35DE uses")
        lines.append("air-fuel ratio sensors upstream; they may report as WR lambda/current")
        lines.append("or as a mid-band voltage rather than a switching 0–1 V signal.")
    for name in up_names:
        d = describe_o2(name, col(rows, name), elapsed)
        kind = "A/F or wideband-like" if d.get("looks_af") else ("narrowband-like" if d.get("looks_narrowband") else "unclassified")
        hz = fmt(d.get("switch_hz"), 2, " Hz") if d.get("switch_hz") is not None else "n/a"
        lines.append(
            f"  {name}: {kind}  mean={fmt(d.get('mean'), 3)}  "
            f"range={fmt(d.get('min'), 3)}–{fmt(d.get('max'), 3)}  "
            f"stdev={fmt(d.get('stdev'), 3)}  crossings={d.get('crossings', 0)}  "
            f"approx switch={hz}"
        )
        if d.get("looks_af"):
            lines.append(
                "    This does not look like a switching narrowband. On the VQ35DE the "
                "upstream sensors are A/F sensors; a fairly steady mid-range reading "
                "in closed loop is normal. A stuck-at-rail or completely flat signal "
                "would be a concern."
            )
            if d.get("range", 1) < 0.02 and d.get("n", 0) >= 30:
                lines.append(
                    "    FLAG: signal is almost perfectly flat over this log — "
                    "possible dead or unpowered upstream sensor, or no closed-loop dither."
                )
        elif d.get("looks_narrowband"):
            if d.get("switch_hz") is not None and d["switch_hz"] < 0.1 and d.get("n", 0) >= 30:
                lines.append(
                    "    FLAG: very little switching for a narrowband-style upstream sensor."
                )
            elif d.get("switch_hz") is not None and d["switch_hz"] > 0.3:
                lines.append("    Switching rate looks active (healthy closed-loop dither).")
    lines.append("")
    lines.append("DOWNSTREAM O2 (post-cat, sensor 2)")
    lines.append("----------------------------------")
    if cats_gutted(vehicle or {}):
        lines.append(
            "Catalytic converters on this car are gutted. Downstream sensors are"
        )
        lines.append(
            "expected to follow or 'mirror' upstream activity (or to switch if they"
        )
        lines.append(
            "are narrowband). That pattern is not a fault and is not used as a repair flag."
        )
    else:
        lines.append(
            "On a stock catalyst, a downstream narrowband is usually steadier than"
        )
        lines.append(
            "the upstream sensor. Strong mirroring can indicate a weak or missing cat."
        )
    if not down_names:
        lines.append("  No downstream O2 columns found in this log.")
    for name in down_names:
        d = describe_o2(name, col(rows, name), elapsed)
        hz = fmt(d.get("switch_hz"), 2, " Hz") if d.get("switch_hz") is not None else "n/a"
        lines.append(
            f"  {name}: mean={fmt(d.get('mean'), 3)}  "
            f"range={fmt(d.get('min'), 3)}–{fmt(d.get('max'), 3)}  "
            f"stdev={fmt(d.get('stdev'), 3)}  crossings={d.get('crossings', 0)}  "
            f"approx switch={hz}"
        )
    pairs = [
        ("O2_B1S1", "O2_B1S2", "bank 1"),
        ("O2_B2S1", "O2_B2S2", "bank 2"),
    ]
    for up, down, label in pairs:
        xs, ys = paired(rows, up, down)
        r = pearson(xs, ys)
        if r is None:
            continue
        if cats_gutted(vehicle or {}):
            if r >= 0.5:
                lines.append(
                    f"  {label}: downstream tracks upstream (correlation {r:+.2f}) — "
                    f"expected with gutted converters, not a fault."
                )
            elif r >= 0.2:
                lines.append(
                    f"  {label}: some downstream/upstream correlation ({r:+.2f}). "
                    f"Still consistent with gutted converters; not flagged."
                )
            else:
                lines.append(
                    f"  {label}: downstream does not strongly track the logged upstream "
                    f"voltage (correlation {r:+.2f}). That can still be normal when the "
                    f"upstream sensor is an A/F (voltage scale differs). Not flagged."
                )
        else:
            if r >= 0.5:
                lines.append(
                    f"  {label}: downstream tracks upstream (correlation {r:+.2f}) — "
                    f"on a stock cat this can indicate low catalyst efficiency."
                )
            elif r >= 0.2:
                lines.append(
                    f"  {label}: some downstream/upstream correlation ({r:+.2f})."
                )
            else:
                lines.append(
                    f"  {label}: downstream does not strongly track upstream "
                    f"(correlation {r:+.2f})."
                )
    return lines


def analyze_other(rows: list[dict]) -> list[str]:
    lines = ["OTHER LIVE SIGNALS", "-------------------"]
    rpm = col(rows, "RPM")
    speed = col(rows, "SPEED")
    load = col(rows, "ENGINE_LOAD")
    maf = col(rows, "MAF")
    ect = col(rows, "COOLANT_TEMP")
    iat = col(rows, "INTAKE_TEMP")
    adv = col(rows, "TIMING_ADVANCE")
    tps = col(rows, "THROTTLE_POS")
    volt = col(rows, "CONTROL_MODULE_VOLTAGE")
    lines.append(
        f"  RPM {fmt(mean_or_none(rpm), 0)} average "
        f"({fmt(min(rpm) if rpm else None, 0)}–{fmt(max(rpm) if rpm else None, 0)})"
    )
    if speed:
        lines.append(
            f"  Speed {fmt(kph_to_mph(mean_or_none(speed)), 1)} mph average "
            f"({fmt(kph_to_mph(min(speed)), 1)}–{fmt(kph_to_mph(max(speed)), 1)} mph); "
            f"logged in kph."
        )
    if load:
        lines.append(f"  Calculated load {fmt(mean_or_none(load), 1)}% average "
                     f"({fmt(min(load), 1)}–{fmt(max(load), 1)}%)")
    if maf:
        lines.append(f"  MAF {fmt(mean_or_none(maf), 2)} g/s average "
                     f"({fmt(min(maf), 2)}–{fmt(max(maf), 2)} g/s)")
        # Very rough sanity: a 3.5L V6 at idle is often ~3–7 g/s; at cruise more.
        if rpm and mean_or_none(rpm) and mean_or_none(rpm) < 900 and mean_or_none(maf) is not None:
            if mean_or_none(maf) < 1.5:
                lines.append("    FLAG: MAF looks very low for a 3.5L at idle — check the sensor and intake leaks.")
            elif mean_or_none(maf) > 12:
                lines.append("    FLAG: MAF looks high for idle — check for a stuck IAC/leak or a biased MAF.")
    if ect:
        last = ect[-1]
        lines.append(
            f"  Coolant {fmt(c_to_f(mean_or_none(ect)), 0)} F average, "
            f"last {fmt(c_to_f(last), 0)} F (logged in degC)."
        )
        if last < 70:
            lines.append("    Engine may not have reached full operating temperature in this log (ECT < 158 F).")
        elif last > 110:
            lines.append("    FLAG: coolant last reading is above 230 F — overheating risk.")
    if iat:
        lines.append(f"  Intake air {fmt(c_to_f(mean_or_none(iat)), 0)} F average.")
    if adv:
        lines.append(f"  Timing advance {fmt(mean_or_none(adv), 1)} deg average "
                     f"({fmt(min(adv), 1)}–{fmt(max(adv), 1)}).")
    if tps:
        lines.append(f"  Throttle {fmt(mean_or_none(tps), 1)}% average "
                     f"({fmt(min(tps), 1)}–{fmt(max(tps), 1)}%).")
    if volt:
        lines.append(f"  Module voltage {fmt(mean_or_none(volt), 2)} V "
                     f"({fmt(min(volt), 2)}–{fmt(max(volt), 2)} V).")
        if min(volt) < 12.0:
            lines.append("    FLAG: module voltage dropped below 12.0 V — check battery/alternator/grounds.")
        elif min(volt) < 12.4 and (not rpm or min(rpm) > 600):
            lines.append("    Module voltage sagged below 12.4 V while apparently running — charging system is worth a look.")
    fuel = [r.get("FUEL_STATUS") for r in rows if r.get("FUEL_STATUS")]
    if fuel:
        # Most common status string.
        counts: dict[str, int] = defaultdict(int)
        for item in fuel:
            counts[item] += 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])
        lines.append("  Fuel status: " + "; ".join(f"{k} ({v} samples)" for k, v in top[:4]))
        joined = " ".join(counts)
        if "system failure" in joined.lower():
            lines.append("    FLAG: ECU reported open loop due to system failure.")
    return lines


def mode06_numeric(field: Any) -> Optional[float]:
    return _float(_plain(field))


def analyze_mode06(snap: dict, vehicle: Optional[dict] = None) -> tuple[list[str], list[str]]:
    """Return (report lines, repair flag lines)."""
    lines = ["MODE 06 ON-BOARD TESTS", "-----------------------"]
    tests = snap.get("mode06") or []
    if not tests:
        lines.append("No Mode 06 results in the snapshot. The live log is still useful;")
        lines.append("re-run a dump once the adapter can talk to the ECU, or check the")
        lines.append("session log if a snapshot failed mid-drive.")
        return lines, []
    gutted = cats_gutted(vehicle or {})
    if gutted:
        lines.append(
            f"  {len(tests)} test record(s). Catalyst tests and downstream (sensor 2) "
        )
        lines.append(
            "  O2 performance tests are listed but excluded from repair flags "
            "(gutted converters). O2 heater and misfire tests are not excluded."
        )
    else:
        lines.append(f"  {len(tests)} test record(s).")
    flags = []
    shown = 0
    for test in tests:
        name = str(test.get("name") or test.get("parent") or "unknown")
        desc = str(test.get("desc") or test.get("parent_desc") or "")
        parent = test.get("parent") or ""
        value = mode06_numeric(test.get("value"))
        min_v = mode06_numeric(test.get("min"))
        max_v = mode06_numeric(test.get("max"))
        unit = ""
        if isinstance(test.get("value"), dict):
            unit = test["value"].get("unit") or ""
        unit = unit or test.get("unit") or ""
        unit_txt = f" {unit}" if unit else ""
        why = (
            exclude_from_repair_flags(name, desc, cats_gutted=gutted)
            or exclude_from_repair_flags(parent, test.get("parent_desc") or "", cats_gutted=gutted)
        )
        lf = limit_flags(value, min_v, max_v)
        passed = test.get("passed")
        status = "PASS" if passed else ("FAIL" if passed is False else "n/a")
        if lf and any(x.startswith("FAIL") for x in lf):
            status = "FAIL"
        elif lf:
            status = "/".join(lf)
        label = f"{parent + ' / ' if parent and parent != name else ''}{name}"
        if isinstance(test.get("value"), list) and test.get("unit") == "tid_list":
            tids = ", ".join(f"{int(t):02X}" for t in test["value"])
            line = f"  [bitmap] {label}: supported TIDs {tids or '(none)'}"
        elif test.get("format") == "legacy_iso9141_j1979_6byte":
            kind = "min" if test.get("limit_type") == "minimum" else "max"
            line = (
                f"  [{status}] {label}: value={fmt(value, 3)}{unit_txt}  "
                f"{kind} limit={fmt(test.get('limit'), 3)}"
            )
        elif test.get("format") == "legacy_iso9141" and value is None and test.get("elm_status"):
            line = f"  [no data] {label}: {test.get('elm_status')}"
        else:
            line = (
                f"  [{status}] {label}: value={fmt(value, 3)}{unit_txt}  "
                f"min={fmt(min_v, 3)}  max={fmt(max_v, 3)}"
            )
        if desc and desc != name:
            line += f"  ({desc})"
        if why:
            line += f"  — {why}"
        lines.append(line)
        shown += 1
        if lf and not why:
            flags.append(f"{label}: {', '.join(lf)} (value={fmt(value, 3)}{unit_txt}, limits {fmt(min_v, 3)}–{fmt(max_v, 3)})")
    if shown == 0:
        lines.append("  No decodable Mode 06 tests.")
    return lines, flags


def analyze_readiness(snap: dict, vehicle: Optional[dict] = None) -> tuple[list[str], list[str]]:
    lines = ["READINESS MONITORS (context)", "-----------------------------"]
    readiness = snap.get("readiness") or {}
    if not readiness:
        lines.append("No readiness data in the snapshot.")
        return lines, []
    lines.append(
        f"  MIL={'ON' if readiness.get('MIL') else 'OFF'}  "
        f"DTC_count={readiness.get('DTC_count', 'n/a')}  "
        f"ignition={readiness.get('ignition_type') or 'n/a'}"
    )
    gutted = cats_gutted(vehicle or {})
    if gutted:
        lines.append(
            "  Catalyst monitors are listed for completeness but are excluded from"
        )
        lines.append(
            "  flags (converters gutted; catalyst codes disabled in the ECU)."
        )
    flags = []
    for mon in readiness.get("monitors") or []:
        name = mon.get("name") or "unknown"
        if not mon.get("available"):
            lines.append(f"  {name}: not available")
            continue
        state = "complete" if mon.get("complete") else "INCOMPLETE"
        excluded = gutted and (
            mon.get("excluded_from_repair_flags") or is_catalyst_readiness(name)
        )
        extra = "  — excluded from repair flags (catalyst)" if excluded else ""
        lines.append(f"  {name}: {state}{extra}")
        if not mon.get("complete") and not excluded:
            flags.append(f"Readiness incomplete: {name}")
    return lines, flags


def analyze_dtcs(snap: dict, vehicle: Optional[dict] = None) -> list[str]:
    lines = ["DTCs (emissions context only)", "------------------------------"]
    lines.append(
        "These codes do not, by themselves, identify needed repairs. "
    )
    if cats_gutted(vehicle or {}):
        lines.append(
            "Catalyst-related codes may be disabled in this ECU. Use trims, upstream O2, "
        )
        lines.append("Mode 06 misfire/heater results, and live data instead.")
    else:
        lines.append("Use trims, upstream O2, Mode 06, and live data as the primary evidence.")
    dtcs = snap.get("dtcs") or {}
    for kind in ("stored", "pending", "permanent"):
        items = dtcs.get(kind) or []
        if not items:
            lines.append(f"  {kind}: none reported")
            continue
        lines.append(f"  {kind}:")
        for item in items:
            if isinstance(item, dict):
                lines.append(f"    {item.get('code', '?')}  {item.get('description', '')}".rstrip())
            else:
                lines.append(f"    {item}")
    frame = snap.get("freeze_frame") or {}
    if frame:
        lines.append("  Freeze frame:")
        for key, val in frame.items():
            if isinstance(val, dict):
                value = val.get("value")
                unit = val.get("unit") or ""
                lines.append(f"    {key}: {_plain(value)} {unit}".rstrip())
            else:
                lines.append(f"    {key}: {val}")
    else:
        lines.append("  Freeze frame: none")
    return lines


def build_report(csv_path: Path, snap: dict, rows: list[dict], comments: list[str], vehicle: Optional[dict] = None) -> str:
    elapsed = None
    if rows:
        elapsed = _float(rows[-1].get("elapsed_s"))
        if elapsed is None and rows[0].get("timestamp") and rows[-1].get("timestamp"):
            try:
                # fallback: count samples only
                elapsed = None
            except Exception:
                elapsed = None

    vehicle = vehicle or resolve_vehicle(snap)
    title = config.vehicle_title(vehicle) if vehicle else "OBD-II log"
    lines = []
    lines.append(f"{title} — offline repair-oriented log summary")
    lines.append("=" * 76)
    lines.append(f"Live log : {csv_path}")
    if snap:
        lines.append(f"Snapshot : captured {snap.get('captured_at') or 'n/a'}")
        proto = (snap.get("adapter") or {}).get("protocol")
        vin = snap.get("vin")
        if vin:
            lines.append(f"VIN      : {vin}")
        if proto:
            expected = vehicle.get("expected_protocol")
            extra = f"  (vehicle.yaml lists {expected})" if expected else ""
            lines.append(f"Protocol : {proto}{extra}")
        cal = snap.get("calibration_id")
        if cal:
            lines.append(f"Cal ID   : {cal}")
    lines.append(f"Samples  : {len(rows)}" + (f"  duration ~{elapsed:.0f}s" if elapsed else ""))
    lines.append("")
    lines.append("Vehicle notes")
    lines.append("-------------")
    notes = (vehicle.get("notes") or "").strip()
    lines.append(notes if notes else "(no notes in the snapshot or vehicle.yaml)")
    lines.append("")

    flags: list[str] = []
    trim_lines = analyze_trims(rows) if rows else ["FUEL TRIMS (priority)", "No live rows."]
    # Pull FLAG-like trim messages into the summary.
    for line in trim_lines:
        if "is well outside" in line or "is outside the typical" in line or "bank-specific" in line:
            flags.append(line.strip())
    lines.extend(trim_lines)
    lines.append("")
    o2_lines = analyze_o2(rows, elapsed, vehicle) if rows else ["UPSTREAM O2 / A/F (priority)", "No live rows."]
    for line in o2_lines:
        if line.strip().startswith("FLAG:"):
            flags.append(line.strip())
    lines.extend(o2_lines)
    lines.append("")
    other = analyze_other(rows) if rows else ["OTHER LIVE SIGNALS", "No live rows."]
    for line in other:
        if "FLAG:" in line:
            flags.append(line.strip())
    lines.extend(other)
    lines.append("")
    m6_lines, m6_flags = analyze_mode06(snap, vehicle)
    flags.extend(m6_flags)
    lines.extend(m6_lines)
    lines.append("")
    r_lines, r_flags = analyze_readiness(snap, vehicle)
    flags.extend(r_flags)
    lines.extend(r_lines)
    lines.append("")
    lines.extend(analyze_dtcs(snap, vehicle))
    lines.append("")
    lines.append("REPAIR FLAGS (excluding catalyst and downstream-O2-as-catalyst-evidence)")
    lines.append("---------------------------------------------------------------------")
    if flags:
        for f in flags:
            lines.append("  * " + f)
    else:
        lines.append("  No repair flags from trims, upstream O2, Mode 06 (non-catalyst),")
        lines.append("  or non-catalyst readiness in this log. That is not a clean bill")
        lines.append("  of health if the drive was short or the engine was not warm.")
    lines.append("")
    if comments:
        lines.append("Log header comments")
        lines.append("-------------------")
        for c in comments:
            lines.append("  " + c)
    lines.append("")
    return "\n".join(lines) + "\n"


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Summarize an OBD log into a readable repair-oriented report."
    )
    p.add_argument("log", type=Path, help="Path to the *_live.csv file.")
    p.add_argument("snapshot", nargs="?", type=Path, help="Optional *_snapshot.json (auto-detected if omitted).")
    p.add_argument(
        "--vehicle",
        type=Path,
        default=None,
        help="Vehicle YAML used when the snapshot has no vehicle block (default: ~/ecu-dump/vehicle.yaml).",
    )
    p.add_argument("-o", "--output", type=Path, help="Write the report to this file as well as stdout.")
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    csv_path = args.log.expanduser().resolve()
    if not csv_path.exists():
        print(f"Log not found: {csv_path}", file=sys.stderr)
        return 2
    snap_path = find_snapshot(csv_path, args.snapshot.expanduser().resolve() if args.snapshot else None)
    rows, comments = load_csv(csv_path)
    snap = load_snapshot(snap_path)
    vehicle = resolve_vehicle(snap, args.vehicle)
    report = build_report(csv_path, snap, rows, comments, vehicle)
    sys.stdout.write(report)
    out = args.output
    if out is None:
        # Default sibling report when the user is analyzing a real log.
        out = csv_path.with_name(csv_path.name.replace("_live.csv", "_report.txt"))
        if out == csv_path:
            out = csv_path.with_suffix(".report.txt")
    out.write_text(report, encoding="utf-8")
    print(f"(also wrote {out})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
