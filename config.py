"""Logger settings and vehicle.yaml loading for the offline OBD-II logger."""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

try:
    import yaml
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "PyYAML is not installed in this environment. "
        "Use ~/ecu-dump/.venv/bin/python or ./run.sh."
    ) from exc

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
VENV_PYTHON = ROOT / ".venv" / "bin" / "python"
DEFAULT_VEHICLE_PATH = ROOT / "vehicle.yaml"

# Prefer a stable by-id path (the adapter serial differs per unit, so match
# any OBDLink EX); /dev/ttyUSB0 is the usual fallback. Override with --port.
PORT_BY_ID_GLOB = "/dev/serial/by-id/usb-ScanTool.net_LLC_OBDLink_EX_*-if00-port0"
PORT_FALLBACK = Path("/dev/ttyUSB0")


def default_port() -> Path:
    matches = sorted(Path("/").glob(PORT_BY_ID_GLOB.lstrip("/")))
    if matches:
        return matches[0]
    return PORT_FALLBACK

# python-OBD "fast" multi-PID requests are unreliable on ISO 9141.
FAST_MODE = False
# ISO 9141 is much slower than CAN; 0.1s default is too tight.
TIMEOUT_SEC = 1.0

SNAPSHOT_INTERVAL_SEC = 300
NEAR_LIMIT_FRACTION = 0.10

# Mode 04 clears codes; mode 08 is bidirectional control. Never send either.
FORBIDDEN_COMMAND_NAMES = frozenset({
    "CLEAR_DTC",
})
FORBIDDEN_MODE_PREFIXES = ("04", "08")

DEFAULT_FILENAME_TEMPLATE = "{color}_{year}_{model}_{timestamp}"
TIMESTAMP_FORMAT = "%Y-%m-%d_%H%M%S"
REQUIRED_VEHICLE_FIELDS = ("year", "make", "model", "color", "engine")
TEMPLATE_FIELDS = ("color", "year", "make", "model", "engine", "nickname", "timestamp")

# Status-line / analysis priority (Mode 01 names). All other supported
# Mode 01 PIDs are still logged; these are queried and displayed first.
PRIORITY_LIVE = (
    "RPM",
    "SPEED",
    "ENGINE_LOAD",
    "ABSOLUTE_LOAD",
    "FUEL_STATUS",
    "SHORT_FUEL_TRIM_1",
    "LONG_FUEL_TRIM_1",
    "SHORT_FUEL_TRIM_2",
    "LONG_FUEL_TRIM_2",
    "O2_B1S1",
    "O2_B1S2",
    "O2_B2S1",
    "O2_B2S2",
    "O2_S1_WR_VOLTAGE",
    "O2_S2_WR_VOLTAGE",
    "O2_S3_WR_VOLTAGE",
    "O2_S4_WR_VOLTAGE",
    "O2_S5_WR_VOLTAGE",
    "O2_S1_WR_CURRENT",
    "O2_S2_WR_CURRENT",
    "O2_S3_WR_CURRENT",
    "O2_S4_WR_CURRENT",
    "O2_S5_WR_CURRENT",
    "SHORT_O2_TRIM_B1",
    "LONG_O2_TRIM_B1",
    "SHORT_O2_TRIM_B2",
    "LONG_O2_TRIM_B2",
    "COMMANDED_EQUIV_RATIO",
    "MAF",
    "COOLANT_TEMP",
    "INTAKE_TEMP",
    "AMBIANT_AIR_TEMP",
    "TIMING_ADVANCE",
    "THROTTLE_POS",
    "RELATIVE_THROTTLE_POS",
    "THROTTLE_ACTUATOR",
    "ACCELERATOR_POS_D",
    "CONTROL_MODULE_VOLTAGE",
    "INTAKE_PRESSURE",
    "BAROMETRIC_PRESSURE",
    "EVAPORATIVE_PURGE",
    "EVAP_VAPOR_PRESSURE",
    "FUEL_RAIL_PRESSURE_VAC",
    "FUEL_RAIL_PRESSURE_DIRECT",
    "FUEL_RAIL_PRESSURE_ABS",
    "FUEL_LEVEL",
    "RUN_TIME",
    "O2_SENSORS",
    "OBD_COMPLIANCE",
)

UPSTREAM_O2 = (
    "O2_B1S1",
    "O2_B2S1",
    "O2_S1_WR_VOLTAGE",
    "O2_S3_WR_VOLTAGE",
    "O2_S1_WR_CURRENT",
    "O2_S3_WR_CURRENT",
)
DOWNSTREAM_O2 = (
    "O2_B1S2",
    "O2_B2S2",
    "O2_S2_WR_VOLTAGE",
    "O2_S4_WR_VOLTAGE",
    "O2_S2_WR_CURRENT",
    "O2_S4_WR_CURRENT",
    "SHORT_O2_TRIM_B1",
    "LONG_O2_TRIM_B1",
    "SHORT_O2_TRIM_B2",
    "LONG_O2_TRIM_B2",
)

CATALYST_READINESS_NAMES = frozenset({
    "CATALYST_MONITORING",
    "HEATED_CATALYST_MONITORING",
    "NMHC_CATALYST_MONITORING",
})

RPM_BINS = (0, 1000, 2000, 3000, 4000, 5000, 8000)
LOAD_BINS = (0, 20, 40, 60, 80, 110)


class VehicleConfigError(Exception):
    """Raised when vehicle.yaml is missing or invalid."""


def _as_bool(value: Any, field: str, path: Path) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "1", "false", "no", "0"):
        return value.strip().lower() in ("true", "yes", "1")
    raise VehicleConfigError(
        f"Vehicle file {path}: {field} must be true or false (got {value!r})."
    )


def sanitize_token(value: Any) -> str:
    """Lowercase a value and replace runs of non-alphanumerics with underscores."""
    text = "" if value is None else str(value).strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")


def vehicle_public(vehicle: Mapping[str, Any]) -> dict[str, Any]:
    """YAML contents as they should appear in a snapshot (no internal keys)."""
    return {k: deepcopy(v) for k, v in vehicle.items() if not str(k).startswith("_")}


def vehicle_title(vehicle: Mapping[str, Any]) -> str:
    year = vehicle.get("year") or ""
    color = str(vehicle.get("color") or "").strip()
    if color.lower() in ("unknown", "n/a", "none"):
        color = ""  # placeholder, not a real color: leave it out of the title
    if color and color == color.lower():
        color = color.title()
    make = str(vehicle.get("make") or "").strip()
    model = str(vehicle.get("model") or "").strip()
    engine = str(vehicle.get("engine") or "").strip()
    nick = str(vehicle.get("nickname") or "").strip()
    core = " ".join(p for p in (color, str(year), make, model) if p)
    if engine:
        core = f"{core} ({engine})" if core else engine
    if nick:
        core = f"{nick} — {core}" if core else nick
    return core or "unknown vehicle"


def session_prefix(vehicle: Mapping[str, Any], when: datetime) -> str:
    """Build a session filename prefix from the template and a local timestamp.

    Default shape: grey_2004_maxima_YYYY-MM-DD_HHMMSS
    """
    timestamp = when.strftime(TIMESTAMP_FORMAT)
    raw_template = vehicle.get("filename_template") or DEFAULT_FILENAME_TEMPLATE
    template = str(raw_template).strip()
    if not template:
        template = DEFAULT_FILENAME_TEMPLATE
    values = {
        "year": sanitize_token(vehicle.get("year")),
        "make": sanitize_token(vehicle.get("make")),
        "model": sanitize_token(vehicle.get("model")),
        "color": sanitize_token(vehicle.get("color")),
        "engine": sanitize_token(vehicle.get("engine")),
        "nickname": sanitize_token(vehicle.get("nickname")),
        "timestamp": timestamp,  # keep YYYY-MM-DD_HHMMSS hyphens
    }
    try:
        prefix = template.format(**values)
    except KeyError as exc:
        raise VehicleConfigError(
            f"filename_template uses unknown field {exc}. "
            f"Allowed fields: {', '.join(TEMPLATE_FIELDS)}."
        ) from exc
    except (IndexError, ValueError) as exc:
        raise VehicleConfigError(
            f"Invalid filename_template {template!r}: {exc}"
        ) from exc
    # Keep letters, digits, underscore, and hyphen (for the date). Collapse junk.
    prefix = prefix.lower()
    prefix = re.sub(r"[^a-z0-9_-]+", "_", prefix)
    prefix = re.sub(r"_+", "_", prefix).strip("_-")
    if not prefix or prefix == timestamp:
        raise VehicleConfigError(
            f"filename_template {template!r} produced an empty or timestamp-only name."
        )
    return prefix


def load_vehicle(path: Optional[Path | str] = None) -> dict[str, Any]:
    """Load and validate a vehicle YAML file. Never looks at the network."""
    path = Path(path) if path is not None else DEFAULT_VEHICLE_PATH
    if not path.exists():
        raise VehicleConfigError(
            f"Vehicle file not found: {path}\n"
            f"Create {DEFAULT_VEHICLE_PATH} or pass --vehicle PATH."
        )
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VehicleConfigError(f"Cannot read vehicle file {path}: {exc}") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise VehicleConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if data is None:
        raise VehicleConfigError(f"Vehicle file {path} is empty.")
    if not isinstance(data, dict):
        raise VehicleConfigError(
            f"Invalid vehicle file {path}: expected a mapping of fields, "
            f"got {type(data).__name__}."
        )

    missing = [key for key in REQUIRED_VEHICLE_FIELDS if data.get(key) in (None, "")]
    if missing:
        raise VehicleConfigError(
            f"Vehicle file {path} is missing required field(s): {', '.join(missing)}."
        )

    try:
        data["year"] = int(data["year"])
    except (TypeError, ValueError) as exc:
        raise VehicleConfigError(
            f"Vehicle file {path}: year must be an integer (got {data['year']!r})."
        ) from exc

    for key in ("make", "model", "color", "engine", "nickname", "notes",
                "filename_template", "expected_protocol"):
        if key not in data or data[key] is None:
            continue
        text = str(data[key]).strip()
        data[key] = text if text else None

    for key in ("cats_gutted", "cats_codes_disabled"):
        if key in data and data[key] is not None:
            data[key] = _as_bool(data[key], key, path)

    data["_path"] = str(path)
    # Validate the template now so a typo fails before a drive starts.
    session_prefix(data, datetime(2026, 1, 1, 0, 0, 0))
    return data
