#!/usr/bin/env python3
"""Offline tests that do not need the OBDLink EX or port permission."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import config
import util
import dump
import analyze


FIXTURE_CSV = ROOT / "testdata" / "grey_2004_maxima_2026-11-11_084000_live.csv"
FIXTURE_SNAP = ROOT / "testdata" / "grey_2004_maxima_2026-11-11_084000_snapshot.json"
PY = ROOT / ".venv" / "bin" / "python"
if not PY.exists():
    PY = Path(sys.executable)  # CI and fresh clones have no .venv


class ForbiddenTests(unittest.TestCase):
    def test_clear_dtc_is_forbidden(self):
        self.assertTrue(util.is_forbidden(dump.obd.commands.CLEAR_DTC))
        with self.assertRaises(RuntimeError):
            util.assert_read_only(dump.obd.commands.CLEAR_DTC)

    def test_read_commands_allowed(self):
        for name in ("GET_DTC", "GET_CURRENT_DTC", "RPM", "VIN", "STATUS", "MIDS_A"):
            cmd = dump.obd.commands[name]
            self.assertFalse(util.is_forbidden(cmd), name)

    def test_permanent_dtc_is_allowed(self):
        self.assertFalse(util.is_forbidden(dump.GET_PERM_DTC))
        self.assertEqual(util.command_wire(dump.GET_PERM_DTC), "0A")

    def test_mode_04_prefix(self):
        class Fake:
            name = "SOMETHING"
            command = b"04"
        self.assertTrue(util.is_forbidden(Fake()))


class FilenameTests(unittest.TestCase):
    def test_session_prefix_from_default_yaml(self):
        when = datetime(2026, 11, 11, 8, 41, 7)
        vehicle = config.load_vehicle(ROOT / "vehicle.yaml")
        self.assertEqual(
            config.session_prefix(vehicle, when),
            "grey_2004_maxima_2026-11-11_084107",
        )
        self.assertEqual(
            f"{config.session_prefix(vehicle, when)}_live.csv",
            "grey_2004_maxima_2026-11-11_084107_live.csv",
        )

    def test_sanitize_and_custom_template(self):
        when = datetime(2026, 11, 11, 8, 41, 7)
        vehicle = {
            "year": 2004,
            "make": "Nissan",
            "model": "Maxima SE",
            "color": "Dark Grey",
            "engine": "VQ35DE",
            "nickname": "Grey Max",
            "filename_template": "{nickname}_{year}_{model}_{timestamp}",
        }
        self.assertEqual(
            config.session_prefix(vehicle, when),
            "grey_max_2004_maxima_se_2026-11-11_084107",
        )

    def test_bad_template_field(self):
        when = datetime(2026, 11, 11, 8, 41, 7)
        with self.assertRaises(config.VehicleConfigError) as ctx:
            config.session_prefix(
                {
                    "year": 2004, "make": "Nissan", "model": "Maxima",
                    "color": "grey", "engine": "VQ35DE",
                    "filename_template": "{vin}_{timestamp}",
                },
                when,
            )
        self.assertIn("unknown field", str(ctx.exception).lower())


class Mode06RuleTests(unittest.TestCase):
    def test_catalyst_excluded(self):
        self.assertTrue(util.is_catalyst_mode06("MONITOR_CATALYST_B1", "Catalyst Monitor Bank 1"))
        self.assertTrue(util.is_catalyst_mode06("CATALYST_EFFICIENCY", "Catalyst efficiency bank 1"))
        why = util.exclude_from_repair_flags("CATALYST_EFFICIENCY", "Catalyst efficiency bank 1", cats_gutted=True)
        self.assertIsNotNone(why)
        self.assertIn("gutted", why)

    def test_downstream_o2_excluded_heaters_not(self):
        self.assertTrue(util.is_downstream_o2_mode06("MONITOR_O2_B1S2", "O2 Sensor Monitor Bank 1 - Sensor 2"))
        self.assertFalse(util.is_downstream_o2_mode06("MONITOR_O2_HEATER_B1S2", "O2 Sensor Heater Monitor Bank 1 - Sensor 2"))
        self.assertIsNone(util.exclude_from_repair_flags("MONITOR_O2_HEATER_B1S1", "heater", cats_gutted=True))
        self.assertIsNone(util.exclude_from_repair_flags("CATALYST_EFFICIENCY", "Catalyst", cats_gutted=False))

    def test_misfire_near_max_not_near_min(self):
        # Cylinder 1: 19 of 20 — near the fail limit, should flag NEAR_MAX.
        self.assertEqual(util.limit_flags(19, 0, 20), ["NEAR_MAX"])
        # Cylinder 2: 1 of 20 — healthy, must not flag NEAR_MIN.
        self.assertEqual(util.limit_flags(1, 0, 20), [])
        # Outside the band.
        self.assertEqual(util.limit_flags(25, 0, 20), ["FAIL_ABOVE_MAX"])

    def test_band_test_near_min(self):
        # Voltage-like band with a real floor.
        self.assertEqual(util.limit_flags(0.11, 0.10, 0.90), ["NEAR_MIN"])
        self.assertEqual(util.limit_flags(0.50, 0.10, 0.90), [])


class PortCheckTests(unittest.TestCase):
    def test_missing_port(self):
        msg = dump.check_port_access(Path("/dev/does-not-exist-obd"))
        self.assertIsNotNone(msg)
        self.assertIn("not found", msg.lower())

    def test_obdlink_present_but_unreadable_or_ok(self):
        port = dump.resolve_port()
        if not port.exists():
            self.skipTest("adapter not plugged in")
        msg = dump.check_port_access(port)
        # Before the user is added to uucp and re-logs in, this should warn.
        # After that, it should be None. Either result is a valid check.
        if msg:
            self.assertIn("permission", msg.lower())
            self.assertIn("uucp", msg.lower())
        else:
            self.assertTrue(os.access(port, os.R_OK | os.W_OK))


class AnalyzeFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.comments = analyze.load_csv(FIXTURE_CSV)
        cls.snap = analyze.load_snapshot(FIXTURE_SNAP)
        cls.report = analyze.build_report(FIXTURE_CSV, cls.snap, cls.rows, cls.comments)

    def test_fixture_loads(self):
        self.assertEqual(len(self.rows), 80)
        self.assertTrue(self.snap.get("mode06"))

    def test_snapshot_auto_detect(self):
        found = analyze.find_snapshot(FIXTURE_CSV, None)
        self.assertEqual(found, FIXTURE_SNAP)

    def test_cats_gutted_notes(self):
        self.assertIn("gutted", self.report.lower())
        self.assertIn("upstream o2", self.report.lower())
        self.assertIn("fuel trim", self.report.lower())

    def test_catalyst_mode06_not_in_flags(self):
        # The failing catalyst test must appear in the Mode 06 listing...
        self.assertIn("MONITOR_CATALYST_B1", self.report)
        self.assertIn("excluded: catalyst test", self.report)
        # ...but must not appear as a repair flag.
        flag_block = self.report.split("REPAIR FLAGS")[1]
        self.assertNotIn("CATALYST", flag_block)
        self.assertNotIn("P0420", flag_block)

    def test_downstream_o2_mode06_not_in_flags(self):
        self.assertIn("MONITOR_O2_B1S2", self.report)
        flag_block = self.report.split("REPAIR FLAGS")[1]
        self.assertNotIn("MONITOR_O2_B1S2", flag_block)
        self.assertNotIn("RTL_SWITCH_TIME", flag_block)

    def test_downstream_mirroring_not_fault(self):
        self.assertIn("expected with gutted converters, not a fault", self.report)
        self.assertNotIn("failed cat", self.report.lower())

    def test_catalyst_readiness_not_flagged(self):
        self.assertIn("CATALYST_MONITORING: INCOMPLETE", self.report)
        flag_block = self.report.split("REPAIR FLAGS")[1]
        self.assertNotIn("CATALYST_MONITORING", flag_block)
        # EVAP incomplete should still flag.
        self.assertIn("Readiness incomplete: EVAPORATIVE_SYSTEM_MONITORING", flag_block)

    def test_misfire_and_heater_flagged(self):
        flag_block = self.report.split("REPAIR FLAGS")[1]
        self.assertIn("MONITOR_MISFIRE_CYLINDER_1", flag_block)
        self.assertIn("NEAR_MAX", flag_block)
        # Healthy cylinder 2 must not be flagged as NEAR_MIN.
        self.assertNotIn("CYLINDER_2", flag_block)
        self.assertIn("MONITOR_O2_HEATER_B1S1", flag_block)
        self.assertIn("FAIL_BELOW_MIN", flag_block)

    def test_fuel_trim_priority_flag(self):
        # Bank 1 LTFT in the fixture is ~+12.5%.
        self.assertIn("LONG_FUEL_TRIM_1", self.report)
        self.assertIn("outside the typical ±10% window", self.report)
        flag_block = self.report.split("REPAIR FLAGS")[1]
        self.assertIn("LONG_FUEL_TRIM_1", flag_block)

    def test_dtcs_are_context_only(self):
        self.assertIn("emissions context", self.report.lower())
        self.assertIn("P0420", self.report)

    def test_cli_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "report.txt"
            result = subprocess.run(
                [str(PY), str(ROOT / "analyze.py"), str(FIXTURE_CSV), "-o", str(dest)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(dest.exists())
            text = dest.read_text()
            self.assertIn("REPAIR FLAGS", text)
            self.assertIn("LONG_FUEL_TRIM_1", text)


class VehicleYamlTests(unittest.TestCase):
    def test_default_yaml_loads(self):
        vehicle = config.load_vehicle(ROOT / "vehicle.yaml")
        self.assertEqual(vehicle["year"], 2004)
        self.assertEqual(vehicle["make"], "Nissan")
        self.assertEqual(vehicle["model"], "Maxima")
        self.assertEqual(vehicle["color"], "grey")
        self.assertTrue(str(vehicle["engine"]).startswith("VQ35DE"), vehicle["engine"])
        self.assertTrue(vehicle["cats_gutted"])
        self.assertTrue(vehicle["cats_codes_disabled"])
        self.assertIn("gutted", vehicle["notes"].lower())

    def test_missing_file(self):
        with self.assertRaises(config.VehicleConfigError) as ctx:
            config.load_vehicle(Path("/tmp/does-not-exist-vehicle.yaml"))
        self.assertIn("not found", str(ctx.exception).lower())

    def test_invalid_yaml(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write("year: [unterminated\n")
            path = Path(fh.name)
        try:
            with self.assertRaises(config.VehicleConfigError) as ctx:
                config.load_vehicle(path)
            self.assertIn("invalid yaml", str(ctx.exception).lower())
        finally:
            path.unlink(missing_ok=True)

    def test_missing_required_field(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write("year: 2004\nmake: Nissan\nmodel: Maxima\n")
            path = Path(fh.name)
        try:
            with self.assertRaises(config.VehicleConfigError) as ctx:
                config.load_vehicle(path)
            msg = str(ctx.exception).lower()
            self.assertIn("missing required", msg)
            self.assertIn("color", msg)
            self.assertIn("engine", msg)
        finally:
            path.unlink(missing_ok=True)

    def test_non_integer_year(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write("year: recently\nmake: Nissan\nmodel: Maxima\ncolor: grey\nengine: VQ35DE\n")
            path = Path(fh.name)
        try:
            with self.assertRaises(config.VehicleConfigError) as ctx:
                config.load_vehicle(path)
            self.assertIn("year must be an integer", str(ctx.exception).lower())
        finally:
            path.unlink(missing_ok=True)

    def test_dump_exits_on_missing_vehicle(self):
        result = subprocess.run(
            [str(PY), str(ROOT / "dump.py"), "--vehicle", "/tmp/does-not-exist-vehicle.yaml"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        combined = (result.stdout + result.stderr).lower()
        self.assertIn("not found", combined)
        self.assertIn("vehicle", combined)

    def test_snapshot_contains_yaml_contents(self):
        vehicle = config.load_vehicle(ROOT / "vehicle.yaml")
        public = config.vehicle_public(vehicle)
        self.assertEqual(public["year"], 2004)
        self.assertEqual(public["color"], "grey")
        self.assertNotIn("_path", public)
        # The fixture snapshot must also carry the YAML contents.
        snap = analyze.load_snapshot(FIXTURE_SNAP)
        self.assertEqual(snap["vehicle_yaml"]["model"], "Maxima")
        self.assertEqual(snap["vehicle_yaml"]["year"], 2004)
        self.assertTrue(snap["vehicle"]["cats_gutted"])


class LaunchTests(unittest.TestCase):

    def test_run_help(self):
        env = dict(os.environ)
        # run.sh falls back to python3 on PATH when there is no .venv; point it
        # at the interpreter running the tests so the dependencies are found.
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        result = subprocess.run(
            [str(ROOT / "run.sh"), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("read-only", result.stdout.lower())
        self.assertIn("--vehicle", result.stdout)

    def test_dump_exits_cleanly_without_port_permission(self):
        """If the adapter node exists but is not writable, dump.py should
        exit 2 without hanging or using sudo."""
        port = dump.resolve_port()
        if not port.exists():
            self.skipTest("adapter not plugged in")
        if os.access(port, os.R_OK | os.W_OK):
            self.skipTest("port already accessible; permission path already cleared")
        result = subprocess.run(
            [str(PY), str(ROOT / "dump.py"), "--out-dir", str(ROOT / "logs")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("uucp", (result.stdout + result.stderr).lower())


class SnapshotStatusTests(unittest.TestCase):
    """Regression: python-OBD 0.7.3 writes a reserved None key into Status."""

    def _spark_status(self):
        from obd.decoders import status as status_decoder

        class Msg:
            def __init__(self, data):
                self.data = data

        # Mode 01 PID 01 payload; bit 12 = 0 means spark ignition.
        data = bytes([0x41, 0x01, 0b10000011, 0b00000111, 0b11111111, 0b00000000])
        return status_decoder([Msg(data)])

    def test_status_decoder_inserts_none_key(self):
        status = self._spark_status()
        self.assertEqual(status.ignition_type, "spark")
        self.assertIn(None, vars(status))

    def test_status_to_dict_survives_none_key(self):
        status = self._spark_status()
        result = dump.status_to_dict(status)
        self.assertEqual(result["ignition_type"], "spark")
        self.assertTrue(result["monitors"])
        self.assertTrue(all(isinstance(m["name"], str) for m in result["monitors"]))
        names = [m["name"] for m in result["monitors"]]
        self.assertIn("MISFIRE_MONITORING", names)
        self.assertIn("OXYGEN_SENSOR_MONITORING", names)

    def test_snapshot_section_isolates_failure(self):
        errors = []
        logged = []

        def boom():
            raise RuntimeError("vin exploded")

        def ok():
            return "1N4TEST"

        bad = dump.run_snapshot_section("vin", boom, None, errors, on_error=logged.append)
        good = dump.run_snapshot_section("calibration_id", ok, None, errors, on_error=logged.append)
        self.assertIsNone(bad)
        self.assertEqual(good, "1N4TEST")
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["section"], "vin")
        self.assertIn("vin exploded", errors[0]["error"])
        self.assertIn("Traceback", errors[0]["traceback"])
        self.assertTrue(any("vin exploded" in msg and "Traceback" in msg for msg in logged))

    def test_unknown_command_is_not_sent(self):
        class FakeCmd:
            name = "WEIRD"
            command = None

        self.assertIsNone(util.command_wire(FakeCmd()))
        self.assertTrue(util.is_unknown_command(FakeCmd()))
        self.assertTrue(util.is_forbidden(FakeCmd()))
        self.assertTrue(util.is_forbidden(None))
        with self.assertRaises(RuntimeError) as ctx:
            util.assert_read_only(FakeCmd())
        self.assertIn("unknown", str(ctx.exception).lower())
        # A normal read command is still allowed.
        self.assertFalse(util.is_forbidden(dump.obd.commands.GET_DTC))
        util.assert_read_only(dump.obd.commands.GET_DTC)

    def test_jsonify_handles_none_module_and_none_keys(self):
        class Odd:
            pass
        Odd.__module__ = None
        obj = Odd()
        obj.__dict__[None] = "reserved"
        obj.visible = 1
        self.assertEqual(util.jsonify(obj), {"visible": 1})



class LegacyMode06Tests(unittest.TestCase):
    def test_bitmap_tid00(self):
        from mode06_legacy import parse_tid_bitmap, parse_mode06_response
        # 46 00 BF 9F B9 93 — classic-style 4-byte bitmap after TID 00
        payload = bytes.fromhex("46 00 BF 9F B9 93")
        tids = parse_tid_bitmap(payload)
        # A=0xBF=10111111 -> 01, 03-08; B=0x9F=10011111 -> 09, 12-16
        self.assertIn(0x01, tids)
        self.assertNotIn(0x02, tids)
        self.assertIn(0x03, tids)
        self.assertIn(0x08, tids)
        self.assertIn(0x09, tids)
        self.assertNotIn(0x0A, tids)
        self.assertIn(0x0C, tids)
        # ISO 9141 header + checksum should strip to the same payload
        frame = bytes.fromhex("48 6B 10 46 00 BF 9F B9 93 10")
        self.assertEqual(parse_tid_bitmap(frame), tids)
        parsed = parse_mode06_response("48 6B 10 46 00 BF 9F B9 93 10")
        self.assertEqual(parsed["elm_status"], "data")
        self.assertEqual(parsed["supported_tids"], tids)

    def test_legacy_tid_cid_minmax(self):
        from mode06_legacy import parse_legacy_tests, parse_mode06_response
        # TID 0x0C, CID 0x01, value 5, min 0, max 20 — in-range "pass"
        payload = bytes.fromhex("46 0C 01 00 05 00 00 00 14")
        tests = parse_legacy_tests(payload)
        self.assertEqual(len(tests), 1)
        t = tests[0]
        self.assertEqual(t["format"], "legacy_iso9141")
        self.assertEqual(t["tid"], 0x0C)
        self.assertEqual(t["cid"], 0x01)
        self.assertEqual(t["value"], 5)
        self.assertEqual(t["min"], 0)
        self.assertEqual(t["max"], 20)
        self.assertTrue(t["passed"])
        # Two 7-byte CID records after a shared TID
        payload2 = bytes.fromhex("46 05 01 00 10 00 00 00 20 02 00 22 00 00 00 30")
        tests2 = parse_legacy_tests(payload2)
        self.assertEqual(len(tests2), 2)
        self.assertEqual(tests2[0]["tid"], 0x05)
        self.assertEqual(tests2[0]["cid"], 0x01)
        self.assertEqual(tests2[0]["value"], 0x10)
        self.assertEqual(tests2[1]["cid"], 0x02)
        self.assertEqual(tests2[1]["value"], 0x22)
        self.assertTrue(tests2[1]["passed"])
        # Out of range
        bad = parse_legacy_tests(bytes.fromhex("46 0C 01 00 30 00 00 00 14"))[0]
        self.assertFalse(bad["passed"])

    def test_no_data_and_question_mark(self):
        from mode06_legacy import classify_elm_raw, parse_mode06_response
        self.assertEqual(classify_elm_raw("?"), "?")
        self.assertEqual(classify_elm_raw("NO DATA"), "no data")
        empty = parse_mode06_response("NO DATA")
        self.assertEqual(empty["elm_status"], "no data")
        self.assertEqual(empty["tests"], [])
        q = parse_mode06_response("?")
        self.assertEqual(q["elm_status"], "?")
        self.assertEqual(q["tests"], [])

    def test_wires_are_mode06_only(self):
        from mode06_legacy import is_safe_mode06_wire, mode06_wire
        self.assertTrue(is_safe_mode06_wire("0600"))
        self.assertTrue(is_safe_mode06_wire("06 0C"))
        self.assertTrue(is_safe_mode06_wire(mode06_wire(0x04)))  # 0604, not Mode 04
        self.assertEqual(mode06_wire(0x0C), "060C")
        self.assertEqual(mode06_wire(1, spaced=True), "06 01")
        self.assertFalse(is_safe_mode06_wire("04"))
        self.assertFalse(is_safe_mode06_wire("08"))
        self.assertFalse(is_safe_mode06_wire("010C"))
        self.assertFalse(is_safe_mode06_wire("06001"))
        # Read-only guard still allows a Mode 06 TID request, including 06 04
        class Fake:
            name = "MODE06_04"
            command = b"0604"
        self.assertFalse(util.is_forbidden(Fake()))
        util.assert_read_only(Fake())

    def test_tids_to_probe_skips_bitmaps(self):
        from mode06_legacy import tids_to_probe
        self.assertEqual(tids_to_probe([0x00, 0x01, 0x0C, 0x20]), [0x01, 0x0C])



if __name__ == "__main__":
    unittest.main(verbosity=2)
