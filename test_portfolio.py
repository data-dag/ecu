#!/usr/bin/env python3
"""Offline tests for the 6-byte pre-CAN Mode 06 decoder, readable status text,
and the Markdown report builder. No adapter or network is needed."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import mode06_legacy as m6  # noqa: E402
import report  # noqa: E402
import util  # noqa: E402

MAXIMA = ROOT / "samples" / "maxima_2004_2026-12-03"
ODYSSEY = ROOT / "samples" / "odyssey_2010_2026-12-08"
S_104019 = MAXIMA / "grey_2004_maxima_2026-12-03_104019"
S_105038 = MAXIMA / "grey_2004_maxima_2026-12-03_105038"
S_ODYSSEY = ODYSSEY / "2010_honda_odyssey_2026-12-08_145232"

# Raw replies saved in Maxima session 105038 (ISO 9141-2 frame: header, 0x46,
# 6 data bytes, checksum).
SAVED_RESULTS = {
    "486B1046018100FF00008A": (0x01, 0x01, 255, 0, "minimum", True),
    "486B1046028100FF0019A4": (0x02, 0x01, 255, 25, "minimum", True),
    "486B1046038200FF00008D": (0x03, 0x02, 255, 0, "minimum", True),
    "486B1046048200FF0019A7": (0x04, 0x02, 255, 25, "minimum", True),
    "486B10460503004E007FDE": (0x05, 0x03, 78, 127, "maximum", True),
    "486B104606830004000197": (0x06, 0x03, 4, 1, "minimum", True),
    "486B104607030000001528": (0x07, 0x03, 0, 21, "maximum", True),
    "486B1046198600FF0006AD": (0x19, 0x06, 255, 6, "minimum", True),
}


class SixByteMode06Tests(unittest.TestCase):
    def test_saved_maxima_replies_decode(self):
        for raw, (tid, cid, value, limit, kind, passed) in SAVED_RESULTS.items():
            with self.subTest(raw=raw):
                parsed = m6.parse_mode06_response(raw)
                self.assertEqual(parsed["elm_status"], "data")
                self.assertEqual(len(parsed["tests"]), 1)
                t = parsed["tests"][0]
                self.assertEqual(t["format"], "legacy_iso9141_j1979_6byte")
                self.assertEqual((t["tid"], t["cid"]), (tid, cid))
                self.assertEqual((t["value"], t["limit"]), (value, limit))
                self.assertEqual(t["limit_type"], kind)
                self.assertEqual(t["passed"], passed)
                self.assertEqual(t["unit"], "raw")
                if kind == "minimum":
                    self.assertEqual((t["min"], t["max"]), (limit, None))
                else:
                    self.assertEqual((t["min"], t["max"]), (None, limit))

    def test_headers_off_reply_decodes(self):
        t = m6.parse_legacy_tests(bytes.fromhex("460503004E007F"))
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["tid"], t[0]["value"], t[0]["limit"]), (5, 78, 127))

    def test_trailing_zero_padding_is_ignored(self):
        rec = m6.parse_j1979_noncan_record(bytes.fromhex("06830004000100"))
        self.assertIsNotNone(rec)
        self.assertEqual((rec["tid"], rec["value"], rec["limit"]), (6, 4, 1))

    def test_limit_type_bit_decides_pass_or_fail(self):
        # Same numbers, value 78 and limit 21: fails against a maximum limit,
        # passes against a minimum limit.
        as_max = m6.parse_j1979_noncan_record(bytes.fromhex("0703004E0015"))
        as_min = m6.parse_j1979_noncan_record(bytes.fromhex("0783004E0015"))
        self.assertEqual(as_max["limit_type"], "maximum")
        self.assertFalse(as_max["passed"])
        self.assertEqual(as_min["limit_type"], "minimum")
        self.assertTrue(as_min["passed"])

    def test_failing_minimum_and_boundary_values(self):
        below = m6.parse_j1979_noncan_record(bytes.fromhex("0281000500 19".replace(" ", "")))
        self.assertFalse(below["passed"])
        equal_min = m6.parse_j1979_noncan_record(bytes.fromhex("028100190019"))
        self.assertTrue(equal_min["passed"])
        equal_max = m6.parse_j1979_noncan_record(bytes.fromhex("070300150015"))
        self.assertTrue(equal_max["passed"])

    def test_component_id_masks_limit_type_bit(self):
        rec = m6.parse_j1979_noncan_record(bytes.fromhex("198600FF0006"))
        self.assertEqual(rec["cid"], 0x06)
        self.assertEqual(rec["limit_type"], "minimum")

    def test_wrong_length_and_bitmap_tids_are_not_results(self):
        self.assertIsNone(m6.parse_j1979_noncan_record(bytes.fromhex("018100FF00")))
        self.assertIsNone(m6.parse_j1979_noncan_record(bytes.fromhex("008100FF0000")))

    def test_no_data_reply_has_no_tests(self):
        parsed = m6.parse_mode06_response("NO DATA")
        self.assertEqual(parsed["elm_status"], "no data")
        self.assertEqual(parsed["tests"], [])

    def test_saved_snapshot_105038_redecodes(self):
        snap = json.loads(Path(str(S_105038) + "_snapshot.json").read_text())
        tests = m6.redecode_snapshot_mode06(snap["mode06"])
        results = [t for t in tests if t.get("format") == "legacy_iso9141_j1979_6byte"]
        bitmaps = [t for t in tests if t.get("format") == "legacy_iso9141_bitmap"]
        nodata = [t for t in tests if t.get("elm_status") == "no data"]
        self.assertEqual(len(results), 8)
        self.assertEqual(len(bitmaps), 3)
        self.assertEqual(len(nodata), 25)
        self.assertTrue(all(t["passed"] for t in results))
        self.assertEqual(sorted(t["tid"] for t in results), [1, 2, 3, 4, 5, 6, 7, 0x19])
        # Raw replies are kept on decoded entries.
        self.assertTrue(all(t.get("raw_text") for t in results))

    def test_saved_snapshot_104019_all_no_data(self):
        snap = json.loads(Path(str(S_104019) + "_snapshot.json").read_text())
        tests = m6.redecode_snapshot_mode06(snap["mode06"])
        self.assertEqual(len(tests), 33)
        self.assertTrue(all(t.get("elm_status") == "no data" for t in tests))


# Saved supported-TID replies from Maxima session 105038. SAE J1979 (SEP97)
# Figures 14A/15A: 46, TID, FF, then four support bytes.
SAVED_SUPPORT = {
    "486B104600FFFE0000F1F7": (0x00, [0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
                                      0x19, 0x1A, 0x1B, 0x1C, 0x20]),
    "486B104620FFF00FF80120": (0x20, [0x21, 0x22, 0x23, 0x24, 0x2D, 0x2E, 0x2F,
                                      0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x40]),
    "486B104640FFFF1FE3C009": (0x40, [0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47,
                                      0x48, 0x4C, 0x4D, 0x4E, 0x4F, 0x50, 0x51,
                                      0x52, 0x53, 0x57, 0x58, 0x59, 0x5A]),
}


class SupportedTidListTests(unittest.TestCase):
    def test_saved_support_replies_follow_figure_14a(self):
        for raw, (tid, expected) in SAVED_SUPPORT.items():
            with self.subTest(raw=raw):
                parsed = m6.parse_mode06_response(raw)
                self.assertEqual(parsed["supported_tids"], expected)
                entry = parsed["tests"][0]
                self.assertEqual(entry["format"], "legacy_iso9141_bitmap")
                self.assertEqual(entry["tid"], tid)
                self.assertEqual(entry["support_marker_byte"], "FF")
                self.assertNotIn("padding_byte", entry)
                self.assertEqual(m6.parse_tid_bitmap(bytes.fromhex(raw)), expected)

    def test_ff_marker_is_not_a_support_byte(self):
        # 0600: support bytes FE 00 00 F1. Reading FF as the first support
        # byte would list 08-0F and leave out 19.
        tids = m6.parse_mode06_response("486B104600FFFE0000F1F7")["supported_tids"]
        self.assertIn(0x19, tids)
        self.assertFalse(set(range(0x08, 0x10)) & set(tids))

    def test_figure_15a_example(self):
        # SAE J1979 Figure 15A: 46 20 FF 00 00 00 01 reports support for TID 40.
        self.assertEqual(m6.parse_mode06_response("4620FF00000001")["supported_tids"], [0x40])

    def test_support_lists_saved_with_old_layout_are_redecoded(self):
        old = {
            "format": "legacy_iso9141_bitmap",
            "tid": 0,
            "value": [1, 2, 3],
            "supported_tids": [1, 2, 3],
            "padding_byte": "F1",
            "elm_status": "data",
            "wire": "0600",
            "raw_text": "486B104600FFFE0000F1F7",
        }
        out = m6.redecode_snapshot_mode06([old])
        self.assertEqual(out[0]["supported_tids"], SAVED_SUPPORT["486B104600FFFE0000F1F7"][1])
        self.assertEqual(out[0]["wire"], "0600")

    def test_sample_snapshot_and_report_show_corrected_lists(self):
        snap = json.loads(Path(str(S_105038) + "_snapshot.json").read_text())
        stored = {
            t["wire"]: t["supported_tids"]
            for t in snap["mode06"]
            if t.get("format") == "legacy_iso9141_bitmap"
        }
        expected = dict(zip(("0600", "0620", "0640"), (v[1] for v in SAVED_SUPPORT.values())))
        self.assertEqual(stored, expected)
        text = Path(str(S_105038) + "_report.md").read_text()
        self.assertIn("Bitmap for TID 00: ECU lists TIDs 01, 02, 03, 04, 05, 06, 07, 19, 1A, 1B, 1C, 20", text)


class VehicleTitleTests(unittest.TestCase):
    def test_unknown_color_is_left_out_of_title(self):
        import config
        import yaml
        profile = yaml.safe_load((ROOT / "odyssey.yaml").read_text())
        self.assertEqual(config.vehicle_title(profile), "2010 Honda Odyssey (J35 3.5L V6)")
        maxima = yaml.safe_load((ROOT / "vehicle.yaml").read_text())
        self.assertTrue(config.vehicle_title(maxima).startswith("Grey 2004 Nissan Maxima"))

    def test_odyssey_report_title(self):
        first = Path(str(S_ODYSSEY) + "_report.md").read_text().splitlines()[0]
        self.assertEqual(first, "# 2010 Honda Odyssey (J35 3.5L V6): diagnostic report")


class OdysseySampleLeftoverTests(unittest.TestCase):
    def test_snapshot_matches_odyssey_profile_and_session(self):
        import yaml
        snap = json.loads(Path(str(S_ODYSSEY) + "_snapshot.json").read_text())
        profile = yaml.safe_load((ROOT / "odyssey.yaml").read_text())
        for key in ("vehicle", "vehicle_yaml"):
            self.assertEqual(snap[key]["expected_protocol"], "ISO 15765-4 (CAN 29/500)")
            self.assertEqual(snap[key]["expected_protocol"], profile["expected_protocol"])
        self.assertEqual(snap["adapter"]["protocol"], "ISO 15765-4 (CAN 29/500)")
        self.assertNotIn("Catalyst-related codes may be disabled", snap["dtcs"]["note"])


class _Monitor:
    def __init__(self, available, complete):
        self.available = available
        self.complete = complete


class _Status:
    def __init__(self, mil, count):
        self.MIL = mil
        self.DTC_count = count
        self.ignition_type = "spark"
        self.MISFIRE_MONITORING = _Monitor(False, True)
        self.FUEL_SYSTEM_MONITORING = _Monitor(True, True)
        self.OXYGEN_SENSOR_MONITORING = _Monitor(True, False)
        self._reserved = object()


class ReadableStatusTests(unittest.TestCase):
    def test_format_status_text(self):
        text = util.format_status(_Status(False, 0))
        self.assertEqual(
            text,
            "MIL=OFF; DTC_count=0; ignition=spark; MISFIRE_MONITORING=n/a; "
            "FUEL_SYSTEM_MONITORING=complete; OXYGEN_SENSOR_MONITORING=incomplete",
        )

    def test_format_status_mil_on(self):
        text = util.format_status(_Status(True, 2))
        self.assertTrue(text.startswith("MIL=ON; DTC_count=2;"))

    def test_csv_cell_writes_status_text(self):
        cell = util.csv_cell(_Status(True, 2))
        self.assertNotIn("object at", cell)
        self.assertNotIn("<", cell)
        self.assertIn("MIL=ON", cell)
        self.assertIn("OXYGEN_SENSOR_MONITORING=incomplete", cell)

    def test_python_obd_status_object_is_readable(self):
        try:
            from obd.decoders import status as status_decoder
        except ImportError:
            self.skipTest("python-OBD not installed")

        class Msg:
            def __init__(self, data):
                self.data = data

        st = status_decoder([Msg(bytes([0x41, 0x01, 0b10000011, 0b00000111, 0b11111111, 0b00000000]))])
        cell = util.csv_cell(st)
        self.assertNotIn("object at", cell)
        self.assertIn("MIL=ON", cell)
        self.assertIn("DTC_count=3", cell)
        self.assertIn("ignition=spark", cell)


def _build(prefix: Path) -> str:
    import analyze

    csv_path = Path(str(prefix) + "_live.csv")
    snap = analyze.load_snapshot(analyze.find_snapshot(csv_path, None))
    rows, _ = analyze.load_csv(csv_path)
    vehicle = analyze.resolve_vehicle(snap, None)
    return report.build_markdown(csv_path, snap, rows, vehicle)


class ReportTests(unittest.TestCase):
    def test_sections_in_diagnostic_order(self):
        for prefix in (S_104019, S_105038, S_ODYSSEY):
            with self.subTest(session=prefix.name):
                text = _build(prefix)
                live = text.index("## 1. Live data")
                m06 = text.index("## 2. Mode 06")
                codes = text.index("## 3. Background: trouble codes")
                self.assertLess(live, m06)
                self.assertLess(m06, codes)

    def test_sample_reports_match_generated_output(self):
        for prefix in (S_104019, S_105038, S_ODYSSEY):
            with self.subTest(session=prefix.name):
                saved = Path(str(prefix) + "_report.md").read_text(encoding="utf-8")
                self.assertEqual(_build(prefix), saved)

    def test_maxima_105038_report_contents(self):
        text = _build(S_105038)
        self.assertIn("MAF never changed from 0.98 g/s", text)
        self.assertIn("8 decoded test results", text)
        self.assertIn("P0507", text)
        self.assertIn("P0201", text)
        self.assertIn("Check-engine light (MIL): ON", text)
        self.assertLess(text.index("MAF never changed"), text.index("P0102"))

    def test_maxima_104019_report_contents(self):
        text = _build(S_104019)
        self.assertIn("33 replied NO DATA", text)
        self.assertIn("Stored codes: none", text)

    def test_odyssey_report_contents(self):
        text = _build(S_ODYSSEY)
        self.assertIn("2010 Honda Odyssey", text)
        self.assertIn("54 passed, 0 failed", text)
        self.assertIn("| Total trim bank 1 (STFT + LTFT) | 503 | +15.4% |", text)
        self.assertIn("| Total trim bank 2 (STFT + LTFT) | 503 | +15.0% |", text)

    def test_cli_writes_markdown_and_missing_log_fails(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.md"
            rc = report.main([str(S_ODYSSEY) + "_live.csv", "-o", str(out)])
            self.assertEqual(rc, 0)
            self.assertTrue(out.read_text(encoding="utf-8").startswith("# "))
            self.assertEqual(report.main([str(Path(d) / "missing_live.csv")]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
