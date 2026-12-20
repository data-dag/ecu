#!/usr/bin/env python3
"""Build a Markdown diagnostic report from a logged session, offline.

The report leads with live Mode 01 data (fuel trims, airflow, coolant,
sensors) and Mode 06 on-board test results. Trouble codes, readiness and
freeze frame come last, as background.

    python report.py samples/<session>_live.csv [-o report.md] [--vehicle FILE]

The matching <session>_snapshot.json is picked up automatically. Saved
pre-CAN Mode 06 replies are decoded from their raw bytes when the snapshot
was written before the 6-byte decoder existed. Nothing is sent to a vehicle.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import analyze  # noqa: E402

TRIM_NOTE = (
    "Positive trim means the ECU is adding fuel (mixture reading lean); "
    "negative trim means it is removing fuel (mixture reading rich). "
    "As a rule of thumb, sustained totals beyond about +/-10% deserve a look."
)


def _nums(rows: list[dict], col: str) -> list[float]:
    out = []
    for r in rows:
        v = analyze._float(r.get(col))
        if v is not None:
            out.append(v)
    return out


def _pct(v: Optional[float]) -> str:
    return "n/a" if v is None else f"{v:+.1f}%"


def _mean(vals: list[float]) -> Optional[float]:
    return statistics.mean(vals) if vals else None


def _parse_ts(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def live_section(rows: list[dict]) -> list[str]:
    lines = ["## 1. Live data (Mode 01)", ""]
    if not rows:
        return lines + ["No live samples in this log.", ""]
    stamps = [_parse_ts(r.get("timestamp", "")) for r in rows]
    stamps = [s for s in stamps if s]
    span = (stamps[-1] - stamps[0]).total_seconds() if len(stamps) > 1 else 0
    lines.append(
        f"{len(rows)} samples"
        + (f" from {stamps[0].strftime('%H:%M:%S')} to {stamps[-1].strftime('%H:%M:%S')} "
           f"({span / 60:.1f} min of rows)" if stamps else "")
        + "."
    )
    speed = _nums(rows, "SPEED")
    if speed:
        moving = sum(1 for v in speed if v > 1)
        lines.append(
            f"Vehicle speed: {'parked (0 km/h) for every sample' if moving == 0 else f'moving in {moving} of {len(speed)} samples'}."
        )
    lines.append("")
    lines += ["### Fuel trims", "", TRIM_NOTE, "",
              "| Signal | Samples | Mean | Min | Max |",
              "|---|---:|---:|---:|---:|"]
    for col in ("SHORT_FUEL_TRIM_1", "LONG_FUEL_TRIM_1", "SHORT_FUEL_TRIM_2", "LONG_FUEL_TRIM_2"):
        v = _nums(rows, col)
        if v:
            lines.append(f"| {col} | {len(v)} | {_pct(_mean(v))} | {_pct(min(v))} | {_pct(max(v))} |")
    for bank in ("1", "2"):
        pairs = [
            analyze._float(r.get(f"SHORT_FUEL_TRIM_{bank}")) + analyze._float(r.get(f"LONG_FUEL_TRIM_{bank}"))
            for r in rows
            if analyze._float(r.get(f"SHORT_FUEL_TRIM_{bank}")) is not None
            and analyze._float(r.get(f"LONG_FUEL_TRIM_{bank}")) is not None
        ]
        if pairs:
            lines.append(f"| Total trim bank {bank} (STFT + LTFT) | {len(pairs)} | {_pct(_mean(pairs))} | {_pct(min(pairs))} | {_pct(max(pairs))} |")
    lines.append("")

    lines += ["### Other live signals", "", "| Signal | Samples | First | Last | Min | Max | Mean |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    units = {"RPM": "rpm", "MAF": "g/s", "COOLANT_TEMP": "degC", "INTAKE_TEMP": "degC",
             "ENGINE_LOAD": "%", "THROTTLE_POS": "%", "CONTROL_MODULE_VOLTAGE": "V",
             "O2_B1S1": "V", "O2_B2S1": "V", "O2_B1S2": "V", "O2_B2S2": "V"}
    for col, unit in units.items():
        vals = [(analyze._float(r.get(col))) for r in rows]
        present = [v for v in vals if v is not None]
        if not present:
            continue
        lines.append(
            f"| {col} ({unit}) | {len(present)} | {present[0]:.2f} | {present[-1]:.2f} | "
            f"{min(present):.2f} | {max(present):.2f} | {statistics.mean(present):.2f} |"
        )
        if col == "MAF" and len(set(present)) == 1 and len(present) > 2:
            lines.append(f"| | | | | | | MAF never changed from {present[0]:.2f} g/s |")
    lines.append("")
    fuel = [r.get("FUEL_STATUS") for r in rows if r.get("FUEL_STATUS")]
    if fuel:
        counts: dict[str, int] = {}
        for f in fuel:
            counts[f] = counts.get(f, 0) + 1
        lines.append("Fuel system status:")
        lines.append("")
        for f, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            lines.append(f"- {n} samples: {f}")
        lines.append("")
    return lines


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, float) and not v.is_integer():
        return f"{v:.3f}"
    return str(int(v)) if isinstance(v, float) else str(v)


def mode06_section(snap: dict) -> list[str]:
    lines = ["## 2. Mode 06 on-board test results", ""]
    tests = snap.get("mode06") or []
    if not tests:
        return lines + ["No Mode 06 data in the snapshot.", ""]
    legacy = [t for t in tests if str(t.get("format", "")).startswith("legacy_iso9141")]
    if legacy:
        bitmaps = [t for t in legacy if t.get("format") == "legacy_iso9141_bitmap"]
        results = [t for t in legacy if t.get("format") == "legacy_iso9141_j1979_6byte"]
        nodata = [t for t in legacy if t.get("elm_status") == "no data"]
        other = [t for t in legacy if t not in bitmaps and t not in results and t not in nodata]
        lines.append(
            f"Pre-CAN (ISO 9141-2) Mode 06: {len(legacy)} replies saved; "
            f"{len(bitmaps)} supported-TID bitmaps, {len(results)} decoded test results, "
            f"{len(nodata)} replied NO DATA"
            + (f", {len(other)} other" if other else "") + "."
        )
        lines.append("")
        if not results and not bitmaps:
            lines.append("No Mode 06 reply in this session contained data, so there are no on-board test results to evaluate.")
            lines.append("")
        for b in bitmaps:
            tids = ", ".join(f"{int(t):02X}" for t in b.get("supported_tids") or [])
            lines.append(f"- Bitmap for TID {int(b['tid']):02X}: ECU lists TIDs {tids or '(none)'}")
        if bitmaps:
            lines.append("")
        if results:
            lines += ["| Request | TID | CID | Value (raw) | Limit (raw) | Limit type | Result | Raw reply |",
                      "|---|---|---|---:|---:|---|---|---|"]
            for t in results:
                res = "pass" if t.get("passed") else "FAIL"
                lines.append(
                    f"| {t.get('wire', '')} | {int(t['tid']):02X} | {int(t['cid']):02X} | {_fmt(t.get('value'))} | "
                    f"{_fmt(t.get('limit'))} | {t.get('limit_type')} | {res} | `{t.get('raw_text') or t.get('raw_hex')}` |"
                )
            lines.append("")
            lines.append(
                "Values are raw counts. On pre-CAN vehicles the scaling and the meaning of each "
                "TID/component are defined by the manufacturer, so no physical units or test names "
                "are assigned here. Pass/fail follows SAE J1979: with a minimum limit the value must "
                "be at or above it; with a maximum limit it must be at or below it."
            )
            lines.append("")
        if nodata:
            wires = ", ".join(sorted({str(t.get('wire')) for t in nodata}))
            lines.append(f"Requests that returned NO DATA: {wires}.")
            lines.append("")
        return lines

    passed = sum(1 for t in tests if t.get("passed") is True)
    failed = sum(1 for t in tests if t.get("passed") is False)
    lines.append(f"CAN Mode 06: {len(tests)} test results; {passed} passed, {failed} failed.")
    lines.append("")
    groups: dict[str, list[int]] = {}
    for t in tests:
        key = str(t.get("parent_desc") or t.get("parent") or "unknown")
        g = groups.setdefault(key, [0, 0, 0])
        g[0] += 1
        g[1] += t.get("passed") is True
        g[2] += t.get("passed") is False
    lines += ["| Monitor | Results | Passed | Failed |", "|---|---:|---:|---:|"]
    for k, (n, p, f) in groups.items():
        lines.append(f"| {k} | {n} | {p} | {f} |")
    lines.append("")
    fails = [t for t in tests if t.get("passed") is False]
    for t in fails:
        lines.append(f"- FAIL: {t.get('parent')} / {t.get('desc') or t.get('name')}")
    if fails:
        lines.append("")
    return lines


def background_section(snap: dict) -> list[str]:
    lines = ["## 3. Background: trouble codes, readiness, identification", "",
             "Trouble codes are listed for context. They say what the ECU decided to "
             "report, not necessarily what needs repair; the live data and Mode 06 "
             "results above are the primary evidence.", ""]
    dtcs = snap.get("dtcs") or {}
    for kind in ("stored", "pending", "permanent"):
        items = dtcs.get(kind) or []
        if not items:
            lines.append(f"- {kind.capitalize()} codes: none")
        else:
            txt = "; ".join(
                f"{i.get('code', '?')} {i.get('description', '')}".strip() if isinstance(i, dict) else str(i)
                for i in items
            )
            lines.append(f"- {kind.capitalize()} codes: {txt}")
    r = snap.get("readiness") or {}
    if r:
        lines.append(f"- Check-engine light (MIL): {'ON' if r.get('MIL') else 'OFF'}; ECU DTC count {r.get('DTC_count', 'n/a')}")        
        inc = [m.get("name") for m in r.get("monitors") or [] if m.get("available") and not m.get("complete")]
        lines.append(f"- Supported readiness monitors incomplete: {', '.join(inc) if inc else 'none'}")
    else:
        lines.append("- Readiness: not recorded in this snapshot")
    adapter = snap.get("adapter") or {}
    if adapter.get("protocol"):
        lines.append(f"- Protocol detected by the adapter: {adapter['protocol']}")
    if snap.get("vin"):
        lines.append(f"- VIN: {snap['vin']}")
    if snap.get("calibration_id"):
        lines.append(f"- Calibration ID: {snap['calibration_id']}")
    lines.append("")
    return lines


def build_markdown(csv_path: Path, snap: dict, rows: list[dict], vehicle: dict) -> str:
    title = config.vehicle_title(vehicle) if vehicle else "OBD-II session"
    lines = [f"# {title}: diagnostic report", "",
             f"Source log: `{csv_path.name}`. Generated offline by `report.py` from the logged data only.", ""]
    lines += live_section(rows)
    lines += mode06_section(snap)
    lines += background_section(snap)
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Build a Markdown report (live data and Mode 06 first, codes last).")
    p.add_argument("log", type=Path, help="Path to a *_live.csv log")
    p.add_argument("-o", "--output", type=Path, help="Output .md path (default: *_report.md next to the CSV)")
    p.add_argument("--snapshot", type=Path, help="Snapshot JSON (default: matching *_snapshot.json)")
    p.add_argument("--vehicle", type=Path, help="Vehicle YAML if the snapshot has no vehicle block")
    args = p.parse_args(argv)
    csv_path = args.log.expanduser().resolve()
    if not csv_path.exists():
        print(f"Log not found: {csv_path}", file=sys.stderr)
        return 2
    snap_path = analyze.find_snapshot(csv_path, args.snapshot)
    rows, _comments = analyze.load_csv(csv_path)
    snap = analyze.load_snapshot(snap_path)
    vehicle = analyze.resolve_vehicle(snap, args.vehicle)
    text = build_markdown(csv_path, snap, rows, vehicle)
    out = args.output or csv_path.with_name(csv_path.name.replace("_live.csv", "_report.md"))
    out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    print(f"(wrote {out})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
