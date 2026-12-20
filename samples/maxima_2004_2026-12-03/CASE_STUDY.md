# 2004 Nissan Maxima case study, December 3, 2026

Two sessions logged about ten minutes apart on the grey 2004 Nissan Maxima,
which runs a swapped 2019 VQ35DE engine with a 2004-spec MAF sensor on the
original 2004 ECU (calibration ID 7Y006, reported in session 105038). Both
sessions were parked, connected over ISO 9141-2. All figures come from the
files in this folder.

| | Session 104019 | Session 105038 |
|---|---|---|
| Live samples | 100 (10:41:10–10:48:44) | 10 (10:51:16–10:51:57) |
| Coolant | 21 °C rising to 75 °C | 72–76 °C |
| Stored / pending codes | none | stored P0507, P0102; pending P0701, P0201 |
| Check-engine light | not recorded in snapshot | on; ECU DTC count 2 |
| Mode 06 | 33 requests, all NO DATA | 36 requests: 11 with data, 25 NO DATA |

The engine-swap and MAF details matter for reading the data: airflow is
measured by the 2004-spec MAF, and the MAF reading is one of the signals that
behaves abnormally in session 105038.

## Session 104019: cold start and warm-up, no codes

**Live data.** The engine started at about 1475 rpm and settled toward
1000 rpm as coolant rose from 21 °C to 75 °C. Intake air rose from 24 °C to
29 °C. MAF airflow started at 9.74 g/s and fell as the engine warmed, ending
at 2.20 g/s. At 10:48:38 rpm reads 0 and the last two rows have no PID values,
which is consistent with the engine being switched off.

**Fuel trims.** Both short-term trims were −25.0% in the first sample, and in
62 of the samples both were exactly −25.0%. Long-term trims started at
+9.4% (bank 1) and +8.6% (bank 2) and stayed there until 10:47:41. From
10:47:45 they changed from sample to sample and went negative, reaching
−10.2% on both banks near the end. Short-term trims also moved away from
−25% after about 10:47:59. Over the whole session the mean total trim
(short + long) was −14.5% on bank 1 and −15.6% on bank 2.

A short-term trim of −25% means the ECU was removing fuel because the
mixture read rich, on both banks at the same time, from the first sample of a
cold start.

**Fuel system status.** Closed loop on both banks in 92 samples. Two samples
showed "Open loop due to system failure" on both banks, and in two samples
one bank showed it while the other stayed closed loop. The last two samples
with data showed "Open loop due to insufficient engine temperature".

**Mode 06.** All 33 Mode 06 requests (0600–0620) returned NO DATA, so this
session has no on-board test results.

**Codes.** No stored, pending or permanent codes. Readiness was not recorded
in this snapshot.

A scan that only reads codes would have found nothing in this session, while
the live data shows both banks at the −25% short-term trim limit.

## Session 105038: warm idle, codes present

**Live data.** 10 samples at 72–76 °C coolant, 1025–1225 rpm.

- **MAF airflow was 0.98 g/s in every sample**, far below the 5–6 g/s seen at
  similar rpm and coolant temperature in session 104019.
- **Intake air temperature read −40 °C in every sample**, while it read
  24–29 °C in session 104019.
- Engine load read 0.00% in every sample.
- Bank 1 upstream oxygen sensor read 0.005–0.015 V throughout.

**Fuel trims.** Long-term trims were 0.0% on both banks. Short-term trim
bank 1 was −25.0% in 9 samples and 0.0% in one; bank 2 was −25.0% in 9
samples and −4.7% in one. Mean total trim was −22.5% (bank 1) and −23.0%
(bank 2).

**Mode 06.** Of 36 requests, 11 returned data: 3 supported-TID lists and
8 test results. The 8 results, decoded as 6-byte SAE J1979 (1997) pre-CAN
replies:

| Request | TID | Component | Value (raw) | Limit (raw) | Limit type | Result |
|---|---|---|---:|---:|---|---|
| 0601 | 01 | 01 | 255 | 0 | minimum | pass |
| 0602 | 02 | 01 | 255 | 25 | minimum | pass |
| 0603 | 03 | 02 | 255 | 0 | minimum | pass |
| 0604 | 04 | 02 | 255 | 25 | minimum | pass |
| 0605 | 05 | 03 | 78 | 127 | maximum | pass |
| 0606 | 06 | 03 | 4 | 1 | minimum | pass |
| 0607 | 07 | 03 | 0 | 21 | maximum | pass |
| 0619 | 19 | 06 | 255 | 6 | minimum | pass |

All 8 passed. The values are raw counts, because SAE J1979 leaves scaling and
the meaning of each TID and component to the manufacturer. Several results
sit at 255, the largest value a single byte can hold.

**Codes.** Stored: P0507 (Idle Air Control System RPM Higher Than Expected)
and P0102 (Mass or Volume Air Flow Circuit Low Input). Pending: P0701
(Transmission Control System Range/Performance) and P0201 (Injector
Circuit/Open – Cylinder 1). The check-engine light was on. The oxygen sensor
and oxygen sensor heater readiness monitors were incomplete.

## Reading the two sessions together

- The rich-reading fuel trim on both banks appears in both sessions, with and
  without codes. Codes alone would have missed it in session 104019.
- In session 105038 the stored MAF code P0102 lines up with a MAF reading
  stuck at 0.98 g/s, and the intake temperature reading of −40 °C is also
  implausible for a warm engine. These live readings show the problem
  directly.
- The pending cylinder 1 injector code concerns one cylinder, while the fuel
  trim shift is on both banks, so the codes do not by themselves explain the
  trim behavior.
- Mode 06 results in session 105038 all passed, so the on-board tests did not
  flag the condition seen in the live data.

## Uncertainties

- **Supported-TID lists.** The replies to 0600, 0620 and 0640 are decoded
  as SAE J1979 (1997) Figures 14A and 15A lay out a support reply: `46`,
  TID, `$FF`, then four support bytes. The `$FF` after the TID is a fixed
  marker, not a support byte, and the last byte of the reply is the fourth
  support byte. Decoded this way:
  - 0600 (`486B104600FFFE0000F1F7`, support bytes FE 00 00 F1) lists TIDs
    01–07, 19–1C and 20.
  - 0620 (`486B104620FFF00FF80120`, support bytes F0 0F F8 01) lists TIDs
    21–24, 2D–35 and 40.
  - 0640 (`486B104640FFFF1FE3C009`, support bytes FF 1F E3 C0) lists TIDs
    41–48, 4C–53 and 57–5A.

  These lists fit the replies: 01–07 and 19 answered with data and are all
  listed, and 08–0F returned NO DATA and are not listed. TIDs 1A, 1B and 1C
  are listed but returned NO DATA, and 20 returned data on its first request
  but NO DATA when it was requested again at the end. The standard allows a
  supported test to have no data available when it is requested. The TIDs
  above 20 were not requested in this session, except 0660, which returned
  NO DATA. An earlier version of the decoder read the `$FF` as the first
  support byte and the last byte as padding, which listed 08–0F and left
  out 19.
- **Mode 06 availability.** Session 104019 got NO DATA for every Mode 06
  request, while session 105038, about ten minutes later, got data for 11
  requests. The files do not show why.
- **Status columns.** The `STATUS` column in both CSVs says "not recorded"
  because the original logger saved a Python object reference.
- The catalytic converters on this car are gutted and catalyst codes are
  disabled in the ECU, so catalyst-related results are not used as repair
  evidence.
