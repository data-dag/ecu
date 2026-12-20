# 2010 Honda Odyssey sample, December 8, 2026: summary

Anonymized copy of one logged session: `2010_honda_odyssey_2026-12-08_145232`.
The VIN was removed, and the vehicle label was corrected because the session
was originally recorded under the Maxima profile. All figures below come from
the files in this folder.

Files:

- `..._live.csv`: live Mode 01 data
- `..._snapshot.json`: codes, readiness, Mode 06 results, protocol
- `..._session.log`: connection and snapshot events
- `..._report.md`: Markdown report from `report.py` (live data, then Mode 06, then codes)

## Session

- Protocol detected by the adapter: ISO 15765-4 (CAN 29-bit, 500 kbit/s).
- 503 live samples, 14:52:50 to 15:08:16 (about 15.4 minutes), parked at
  0 km/h for every sample.
- 40 live PIDs were supported.
- Module voltage stayed between 13.62 V and 13.98 V.
- Fuel system status was closed loop, using oxygen sensor feedback, on both
  banks in all 503 samples.

## Live data

| Signal | First | Last | Min | Max | Mean |
|---|---:|---:|---:|---:|---:|
| RPM | 1160 | 779 | 712 | 1173 | 829 |
| Coolant (°C) | 12 | 72 | 12 | 72 | 59.7 |
| Intake air (°C) | 15 | 42 | 15 | 42 | 27.3 |
| MAF (g/s) | 17.22 | 4.25 | 3.28 | 17.35 | 5.57 |
| Engine load (%) | 65.5 | 32.5 | 30.6 | 66.3 | 37.2 |

Coolant rose from 12 °C at the start to a peak of 72 °C. It first reached
72 °C at 15:07:45, about half a minute before the end of the log, so most of
the session was a warm-up.

### Fuel trims

| Signal | Mean | Min | Max |
|---|---:|---:|---:|
| Short-term trim bank 1 | +8.8% | +1.6% | +12.5% |
| Long-term trim bank 1 | +6.6% | +6.2% | +7.8% |
| Short-term trim bank 2 | +8.5% | +0.0% | +13.3% |
| Long-term trim bank 2 | +6.5% | +6.2% | +7.8% |
| Total trim bank 1 (short + long) | +15.4% | +7.8% | +18.8% |
| Total trim bank 2 (short + long) | +15.0% | +6.2% | +19.5% |

Both banks show positive trim of about the same size, meaning the ECU was
adding fuel throughout the session. The two banks track each other closely,
so the condition affects both banks.

## Mode 06

All 54 recorded Mode 06 test results passed, with none failed. They cover the
oxygen sensor monitors (28 results), catalyst monitors (2), EGR (3), EVAP and
purge flow (7), fuel system monitors (2), and misfire data for cylinders 1–6
(12). The fuel system monitor results were 1.084 (bank 1) and 1.081 (bank 2),
both within limits of 0.773 to 1.249.

## Trouble codes and readiness (background)

- Stored, pending and permanent codes: none.
- Check-engine light: off; ECU DTC count 0.
- Every supported readiness monitor was complete.

## What the data shows

No codes were stored, the check-engine light was off, readiness monitors were
complete, and every Mode 06 test passed. A code-only scan would report this
vehicle as healthy. The live data still shows both banks adding about 15%
fuel on average over the session, which a diagnostic review would follow up
(for example by checking for unmetered air or fuel delivery), even though no
monitor has flagged it. This is the reason the reports lead with live data.

## Notes on this copy

- The `STATUS` and `STATUS_DRIVE_CYCLE` columns say "not recorded" because
  the original log saved a Python object reference instead of the status.
- The snapshot's stored profile copy now lists `expected_protocol`
  ISO 15765-4 (CAN 29/500), matching the protocol the adapter detected, and
  the Maxima profile's DTC note about catalyst codes has been removed.
- 42 of the 54 Mode 06 results have the test name "Unknown" as reported by
  python-OBD; their monitor group is still recorded.
