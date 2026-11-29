Full Name: Latambale Rutwik Rajendra  
Email: latambalerutwik2005@gmail.com  
Video Link: https://drive.google.com/file/d/1k33RPI2JnfFrDo37Q8xHWSnDVtOn0TOA/view?usp=sharing  
Run: python checker.py ./data

---

# Aeron Systems – Weather Station Data Quality Audit

## 1. Project Overview

This project performs a data-quality audit of a six-week weather dataset collected from eight automatic weather stations (S01–S08).

The objective is to identify unreliable measurements, investigate anomalies using station metadata, maintenance records and GPS NMEA logs, and determine whether affected data should be kept, corrected or excluded.

The project uses Python-based validation and evidence-driven decisions to produce a reproducible data-quality assessment.

## 2. Project Objectives

- Inspect weather observations from all eight stations.
- Identify sensor faults, timestamp errors, missing records and duplicate data.
- Investigate anomalies using GPS logs and maintenance history.
- Generate evidence-based data-quality flags.
- Validate the flags through automated verification.
- Document technical decisions and network health findings.

## 3. Dataset Description

The dataset contains six weeks of weather observations at 10-minute intervals.

| File / Folder | Description |
|---|---|
| `data/` | Weather observations for S01–S08 |
| `gps/` | GPS NMEA records for all eight stations |
| `stations.csv` | Station metadata, coordinates and elevation |
| `maintenance_log.md` | Maintenance history and technician notes |

### Weather Data Columns

| Column | Unit | Description |
|---|---|---|
| `timestamp_utc` | YYYY-MM-DD HH:MM | Logger timestamp |
| `temp_c` | °C | Air temperature |
| `rh_pct` | % | Relative humidity |
| `pressure_hpa` | hPa | Station pressure |
| `wind_kmh` | km/h | Mean wind speed |
| `wind_dir_deg` | Degrees | Wind direction |
| `rain_mm` | mm | Rainfall per interval |
| `ghi_wm2` | W/m² | Global horizontal irradiance |

## 4. Technologies Used

- **Python** – Data inspection, validation and processing
- **Pandas** – Tabular data analysis
- **CSV** – Weather observations and quality flags
- **NMEA GPS logs** – Timestamp and coordinate investigation
- **Git and GitHub** – Version control and project submission

## 5. Key Findings

The audit identified 15 data-quality flags across eight stations.

| Station | Important Finding | Action |
|---|---|---|
| S01 | No confirmed data-quality anomaly; retained as baseline | Keep |
| S02 | Pressure-board replacement caused approximately +6.7 hPa offset | Correct |
| S03 | Temperature rail spikes and prolonged sensor flatline | Exclude |
| S04 | Rainfall sensor clogging and abnormal rainfall burst | Exclude |
| S05 | Relative humidity saturation and GPS/metadata location discrepancy | Exclude / Correct |
| S06 | Six-hour logger timestamp offset after battery replacement | Correct |
| S07 | Wind-speed anomaly following anemometer replacement | Exclude |
| S08 | Missing SIM records and duplicated exported records | Correct / Exclude |

The final decisions are documented in `DECISIONS.md` and `flags.csv`.

## 6. Data Quality Flags

The generated `flags.csv` contains 15 flags across the eight stations.

It uses the following seven columns:

- `station_id`
- `channel`
- `start_utc`
- `end_utc`
- `issue`
- `action`
- `note`

Three action types are supported:

- `keep` – Retain reliable observations.
- `correct` – Apply an evidence-supported correction.
- `exclude` – Mask or exclude unreliable observations.

## 7. How to Run the Project

### Step 1: Clone the repository

```bash
git clone https://github.com/konnrutwik/rutwik-latambale.git
cd rutwik-latambale
```

### Step 2: Install dependencies

```bash
pip install pandas
```

### Step 3: Run the main checker

```bash
python checker.py ./data
```

The checker validates the station datasets and generates `flags.csv`.

### Step 4: Run verification

```bash
python verify_flags.py
```

The verification suite checks the flag structure, station-specific findings, timestamp corrections and data-quality decisions.

**Verification result: 25 PASSED | 0 FAILED**

## 8. Project Deliverables

| File | Purpose |
|---|---|
| `checker.py` | Main data-quality checking pipeline |
| `flags.csv` | Generated data-quality flags |
| `verify_flags.py` | Automated verification suite |
| `DECISIONS.md` | Technical reasoning and decision documentation |
| `report.pdf` | Network Health Report |
| `report.html` | HTML version of the report |
| `generate_report.py` | Report generation script |
| `ai_logs/` | Gemini conversation documentation |
| `data/` | Original weather datasets |
| `gps/` | Original GPS logs |
| `stations.csv` | Station metadata |
| `maintenance_log.md` | Maintenance records |

## 9. Network Health Report

The Network Health Report summarizes the condition of the eight stations, identified anomalies, data-quality decisions and important engineering findings.

Refer to `report.pdf` or `report.html` for the detailed report.

## 10. Project Demonstration

A screen-recorded demonstration explains the project workflow, checker execution, generated flags, verification results and Network Health Report.

**Video Link:** Provided in the first four lines of this README.

## 11. Repository

GitHub Repository:

https://github.com/konnrutwik/rutwik-latambale

---

**Project:** Aeron Systems Weather Station Data Quality Audit  
**Status:** Technical audit and verification completed.