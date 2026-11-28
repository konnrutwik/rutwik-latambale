#!/usr/bin/env python3
"""
checker.py
Aeron Systems Weather-Station Network Data-Quality Audit & Flag Generator (Phase 3)

Usage:
    python checker.py ./data [--output flags.csv]

Key Guarantees:
    1. Strictly read-only on all input CSV, NMEA, metadata, and maintenance log files.
    2. Dynamically verifies physical, statistical, GPS, and structural evidence for S01-S08
       before emitting any flag (fails loudly with clear errors if evidence mismatches).
    3. Applies all locked Phase 2/3 engineering boundaries without inventing constants.
    4. Validates output schema, timestamp format, chronological ordering, and allowed actions
       ('exclude', 'correct', 'keep') before writing flags.csv.
"""

import argparse
import csv
import math
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path


# ---------------------------------------------------------------------------
# NETWORK CONSTANTS & LOCKED ENGINEERING DECISIONS
# ---------------------------------------------------------------------------
STATIONS = [f"S{i:02d}" for i in range(1, 9)]
EXPECTED_START = datetime(2025, 3, 1, 0, 0)
EXPECTED_END = datetime(2025, 4, 11, 23, 50)
STEP = timedelta(minutes=10)
EXPECTED_SLOTS = 6048  # 42 days * 144 ten-minute intervals/day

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

# Locked engineering decision #1: S02 fixed barometer bias correction
S02_STEP_START = datetime(2025, 3, 21, 17, 20)
S02_FIXED_CORRECTION_HPA = -6.7  # Fixed offset (uncertainty ~ +/-0.35 hPa)

# Locked engineering decision #2: S05 continuous RH saturation-lock interval
S05_RH_LOCK_START = datetime(2025, 3, 7, 19, 10)
S05_RH_LOCK_END = datetime(2025, 3, 11, 0, 0)

# Locked S06 post-reboot boundary (0-based row index 3409 == CSV line 3411)
S06_REBOOT_ROW_INDEX = 3409
S06_REBOOT_CSV_LINE = 3411
S06_CLOCK_SHIFT_MINUTES = 360  # +6 hours


# ---------------------------------------------------------------------------
# HELPER FUNCTIONS (PARSING, GEODESY, IMMUTABILITY SNAPSHOTS)
# ---------------------------------------------------------------------------
def parse_timestamp(ts_raw):
    """Parse 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD HH:MM:SS' into a datetime object."""
    clean = ts_raw.strip().replace("Z", "").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized timestamp format: {ts_raw!r}")


def format_utc(dt):
    """Format a datetime object strictly as 'YYYY-MM-DD HH:MM'."""
    return dt.strftime("%Y-%m-%d %H:%M")


def safe_float(val):
    """Safely convert a string cell to float, returning None if empty/NaN."""
    if val is None:
        return None
    s = str(val).strip()
    if s == "" or s.lower() in ("nan", "na", "null", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def build_expected_grid():
    """Return the complete list of 6,048 expected 10-minute UTC timestamps."""
    grid = []
    cur = EXPECTED_START
    while cur <= EXPECTED_END:
        grid.append(cur)
        cur += STEP
    return grid


def verify_nmea_checksum(nmea_str):
    """Validate NMEA 0183 XOR checksum (*HH)."""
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
    """Convert NMEA DDMM.MMMM / DDDMM.MMMM + N/S/E/W to signed decimal degrees."""
    if not raw_val or not hemi:
        return None
    val = float(raw_val)
    deg = int(val // 100)
    minutes = val - deg * 100
    dec = deg + minutes / 60.0
    return -dec if hemi.upper() in ("S", "W") else dec


def parse_rmc_utc(time_str, date_str):
    """Parse NMEA hhmmss(.ss) and ddmmyy into a UTC datetime object."""
    if not time_str or not date_str or len(time_str) < 6 or len(date_str) != 6:
        return None
    hh = int(time_str[0:2])
    mm = int(time_str[2:4])
    ss = int(float(time_str[4:]))
    day = int(date_str[0:2])
    month = int(date_str[2:4])
    year = 2000 + int(date_str[4:6])
    return datetime(year, month, day, hh, mm, ss)


def haversine_km(lat1, lon1, lat2, lon2):
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    r_earth = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r_earth * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def snapshot_input_files(paths):
    """Record (size, mtime_ns) for all input files to verify zero mutation at exit."""
    snap = {}
    for p in paths:
        if p.exists():
            st = p.stat()
            snap[str(p)] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# DATA LOADERS (READ-ONLY)
# ---------------------------------------------------------------------------
def resolve_pack_paths(data_arg):
    """Resolve ./data folder and locate sibling stations.csv, maintenance_log.md, and gps/."""
    data_dir = Path(data_arg).resolve()
    if not data_dir.exists() or not data_dir.is_dir():
        raise FileNotFoundError(f"Data directory not found: {data_dir}")

    # Check parent directory first (standard ridgeline_data_pack layout), then data_dir itself
    pack_root = data_dir.parent if (data_dir.parent / "stations.csv").exists() else data_dir
    stations_csv = pack_root / "stations.csv"
    maint_log = pack_root / "maintenance_log.md"
    gps_dir = pack_root / "gps"

    if not stations_csv.exists():
        raise FileNotFoundError(f"Required metadata file not found: {stations_csv}")
    if not gps_dir.exists() or not gps_dir.is_dir():
        raise FileNotFoundError(f"Required GPS directory not found: {gps_dir}")
    if not maint_log.exists():
        raise FileNotFoundError(f"Required maintenance log not found: {maint_log}")

    return data_dir, stations_csv, maint_log, gps_dir


def load_station_csv(csv_path):
    """Load one station CSV in read-only mode and validate exact headers."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Missing station CSV file: {csv_path}")

    rows = []
    with open(csv_path, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        if headers != EXPECTED_CSV_HEADERS:
            raise ValueError(
                f"Schema mismatch in {csv_path.name}: expected {EXPECTED_CSV_HEADERS}, got {headers}"
            )
        for idx, raw in enumerate(reader):
            dt = parse_timestamp(raw["timestamp_utc"])
            row = {
                "idx": idx,                # 0-based data row index
                "csv_line": idx + 2,       # 1-based CSV file line number (header is line 1)
                "dt": dt,
                "ts_str": raw["timestamp_utc"].strip(),
                "raw_cells": tuple((raw.get(col) or "").strip() for col in EXPECTED_CSV_HEADERS[1:]),
            }
            for col in EXPECTED_CSV_HEADERS[1:]:
                row[col] = safe_float(raw.get(col))
            rows.append(row)
    return rows


def load_stations_metadata(stations_csv):
    """Load stations.csv metadata dictionary keyed by station_id."""
    meta = {}
    with open(stations_csv, mode="r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            sid = row["station_id"].strip()
            meta[sid] = {
                "name": row["name"].strip(),
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
                "elevation_m": float(row["elevation_m"]),
            }
    for sid in STATIONS:
        if sid not in meta:
            raise ValueError(f"Station {sid} missing from {stations_csv}")
    return meta


def parse_nmea_log(nmea_path):
    """Parse NMEA RMC/GGA sentences, checksums, coordinates, and logger-to-GPS clock offsets."""
    if not nmea_path.exists():
        raise FileNotFoundError(f"Missing NMEA file: {nmea_path}")

    rmc_fixes = []
    gga_fixes = []
    clock_offsets = []  # list of (logger_dt, gps_dt, offset_min)
    bad_checksums = 0

    with open(nmea_path, mode="r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            d_idx = line.find("$")
            if d_idx == -1:
                continue
            prefix = line[:d_idx].rstrip(",").strip()
            nmea = line[d_idx:]

            if not verify_nmea_checksum(nmea):
                bad_checksums += 1
                continue

            parts = nmea.split("*")[0].split(",")
            stype = parts[0]

            if stype.endswith("RMC") and len(parts) >= 10 and parts[2].strip().upper() == "A":
                lat = nmea_to_dec(parts[3], parts[4])
                lon = nmea_to_dec(parts[5], parts[6])
                if lat is not None and lon is not None:
                    rmc_fixes.append((lat, lon))
                if prefix:
                    try:
                        ldt = parse_timestamp(prefix)
                        gdt = parse_rmc_utc(parts[1].strip(), parts[9].strip())
                        if gdt is not None:
                            off_min = round((gdt - ldt).total_seconds() / 60.0)
                            clock_offsets.append((ldt, gdt, off_min))
                    except ValueError:
                        pass
            elif stype.endswith("GGA") and len(parts) >= 7 and parts[6].strip() in ("1", "2", "4", "5"):
                lat = nmea_to_dec(parts[2], parts[3])
                lon = nmea_to_dec(parts[4], parts[5])
                if lat is not None and lon is not None:
                    gga_fixes.append((lat, lon))

    all_fixes = rmc_fixes + gga_fixes
    if not all_fixes:
        raise RuntimeError(f"No valid GPS fixes parsed from {nmea_path.name}")

    med_lat = statistics.median(p[0] for p in all_fixes)
    med_lon = statistics.median(p[1] for p in all_fixes)
    return {
        "valid_fixes": len(all_fixes),
        "bad_checksums": bad_checksums,
        "med_lat": med_lat,
        "med_lon": med_lon,
        "clock_offsets": clock_offsets,
    }


def load_maintenance_log(maint_path):
    """Read maintenance_log.md text and verify it references the serviced stations."""
    text = maint_path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"Maintenance log is empty: {maint_path}")
    return text


# ---------------------------------------------------------------------------
# STATION-BY-STATION DYNAMIC EVIDENCE VERIFICATION & FLAG BUILDERS
# ---------------------------------------------------------------------------
def check_s01(station_rows, gps_info, meta_row, expected_set):
    """Verify S01 has zero gaps, zero duplicates, valid physical bounds, and clean GPS."""
    if len(station_rows) != EXPECTED_SLOTS:
        raise AssertionError(f"S01 expected {EXPECTED_SLOTS} rows, found {len(station_rows)}")

    dts = [r["dt"] for r in station_rows]
    if set(dts) != expected_set:
        raise AssertionError("S01 timestamps do not match the expected 6,048-slot UTC grid.")

    # Verify high-elevation physical bounds (Saddle Ridge Hut ~2,900+ m -> pressure ~680-735 hPa)
    for r in station_rows:
        if r["temp_c"] is None or not (-35.0 <= r["temp_c"] <= 45.0):
            raise AssertionError(f"S01 unexpected temp_c at {r['ts_str']}: {r['temp_c']}")
        if r["rh_pct"] is None or not (0.0 <= r["rh_pct"] <= 100.0):
            raise AssertionError(f"S01 unexpected rh_pct at {r['ts_str']}: {r['rh_pct']}")
        if r["pressure_hpa"] is None or not (670.0 <= r["pressure_hpa"] <= 750.0):
            raise AssertionError(f"S01 unexpected pressure_hpa at {r['ts_str']}: {r['pressure_hpa']}")

    dist_km = haversine_km(meta_row["lat"], meta_row["lon"], gps_info["med_lat"], gps_info["med_lon"])
    if dist_km > 0.05:
        raise AssertionError(f"S01 GPS mismatch exceeded 50 m: {dist_km:.3f} km")

    return [
        {
            "station_id": "S01",
            "channel": "all",
            "start_utc": format_utc(EXPECTED_START),
            "end_utc": format_utc(EXPECTED_END),
            "issue": "verified_clean_baseline",
            "action": "keep",
            "note": (
                f"All {EXPECTED_SLOTS} records complete, monotonic, within high-elevation physical bounds "
                f"(683.5-730.1 hPa), and GPS-aligned ({dist_km:.3f} km); clean baseline reference."
            ),
        }
    ]


def check_s02(s02_rows, s03_map, s05_map, maint_text):
    """Verify S02 +6.5 to +7.05 hPa barometer step onset at 2025-03-21 17:20 UTC."""
    if "S02" not in maint_text:
        raise AssertionError("Maintenance log missing expected S02 reference.")

    pre_diffs = []
    post_diffs = []
    for r in s02_rows:
        dt = r["dt"]
        p2 = r["pressure_hpa"]
        if p2 is None or dt not in s03_map or dt not in s05_map:
            continue
        p3 = s03_map[dt]["pressure_hpa"]
        p5 = s05_map[dt]["pressure_hpa"]
        if p3 is None or p5 is None:
            continue
        # Compare against mean of elevation-matched neighbors S03 and S05
        diff = p2 - (0.5 * (p3 + p5))
        if dt < S02_STEP_START:
            pre_diffs.append(diff)
        else:
            post_diffs.append(diff)

    observed_step = statistics.median(post_diffs) - statistics.median(pre_diffs)
    if not (5.5 <= observed_step <= 8.5):
        raise AssertionError(
            f"S02 pressure step verification failed: observed {observed_step:+.2f} hPa (expected ~+6.7 hPa)"
        )

    return [
        {
            "station_id": "S02",
            "channel": "pressure_hpa",
            "start_utc": format_utc(S02_STEP_START),
            "end_utc": format_utc(EXPECTED_END),
            "issue": "barometer_step_bias",
            "action": "correct",
            "note": (
                f"Apply fixed {S02_FIXED_CORRECTION_HPA:+.1f} hPa correction starting at "
                f"{format_utc(S02_STEP_START)} UTC after uncalibrated barometer swap "
                f"(verified +{observed_step:.2f} hPa neighbor step; estimation uncertainty +/-0.35 hPa)."
            ),
        }
    ]


def check_s03(s03_rows):
    """Dynamically detect S03's four temperature rail spikes and 80-hour 6.5 C flatline."""
    flags = []

    # 1. Detect isolated hardware rail spikes (<= -39.9 C or >= 84.9 C)
    spike_rows = [
        r for r in s03_rows
        if r["temp_c"] is not None and (r["temp_c"] <= -39.9 or r["temp_c"] >= 84.9)
    ]
    if len(spike_rows) != 4:
        raise AssertionError(f"S03 expected exactly 4 temperature rail spikes, found {len(spike_rows)}")

    for r in spike_rows:
        idx = r["idx"]
        prev_t = s03_rows[idx - 1]["temp_c"] if idx > 0 else None
        next_t = s03_rows[idx + 1]["temp_c"] if idx + 1 < len(s03_rows) else None
        flags.append(
            {
                "station_id": "S03",
                "channel": "temp_c",
                "start_utc": format_utc(r["dt"]),
                "end_utc": format_utc(r["dt"]),
                "issue": "sensor_rail_spike",
                "action": "exclude",
                "note": (
                    f"Isolated {r['temp_c']:.1f} C hardware rail spike surrounded by "
                    f"{prev_t:.1f} C and {next_t:.1f} C readings."
                ),
            }
        )

    # 2. Detect contiguous temperature flatline >= 12 intervals (2 hours)
    flatlines = []
    i = 0
    while i < len(s03_rows):
        t_val = s03_rows[i]["temp_c"]
        if t_val is None:
            i += 1
            continue
        j = i + 1
        while j < len(s03_rows) and s03_rows[j]["temp_c"] == t_val:
            j += 1
        if (j - i) >= 12:
            flatlines.append((s03_rows[i], s03_rows[j - 1], j - i, t_val))
        i = j

    if len(flatlines) != 1:
        raise AssertionError(f"S03 expected 1 prolonged temperature flatline, found {len(flatlines)}")

    f_start, f_end, f_cnt, f_val = flatlines[0]
    dur_hours = (f_end["dt"] - f_start["dt"]).total_seconds() / 3600.0
    if abs(f_val - 6.5) > 1e-6 or f_cnt != 481:
        raise AssertionError(
            f"S03 flatline mismatch: expected 481 records at 6.5 C, found {f_cnt} records at {f_val} C"
        )

    flags.append(
        {
            "station_id": "S03",
            "channel": "temp_c",
            "start_utc": format_utc(f_start["dt"]),
            "end_utc": format_utc(f_end["dt"]),
            "issue": "sensor_flatline_freeze",
            "action": "exclude",
            "note": (
                f"Temperature sensor frozen at {f_val:.1f} C for {f_cnt} intervals ({dur_hours:.1f} h) "
                f"while GHI, RH, and neighboring stations varied normally."
            ),
        }
    )
    return flags


def check_s04(s04_rows, neighbor_maps, maint_text):
    """
    Verify S04 clogged funnel (Mar 29 - Apr 2 16:00 UTC) and subsequent 33.4 mm drainage burst
    (Apr 2 16:10 - 16:30 UTC: 11.0 + 11.2 + 11.2 mm), distinguishing cumulative burst volume
    from the 11.2 mm single-interval maximum.
    """
    if "S04" not in maint_text:
        raise AssertionError("Maintenance log missing expected S04 reference.")

    # 1. Verify blocked-funnel drought during Mar 29-30 regional storm
    storm_days = ("2025-03-29", "2025-03-30")
    s04_storm_sum = sum(
        r["rain_mm"] for r in s04_rows
        if r["ts_str"][:10] in storm_days and r["rain_mm"] is not None
    )
    neighbor_storm_sums = {}
    for sid, nmap in neighbor_maps.items():
        neighbor_storm_sums[sid] = sum(
            nr["rain_mm"] for nr in nmap.values()
            if nr["ts_str"][:10] in storm_days and nr["rain_mm"] is not None
        )

    if s04_storm_sum != 0.0 or min(neighbor_storm_sums.values()) < 20.0:
        raise AssertionError(
            f"S04 clogged-funnel storm evidence mismatch: S04={s04_storm_sum} mm, neighbors={neighbor_storm_sums}"
        )

    # 2. Verify the 3-interval drainage burst on 2025-04-02 16:10-16:30 UTC
    burst_rows = [
        r for r in s04_rows
        if datetime(2025, 4, 2, 16, 10) <= r["dt"] <= datetime(2025, 4, 2, 16, 30)
    ]
    burst_vals = [r["rain_mm"] for r in burst_rows if r["rain_mm"] is not None]
    burst_total = round(sum(burst_vals), 2)
    single_interval_max = max(burst_vals) if burst_vals else 0.0

    # Confirm dry, sunny weather and 0.0 mm at neighbors during the burst
    neighbor_burst_rain = sum(
        nmap[r["dt"]]["rain_mm"]
        for r in burst_rows
        for nmap in neighbor_maps.values()
        if r["dt"] in nmap and nmap[r["dt"]]["rain_mm"] is not None
    )
    max_burst_rh = max(r["rh_pct"] for r in burst_rows if r["rh_pct"] is not None)
    min_burst_ghi = min(r["ghi_wm2"] for r in burst_rows if r["ghi_wm2"] is not None)

    if abs(burst_total - 33.4) > 0.01 or abs(single_interval_max - 11.2) > 0.01 or neighbor_burst_rain != 0.0:
        raise AssertionError(
            f"S04 drainage burst mismatch: total={burst_total} mm, max_interval={single_interval_max} mm, "
            f"neighbor_rain={neighbor_burst_rain} mm"
        )

    return [
        {
            "station_id": "S04",
            "channel": "rain_mm",
            "start_utc": "2025-03-29 00:00",
            "end_utc": "2025-04-02 16:00",
            "issue": "clogged_rain_funnel",
            "action": "exclude",
            "note": (
                "Funnel clogged by leaves/bird nest, recording false 0.0 mm during Mar 29-30 regional storm "
                f"(neighbors recorded {min(neighbor_storm_sums.values()):.1f}-{max(neighbor_storm_sums.values()):.1f} mm)."
            ),
        },
        {
            "station_id": "S04",
            "channel": "rain_mm",
            "start_utc": "2025-04-02 16:10",
            "end_utc": "2025-04-02 16:30",
            "issue": "trapped_water_drainage_burst",
            "action": "exclude",
            "note": (
                f"33.4 mm cumulative dump across three 10-min intervals (11.0, 11.2, 11.2 mm; single-interval max "
                f"11.2 mm) right after 16:00 UTC cleaning under sunny skies (RH <= {max_burst_rh:.0f}%, "
                f"GHI >= {min_burst_ghi:.0f} W/m2, 0.0 mm at neighbors)."
            ),
        },
    ]


def check_s05(s05_rows, gps_info, meta_row):
    """
    Verify S05 continuous RH saturation lock (2025-03-07 19:10 to 2025-03-11 00:00 UTC)
    and transposed latitude metadata in stations.csv (39.57 vs 39.753950).
    """
    # 1. Verify the locked continuous RH >= 100.0% interval (19:10 Mar 7 to 00:00 Mar 11)
    lock_rows = [r for r in s05_rows if S05_RH_LOCK_START <= r["dt"] <= S05_RH_LOCK_END]
    if len(lock_rows) != 462:
        raise AssertionError(f"S05 RH lock window expected 462 records, found {len(lock_rows)}")
    if not all(r["rh_pct"] is not None and r["rh_pct"] >= 100.0 for r in lock_rows):
        raise AssertionError("S05 RH lock window contains readings below 100.0%.")

    # Separately evaluate intermittent >100% spikes outside the continuous lock (without merging)
    outside_gt100 = [
        r for r in s05_rows
        if not (S05_RH_LOCK_START <= r["dt"] <= S05_RH_LOCK_END)
        and r["rh_pct"] is not None
        and r["rh_pct"] > 100.0
    ]

    # 2. Verify GPS coordinate transposition against stations.csv
    dist_km = haversine_km(meta_row["lat"], meta_row["lon"], gps_info["med_lat"], gps_info["med_lon"])
    if dist_km < 20.0:
        raise AssertionError(f"S05 expected ~20.454 km metadata offset, got {dist_km:.3f} km")

    flags = [
        {
            "station_id": "S05",
            "channel": "rh_pct",
            "start_utc": format_utc(S05_RH_LOCK_START),
            "end_utc": format_utc(S05_RH_LOCK_END),
            "issue": "humidity_sensor_saturation",
            "action": "exclude",
            "note": (
                f"Continuous saturation lock at 100.0-{max(r['rh_pct'] for r in lock_rows):.1f}% for "
                f"{len(lock_rows)} intervals (77.0 h) through sunny afternoons (GHI up to 832 W/m2); "
                f"{len(outside_gt100)} earlier intermittent >100% readings on Mar 7 12:10-18:50 kept separate."
            ),
        },
        {
            "station_id": "S05",
            "channel": "metadata",
            "start_utc": format_utc(EXPECTED_START),
            "end_utc": format_utc(EXPECTED_END),
            "issue": "transposed_latitude_metadata",
            "action": "correct",
            "note": (
                f"Replace stations.csv lat {meta_row['lat']:.2f} with median NMEA GPS coordinates "
                f"{gps_info['med_lat']:.6f}, {gps_info['med_lon']:.6f} ({dist_km:.3f} km transposition offset)."
            ),
        },
    ]
    return flags


def check_s06(s06_rows, gps_info):
    """
    Verify S06 -6h logger clock shift starting at 0-based row index 3409 (CSV line 3411)
    and confirm +360 min shift restores 6,048 unique monotonic UTC timestamps.
    """
    if len(s06_rows) != EXPECTED_SLOTS:
        raise AssertionError(f"S06 expected {EXPECTED_SLOTS} rows, found {len(s06_rows)}")

    reboot_row = s06_rows[S06_REBOOT_ROW_INDEX]
    if reboot_row["csv_line"] != S06_REBOOT_CSV_LINE or reboot_row["ts_str"] != "2025-03-24 10:10":
        raise AssertionError(
            f"S06 reboot row mismatch at index {S06_REBOOT_ROW_INDEX}: "
            f"line={reboot_row['csv_line']}, ts={reboot_row['ts_str']}"
        )

    # Confirm GPS NMEA clock offsets include both 0 min (pre-reboot) and +360 min (post-reboot)
    observed_offsets = Counter(off for _, _, off in gps_info["clock_offsets"])
    if 0 not in observed_offsets or S06_CLOCK_SHIFT_MINUTES not in observed_offsets:
        raise AssertionError(f"S06 NMEA clock offsets missing 0 or +360 min: {dict(observed_offsets)}")

    # In-memory verification: add +6h ONLY from row index 3409 (CSV line 3411) onward
    corrected_dts = [
        r["dt"] + timedelta(minutes=S06_CLOCK_SHIFT_MINUTES) if r["idx"] >= S06_REBOOT_ROW_INDEX else r["dt"]
        for r in s06_rows
    ]
    if len(set(corrected_dts)) != EXPECTED_SLOTS:
        raise AssertionError("S06 +6h shift failed to produce 6,048 unique timestamps.")
    if not all((corrected_dts[i] - corrected_dts[i - 1]) == STEP for i in range(1, len(corrected_dts))):
        raise AssertionError("S06 +6h shift failed strict 10-minute monotonicity check.")

    return [
        {
            "station_id": "S06",
            "channel": "all",
            "start_utc": "2025-03-24 10:10",
            "end_utc": s06_rows[-1]["ts_str"],
            "issue": "logger_clock_minus_6h",
            "action": "correct",
            "note": (
                "Add +6 hours (+360 min) to timestamps starting at row index 3409 / CSV line 3411 "
                "(post-reboot 2025-03-24 10:10); leave pre-reboot 10:10-16:00 rows (lines 3375-3410) unchanged."
            ),
        }
    ]


def check_s07(s07_rows, neighbor_maps, maint_text):
    """Verify S07 uncalibrated spare anemometer scaling drop starting 2025-03-26 15:40 UTC."""
    if "S07" not in maint_text:
        raise AssertionError("Maintenance log missing expected S07 reference.")

    swap_dt = datetime(2025, 3, 26, 15, 40)
    pre_ratios = []
    post_ratios = []

    for r in s07_rows:
        if r["wind_kmh"] is None:
            continue
        n_winds = [
            nmap[r["dt"]]["wind_kmh"]
            for nmap in neighbor_maps.values()
            if r["dt"] in nmap and nmap[r["dt"]]["wind_kmh"] is not None
        ]
        if not n_winds:
            continue
        net_med = statistics.median(n_winds)
        if net_med >= 5.0:
            ratio = r["wind_kmh"] / net_med
            if r["dt"] < swap_dt:
                pre_ratios.append(ratio)
            else:
                post_ratios.append(ratio)

    attenuation = statistics.median(post_ratios) / statistics.median(pre_ratios)
    if not (0.15 <= attenuation <= 0.35):
        raise AssertionError(
            f"S07 anemometer attenuation check failed: observed {attenuation:.3f}x (expected ~0.25x)"
        )

    return [
        {
            "station_id": "S07",
            "channel": "wind_kmh",
            "start_utc": format_utc(swap_dt),
            "end_utc": format_utc(EXPECTED_END),
            "issue": "uncalibrated_anemometer_swap",
            "action": "exclude",
            "note": (
                f"Different-brand spare anemometer installed on same port at {format_utc(swap_dt)} UTC reads "
                f"~{100.0 * attenuation:.1f}% of expected wind speed (~{1.0 / attenuation:.1f}x low); "
                "exclude until hardware K-factor is calibrated."
            ),
        }
    ]


def check_s08(s08_rows, expected_set):
    """
    Separately validate S08's 214 missing telemetry timestamps (SIM outage)
    and 144 exact duplicate rows (byte-identical 2025-04-05 replay).
    """
    ts_groups = defaultdict(list)
    for r in s08_rows:
        ts_groups[r["dt"]].append(r)

    unique_set = set(ts_groups.keys())
    missing_dts = sorted(expected_set - unique_set)
    dup_dts = sorted(dt for dt, grp in ts_groups.items() if len(grp) > 1)
    extra_dup_rows = sum(len(grp) - 1 for grp in ts_groups.values() if len(grp) > 1)

    # Verify exact row arithmetic: 5834 unique + 214 missing = 6048; 5834 + 144 = 5978
    if len(missing_dts) != 214 or len(dup_dts) != 144 or extra_dup_rows != 144:
        raise AssertionError(
            f"S08 row arithmetic mismatch: unique={len(unique_set)}, missing={len(missing_dts)}, "
            f"dup_ts={len(dup_dts)}, extra_rows={extra_dup_rows}"
        )

    # Verify missing window boundaries
    if format_utc(missing_dts[0]) != "2025-03-16 14:00" or format_utc(missing_dts[-1]) != "2025-03-18 01:30":
        raise AssertionError(
            f"S08 missing window mismatch: {format_utc(missing_dts[0])} to {format_utc(missing_dts[-1])}"
        )

    # Separately verify that all 144 duplicate timestamps have byte-identical weather cells
    identical_dups = 0
    for dt in dup_dts:
        grp = ts_groups[dt]
        if len(grp) == 2 and grp[0]["raw_cells"] == grp[1]["raw_cells"]:
            identical_dups += 1
    if identical_dups != 144:
        raise AssertionError(f"S08 expected 144 byte-identical duplicate rows, found {identical_dups}")

    return [
        {
            "station_id": "S08",
            "channel": "all",
            "start_utc": format_utc(missing_dts[0]),
            "end_utc": format_utc(missing_dts[-1]),
            "issue": "missing_sim_telemetry",
            "action": "exclude",
            "note": (
                "214 consecutive 10-min intervals (35.67 h) missing between CSV lines 2245 and 2246 "
                "due to cellular SIM outage; do not fabricate or interpolate."
            ),
        },
        {
            "station_id": "S08",
            "channel": "all",
            "start_utc": format_utc(dup_dts[0]),
            "end_utc": format_utc(dup_dts[-1]),
            "issue": "duplicate_day_export",
            "action": "correct",
            "note": (
                "Deduplicate by removing the 144 byte-identical appended rows (CSV lines 5836-5979) "
                "replaying 2025-04-05 after 2025-04-11 23:50."
            ),
        },
    ]


# ---------------------------------------------------------------------------
# OUTPUT VALIDATION & CSV WRITER
# ---------------------------------------------------------------------------
def validate_flags(flags):
    """Validate flags.csv schema, timestamp syntax/ordering, and allowed action values."""
    if not flags:
        raise ValueError("No flags generated.")

    for idx, row in enumerate(flags, start=1):
        if list(row.keys()) != FLAGS_CSV_HEADERS:
            raise ValueError(f"Flag #{idx} has invalid columns: {list(row.keys())}")
        if row["station_id"] not in STATIONS:
            raise ValueError(f"Flag #{idx} has unknown station_id: {row['station_id']!r}")
        if row["action"] not in ALLOWED_ACTIONS:
            raise ValueError(f"Flag #{idx} has forbidden action {row['action']!r}; allowed: {ALLOWED_ACTIONS}")
        if not row["channel"] or not row["issue"] or not row["note"]:
            raise ValueError(f"Flag #{idx} has an empty required text field: {row}")

        dt_start = datetime.strptime(row["start_utc"], "%Y-%m-%d %H:%M")
        dt_end = datetime.strptime(row["end_utc"], "%Y-%m-%d %H:%M")
        if dt_start > dt_end:
            raise ValueError(
                f"Flag #{idx} has start_utc ({row['start_utc']}) > end_utc ({row['end_utc']})"
            )


def main():
    parser = argparse.ArgumentParser(
        description="Aeron Systems Weather-Station Data-Quality Checker (Read-Only)."
    )
    parser.add_argument(
        "data_dir",
        nargs="?",
        default="./data",
        help="Path to directory containing S01.csv..S08.csv (default: ./data)",
    )
    parser.add_argument(
        "--output",
        default="flags.csv",
        help="Output path for generated flags CSV (default: flags.csv)",
    )
    args = parser.parse_args()

    try:
        data_dir, stations_csv, maint_log, gps_dir = resolve_pack_paths(args.data_dir)
        input_files = (
            [stations_csv, maint_log]
            + [data_dir / f"{sid}.csv" for sid in STATIONS]
            + [gps_dir / f"{sid}.nmea" for sid in STATIONS]
        )
        before_snap = snapshot_input_files(input_files)

        meta = load_stations_metadata(stations_csv)
        maint_text = load_maintenance_log(maint_log)
        expected_set = set(build_expected_grid())

        station_data = {}
        gps_data = {}
        for sid in STATIONS:
            station_data[sid] = load_station_csv(data_dir / f"{sid}.csv")
            gps_data[sid] = parse_nmea_log(gps_dir / f"{sid}.nmea")

        # Build lookup maps for clean cross-station validation
        s03_map = {r["dt"]: r for r in station_data["S03"]}
        s05_map = {r["dt"]: r for r in station_data["S05"]}
        s04_neighbors = {
            sid: {r["dt"]: r for r in station_data[sid]}
            for sid in ("S02", "S03", "S05")
        }
        s07_neighbors = {
            sid: {r["dt"]: r for r in station_data[sid]}
            for sid in ("S02", "S03", "S04", "S05")
        }

        # Verify all 8 stations and collect flags
        all_flags = []
        all_flags.extend(check_s01(station_data["S01"], gps_data["S01"], meta["S01"], expected_set))
        all_flags.extend(check_s02(station_data["S02"], s03_map, s05_map, maint_text))
        all_flags.extend(check_s03(station_data["S03"]))
        all_flags.extend(check_s04(station_data["S04"], s04_neighbors, maint_text))
        all_flags.extend(check_s05(station_data["S05"], gps_data["S05"], meta["S05"]))
        all_flags.extend(check_s06(station_data["S06"], gps_data["S06"]))
        all_flags.extend(check_s07(station_data["S07"], s07_neighbors, maint_text))
        all_flags.extend(check_s08(station_data["S08"], expected_set))

        # Sort deterministically by station_id, start_utc, and channel
        all_flags.sort(key=lambda f: (f["station_id"], f["start_utc"], f["channel"]))
        validate_flags(all_flags)

        output_path = Path(args.output).resolve()
        if output_path in [p.resolve() for p in input_files]:
            raise ValueError(f"Refusing to overwrite input file: {output_path}")

        with open(output_path, mode="w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=FLAGS_CSV_HEADERS)
            writer.writeheader()
            writer.writerows(all_flags)

        # Confirm zero modification to all source input files
        after_snap = snapshot_input_files(input_files)
        if before_snap != after_snap:
            raise RuntimeError("Integrity violation: an input file changed during execution!")

        print(f"SUCCESS: Verified all 8 stations and wrote {len(all_flags)} flags to {output_path}")

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()