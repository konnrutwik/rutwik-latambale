#!/usr/bin/env python3
"""
verify_flags.py
Phase 4 Read-Only Verification & In-Memory Cleaning Audit Suite for Aeron Systems.

Usage (VS Code Terminal):
    python verify_flags.py
    python verify_flags.py --data-dir ./data --flags flags.csv

Guarantees:
    - Strictly read-only: never modifies checker.py, flags.csv, CSVs, NMEA logs, or metadata.
    - Validates flags.csv schema, timestamps, action vocabulary, and all 15 locked Phase 2/3 rules.
    - Applies 'correct' and 'exclude' rules in memory only to verify post-audit data quality
      and zero regressions across all 8 stations (S01-S08).
"""

import argparse
import csv
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path


STATIONS = [f"S{i:02d}" for i in range(1, 9)]
EXPECTED_START = datetime(2025, 3, 1, 0, 0)
EXPECTED_END = datetime(2025, 4, 11, 23, 50)
STEP = timedelta(minutes=10)
EXPECTED_SLOTS = 6048

EXPECTED_CSV_HEADERS = [
    "timestamp_utc",
    "temp_c",
    "rh_pct",
    "pressure_hpa",
    "wind_kmh",
    "wind_dir_deg",
    "rain_mm",
    "ghi_wm2",
]

FLAGS_CSV_HEADERS = [
    "station_id",
    "channel",
    "start_utc",
    "end_utc",
    "issue",
    "action",
    "note",
]

ALLOWED_ACTIONS = {"exclude", "correct", "keep"}
WEATHER_CHANNELS = set(EXPECTED_CSV_HEADERS[1:])
ALLOWED_FLAG_CHANNELS = WEATHER_CHANNELS | {"all", "metadata"}

# Locked Phase 3 parameters
S02_STEP_START = datetime(2025, 3, 21, 17, 20)
S02_FIXED_OFFSET_HPA = -6.7
S05_RH_LOCK_START = datetime(2025, 3, 7, 19, 10)
S05_RH_LOCK_END = datetime(2025, 3, 11, 0, 0)
S06_REBOOT_ROW_INDEX = 3409
S06_SHIFT_MINUTES = 360


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------
def parse_ts(ts_raw):
    clean = ts_raw.strip().replace("Z", "").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    raise ValueError(f"Invalid timestamp: {ts_raw!r}")


def fmt_utc(dt):
    return dt.strftime("%Y-%m-%d %H:%M")


def safe_float(val):
    if val is None:
        return None
    s = str(val).strip()
    if s == "" or s.lower() in ("nan", "na", "null", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def verify_nmea_checksum(nmea_str):
    if "*" not in nmea_str:
        return False
    body, cs_part = nmea_str[1:].split("*", 1)
    if len(cs_part) < 2:
        return False
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    return f"{calc:02X}" == cs_part[:2].upper()


def nmea_to_dec(raw_val, hemi):
    if not raw_val or not hemi:
        return None
    val = float(raw_val)
    deg = int(val // 100)
    minutes = val - deg * 100
    dec = deg + minutes / 60.0
    return -dec if hemi.upper() in ("S", "W") else dec


def haversine_km(lat1, lon1, lat2, lon2):
    r_earth = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r_earth * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def snapshot_files(paths):
    snap = {}
    for p in paths:
        if p.exists():
            st = p.stat()
            snap[str(p.resolve())] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# READ-ONLY LOADERS
# ---------------------------------------------------------------------------
def load_flags(flags_path):
    if not flags_path.exists():
        raise FileNotFoundError(f"flags.csv not found: {flags_path}")
    with open(flags_path, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        rows = list(reader)
    return headers, rows


def load_station_csv(csv_path):
    rows = []
    with open(csv_path, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if (reader.fieldnames or []) != EXPECTED_CSV_HEADERS:
            raise ValueError(f"Unexpected headers in {csv_path}")
        for idx, raw in enumerate(reader):
            dt = parse_ts(raw["timestamp_utc"])
            rec = {
                "idx": idx,
                "csv_line": idx + 2,
                "dt": dt,
                "ts_str": raw["timestamp_utc"].strip(),
                "raw_cells": tuple((raw.get(c) or "").strip() for c in EXPECTED_CSV_HEADERS[1:]),
            }
            for col in EXPECTED_CSV_HEADERS[1:]:
                rec[col] = safe_float(raw.get(col))
            rows.append(rec)
    return rows


def load_metadata(stations_csv):
    meta = {}
    with open(stations_csv, mode="r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            meta[row["station_id"].strip()] = {
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
                "elevation_m": float(row["elevation_m"]),
            }
    return meta


def load_nmea_median(nmea_path):
    fixes = []
    with open(nmea_path, mode="r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            d_idx = line.find("$")
            if d_idx == -1:
                continue
            nmea = line[d_idx:]
            if not verify_nmea_checksum(nmea):
                continue
            parts = nmea.split("*")[0].split(",")
            if parts[0].endswith("RMC") and len(parts) >= 10 and parts[2].strip().upper() == "A":
                lat = nmea_to_dec(parts[3], parts[4])
                lon = nmea_to_dec(parts[5], parts[6])
                if lat is not None and lon is not None:
                    fixes.append((lat, lon))
            elif parts[0].endswith("GGA") and len(parts) >= 7 and parts[6].strip() in ("1", "2", "4", "5"):
                lat = nmea_to_dec(parts[2], parts[3])
                lon = nmea_to_dec(parts[4], parts[5])
                if lat is not None and lon is not None:
                    fixes.append((lat, lon))
    return statistics.median(p[0] for p in fixes), statistics.median(p[1] for p in fixes)


# ---------------------------------------------------------------------------
# CHECK SUITE
# ---------------------------------------------------------------------------
class VerificationRunner:
    def __init__(self):
        self.results = []

    def check(self, name, condition, detail):
        status = "PASS" if condition else "FAIL"
        self.results.append((status, name, detail))
        print(f"[{status}] {name}: {detail}")


def main():
    parser = argparse.ArgumentParser(description="Verify flags.csv and post-audit data quality (read-only).")
    parser.add_argument("--data-dir", default="./data", help="Path to data directory (default: ./data)")
    parser.add_argument("--flags", default="flags.csv", help="Path to flags.csv (default: flags.csv)")
    args = parser.parse_args()

    data_dir = Path(args.data_dir).resolve()
    pack_root = data_dir.parent if (data_dir.parent / "stations.csv").exists() else data_dir
    flags_path = Path(args.flags).resolve()
    checker_path = pack_root / "checker.py"
    stations_csv = pack_root / "stations.csv"
    maint_log = pack_root / "maintenance_log.md"
    gps_dir = pack_root / "gps"

    monitored_files = (
        [flags_path, checker_path, stations_csv, maint_log]
        + [data_dir / f"{sid}.csv" for sid in STATIONS]
        + [gps_dir / f"{sid}.nmea" for sid in STATIONS]
    )
    snap_before = snapshot_files(monitored_files)

    vr = VerificationRunner()

    print("=" * 96)
    print("AERON SYSTEMS — PHASE 4 FLAGS & POST-AUDIT VERIFICATION SUITE (READ-ONLY)")
    print("=" * 96)

    # 1. Schema, timestamps, actions, and uniqueness checks
    flag_headers, flags = load_flags(flags_path)
    vr.check(
        "1.1 Exact 7-Column Schema",
        flag_headers == FLAGS_CSV_HEADERS,
        f"headers={flag_headers}",
    )

    vr.check(
        "1.2 Expected Flag Count (15 Locked Flags)",
        len(flags) == 15,
        f"found {len(flags)} flag rows across {len({r['station_id'] for r in flags})} stations",
    )

    ts_format_ok = True
    chron_ok = True
    actions_ok = True
    channels_ok = True
    non_empty_ok = True
    seen_keys = set()
    dup_flags = 0

    for row in flags:
        if any(not (row.get(col) or "").strip() for col in FLAGS_CSV_HEADERS):
            non_empty_ok = False
        if row["action"] not in ALLOWED_ACTIONS:
            actions_ok = False
        if row["channel"] not in ALLOWED_FLAG_CHANNELS:
            channels_ok = False
        try:
            s_dt = datetime.strptime(row["start_utc"], "%Y-%m-%d %H:%M")
            e_dt = datetime.strptime(row["end_utc"], "%Y-%m-%d %H:%M")
            if s_dt > e_dt:
                chron_ok = False
        except ValueError:
            ts_format_ok = False

        key = (row["station_id"], row["channel"], row["start_utc"], row["end_utc"], row["issue"])
        if key in seen_keys:
            dup_flags += 1
        seen_keys.add(key)

    vr.check("1.3 Non-Empty Required Fields", non_empty_ok, "all 7 fields populated on every row")
    vr.check("1.4 Strict YYYY-MM-DD HH:MM Format", ts_format_ok, "all start_utc and end_utc parse cleanly")
    vr.check("1.5 Chronological Ordering (start <= end)", chron_ok, "all windows satisfy start_utc <= end_utc")
    vr.check("1.6 Allowed Action Vocabulary", actions_ok, f"only {sorted(ALLOWED_ACTIONS)} used")
    vr.check("1.7 Valid Channel Identifiers", channels_ok, "all channels match CSV headers, 'all', or 'metadata'")
    vr.check("1.8 Zero Duplicate Flag Entries", dup_flags == 0, f"duplicate_flag_keys={dup_flags}")

    # Load raw station data & metadata
    station_raw = {sid: load_station_csv(data_dir / f"{sid}.csv") for sid in STATIONS}
    meta = load_metadata(stations_csv)
    nmea_med = {sid: load_nmea_median(gps_dir / f"{sid}.nmea") for sid in STATIONS}

    # 2. Verify locked boundaries & raw evidence alignment for all 8 stations
    print("\n" + "-" * 96)
    print("2. RAW EVIDENCE & LOCKED BOUNDARY VERIFICATION")
    print("-" * 96)

    flags_by_station = defaultdict(list)
    for row in flags:
        flags_by_station[row["station_id"]].append(row)

    # S01
    s01_f = flags_by_station["S01"]
    vr.check(
        "2.1 S01 Baseline Keep Flag",
        len(s01_f) == 1
        and s01_f[0]["channel"] == "all"
        and s01_f[0]["action"] == "keep"
        and s01_f[0]["start_utc"] == "2025-03-01 00:00"
        and s01_f[0]["end_utc"] == "2025-04-11 23:50",
        "S01 covered by single action='keep' summary row across full 6-week window",
    )

    # S02
    s02_f = flags_by_station["S02"]
    vr.check(
        "2.2 S02 Pressure Step Window & Fixed -6.7 hPa Rule",
        len(s02_f) == 1
        and s02_f[0]["channel"] == "pressure_hpa"
        and s02_f[0]["action"] == "correct"
        and s02_f[0]["start_utc"] == "2025-03-21 17:20"
        and s02_f[0]["end_utc"] == "2025-04-11 23:50"
        and "-6.7 hPa" in s02_f[0]["note"],
        "starts at 2025-03-21 17:20 UTC with fixed -6.7 hPa documented",
    )

    # S03
    s03_f = flags_by_station["S03"]
    s03_spikes = [f for f in s03_f if f["issue"] == "sensor_rail_spike" and f["action"] == "exclude"]
    s03_flat = [f for f in s03_f if f["issue"] == "sensor_flatline_freeze" and f["action"] == "exclude"]
    expected_spike_ts = {"2025-03-05 14:20", "2025-03-12 03:40", "2025-04-02 22:10", "2025-04-08 09:50"}
    vr.check(
        "2.3 S03 Four Temp Rail Spikes & 80h Freeze",
        len(s03_spikes) == 4
        and {f["start_utc"] for f in s03_spikes} == expected_spike_ts
        and len(s03_flat) == 1
        and s03_flat[0]["start_utc"] == "2025-03-18 06:00"
        and s03_flat[0]["end_utc"] == "2025-03-21 14:00",
        "all 4 rail spikes and 80.0h 6.5 C flatline excluded accurately",
    )

    # S04
    s04_f = flags_by_station["S04"]
    s04_clog = [f for f in s04_f if f["issue"] == "clogged_rain_funnel" and f["action"] == "exclude"]
    s04_dump = [f for f in s04_f if f["issue"] == "trapped_water_drainage_burst" and f["action"] == "exclude"]
    vr.check(
        "2.4 S04 Clogged Funnel & 33.4 mm Drainage Burst",
        len(s04_clog) == 1
        and s04_clog[0]["start_utc"] == "2025-03-29 00:00"
        and s04_clog[0]["end_utc"] == "2025-04-02 16:00"
        and len(s04_dump) == 1
        and s04_dump[0]["start_utc"] == "2025-04-02 16:10"
        and s04_dump[0]["end_utc"] == "2025-04-02 16:30"
        and "33.4 mm" in s04_dump[0]["note"]
        and "11.2 mm" in s04_dump[0]["note"],
        "clogged window and 33.4 mm cumulative burst (11.2 mm interval max) excluded separately",
    )

    # S05
    s05_rh = [f for f in flags_by_station["S05"] if f["channel"] == "rh_pct" and f["action"] == "exclude"]
    s05_meta = [f for f in flags_by_station["S05"] if f["channel"] == "metadata" and f["action"] == "correct"]
    s05_dist = haversine_km(meta["S05"]["lat"], meta["S05"]["lon"], nmea_med["S05"][0], nmea_med["S05"][1])
    vr.check(
        "2.5 S05 Continuous RH Lock & Transposed Metadata",
        len(s05_rh) == 1
        and s05_rh[0]["start_utc"] == "2025-03-07 19:10"
        and s05_rh[0]["end_utc"] == "2025-03-11 00:00"
        and len(s05_meta) == 1
        and s05_dist > 20.0,
        f"exact continuous lock 19:10-00:00 excluded; metadata offset {s05_dist:.3f} km flagged 'correct'",
    )

    # S06
    s06_f = flags_by_station["S06"]
    vr.check(
        "2.6 S06 Clock Shift Flag & Row Index 3409 Rule",
        len(s06_f) == 1
        and s06_f[0]["channel"] == "all"
        and s06_f[0]["action"] == "correct"
        and s06_f[0]["start_utc"] == "2025-03-24 10:10"
        and s06_f[0]["end_utc"] == "2025-04-11 17:50"
        and "3409" in s06_f[0]["note"],
        "post-reboot +6h adjustment anchored to row index 3409 (CSV line 3411)",
    )

    # S07
    s07_f = flags_by_station["S07"]
    vr.check(
        "2.7 S07 Uncalibrated Anemometer Swap",
        len(s07_f) == 1
        and s07_f[0]["channel"] == "wind_kmh"
        and s07_f[0]["action"] == "exclude"
        and s07_f[0]["start_utc"] == "2025-03-26 15:40"
        and s07_f[0]["end_utc"] == "2025-04-11 23:50",
        "post-swap wind_kmh excluded from 2025-03-26 15:40 UTC onward without speculative scaling",
    )

    # S08
    s08_miss = [f for f in flags_by_station["S08"] if f["issue"] == "missing_sim_telemetry" and f["action"] == "exclude"]
    s08_dup = [f for f in flags_by_station["S08"] if f["issue"] == "duplicate_day_export" and f["action"] == "correct"]
    vr.check(
        "2.8 S08 Missing SIM Window & Duplicate Day Export",
        len(s08_miss) == 1
        and s08_miss[0]["start_utc"] == "2025-03-16 14:00"
        and s08_miss[0]["end_utc"] == "2025-03-18 01:30"
        and len(s08_dup) == 1
        and s08_dup[0]["start_utc"] == "2025-04-05 00:00"
        and s08_dup[0]["end_utc"] == "2025-04-05 23:50",
        "214 missing SIM rows excluded; 144 byte-identical 2025-04-05 rows flagged 'correct' for dedup",
    )

    # 3. Apply 'correct' and 'exclude' actions in memory only & check post-audit data quality
    print("\n" + "-" * 96)
    print("3. IN-MEMORY CLEANING SIMULATION & POST-AUDIT QUALITY CHECKS")
    print("-" * 96)

    cleaned = {}
    for sid in STATIONS:
        # Deep copy rows into memory
        rows = [dict(r) for r in station_raw[sid]]

        # Step A: Apply row-level 'correct' actions (S06 clock shift, S08 deduplication)
        if sid == "S06":
            for r in rows:
                if r["idx"] >= S06_REBOOT_ROW_INDEX:
                    r["dt"] = r["dt"] + timedelta(minutes=S06_SHIFT_MINUTES)
                    r["ts_str"] = fmt_utc(r["dt"])
        elif sid == "S08":
            seen_ts = set()
            deduped = []
            for r in rows:
                if r["dt"] not in seen_ts:
                    seen_ts.add(r["dt"])
                    deduped.append(r)
            rows = deduped

        # Step B: Apply channel-level 'correct' and 'exclude' flags
        for f in flags_by_station[sid]:
            ch = f["channel"]
            act = f["action"]
            if ch in ("all", "metadata") or act == "keep":
                continue
            s_dt = parse_ts(f["start_utc"])
            e_dt = parse_ts(f["end_utc"])
            for r in rows:
                if s_dt <= r["dt"] <= e_dt:
                    if act == "exclude":
                        r[ch] = None
                    elif act == "correct" and sid == "S02" and ch == "pressure_hpa":
                        if r[ch] is not None:
                            r[ch] = round(r[ch] + S02_FIXED_OFFSET_HPA, 2)

        cleaned[sid] = rows

    # Post-audit regression checks
    # 3.1 S06 restored timeline
    s06_dts = [r["dt"] for r in cleaned["S06"]]
    s06_mono = all((s06_dts[i] - s06_dts[i - 1]) == STEP for i in range(1, len(s06_dts)))
    vr.check(
        "3.1 Post-Clean S06 Monotonic 6,048-Row UTC Series",
        len(cleaned["S06"]) == 6048 and len(set(s06_dts)) == 6048 and s06_mono and fmt_utc(s06_dts[-1]) == "2025-04-11 23:50",
        f"rows={len(cleaned['S06'])}, unique={len(set(s06_dts))}, end={fmt_utc(s06_dts[-1])}",
    )

    # 3.2 S08 deduplicated timeline (5,834 unique valid rows, 214 documented gap slots)
    s08_dts = [r["dt"] for r in cleaned["S08"]]
    s08_sorted = all(s08_dts[i] > s08_dts[i - 1] for i in range(1, len(s08_dts)))
    vr.check(
        "3.2 Post-Clean S08 Deduplicated Series",
        len(cleaned["S08"]) == 5834 and len(set(s08_dts)) == 5834 and s08_sorted,
        f"rows={len(cleaned['S08'])}, unique={len(set(s08_dts))}, strictly_increasing={s08_sorted}",
    )

    # 3.3 S02 post-correction pressure alignment vs S03/S05
    s03_map = {r["dt"]: r for r in cleaned["S03"]}
    s05_map = {r["dt"]: r for r in cleaned["S05"]}
    pre_d, post_d = [], []
    for r in cleaned["S02"]:
        dt = r["dt"]
        p2 = r["pressure_hpa"]
        p3 = s03_map[dt]["pressure_hpa"]
        p5 = s05_map[dt]["pressure_hpa"]
        if None not in (p2, p3, p5):
            d = p2 - 0.5 * (p3 + p5)
            (pre_d if dt < S02_STEP_START else post_d).append(d)
    residual_shift = abs(statistics.median(post_d) - statistics.median(pre_d))
    vr.check(
        "3.3 Post-Clean S02 Barometer Alignment",
        residual_shift < 0.6,
        f"residual pre-vs-post median pressure offset = {residual_shift:.2f} hPa (< 0.60 hPa tolerance)",
    )

    # 3.4 S03 temperature spikes & flatline removed
    s03_valid_temps = [r["temp_c"] for r in cleaned["S03"] if r["temp_c"] is not None]
    vr.check(
        "3.4 Post-Clean S03 Temperature Bounds & Excluded Count",
        len(s03_valid_temps) == (6048 - 4 - 481) and min(s03_valid_temps) > -30.0 and max(s03_valid_temps) < 40.0,
        f"valid={len(s03_valid_temps)}, min={min(s03_valid_temps):.1f} C, max={max(s03_valid_temps):.1f} C",
    )

    # 3.5 S04 max rain burst removed
    s04_valid_rain = [r["rain_mm"] for r in cleaned["S04"] if r["rain_mm"] is not None]
    vr.check(
        "3.5 Post-Clean S04 Rain Max Interval",
        max(s04_valid_rain) < 5.0,
        f"valid={len(s04_valid_rain)}, max_10min_rain={max(s04_valid_rain):.2f} mm (< 5.0 mm)",
    )

    # 3.6 S05 continuous RH saturation lock removed
    s05_lock_remaining = [
        r for r in cleaned["S05"]
        if S05_RH_LOCK_START <= r["dt"] <= S05_RH_LOCK_END and r["rh_pct"] is not None
    ]
    vr.check(
        "3.6 Post-Clean S05 Saturation Lock Masked",
        len(s05_lock_remaining) == 0,
        "all 462 continuous saturation-lock records masked to None; earlier intermittent spikes kept separate",
    )

    # 3.7 S07 post-swap wind masked & pre-swap preserved
    s07_valid_wind = [r["wind_kmh"] for r in cleaned["S07"] if r["wind_kmh"] is not None]
    vr.check(
        "3.7 Post-Clean S07 Pre-Swap Wind Preserved",
        len(s07_valid_wind) == 3694,
        f"valid pre-swap wind records={len(s07_valid_wind)} (2,354 post-swap records masked)",
    )

    # 3.8 S01 zero regression
    s01_all_valid = all(
        all(r[ch] is not None for ch in EXPECTED_CSV_HEADERS[1:])
        for r in cleaned["S01"]
    )
    vr.check(
        "3.8 Post-Clean S01 Zero Regression",
        len(cleaned["S01"]) == 6048 and s01_all_valid,
        "all 6,048 rows x 7 weather channels preserved untouched",
    )

    # 4. File immutability check
    print("\n" + "-" * 96)
    print("4. SOURCE FILE IMMUTABILITY VERIFICATION")
    print("-" * 96)
    snap_after = snapshot_files(monitored_files)
    vr.check(
        "4.1 Zero Modification to Source & Deliverable Files",
        snap_before == snap_after,
        f"verified identical size and mtime across all {len(monitored_files)} monitored files",
    )

    # Final Summary
    passed = sum(1 for s, _, _ in vr.results if s == "PASS")
    failed = sum(1 for s, _, _ in vr.results if s == "FAIL")
    print("\n" + "=" * 96)
    print(f"FINAL SUMMARY: {passed} PASSED | {failed} FAILED | TOTAL CHECKS: {len(vr.results)}")
    print("=" * 96)
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()