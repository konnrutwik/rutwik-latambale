# Aeron Systems Weather-Station Network — Data-Quality Audit & Engineering Decisions (`DECISIONS.md`)

**Audit Period:** `2025-03-01 00:00` to `2025-04-11 23:50 UTC` (42 days; 6,048 expected 10-minute intervals per station)  
**Scope:** Stations `S01`–`S08` (`data/*.csv`), GPS NMEA logs (`gps/*.nmea`), `stations.csv`, and `maintenance_log.md`  
**Automated Deliverables:** `checker.py` (read-only audit generator), `flags.csv` (15 validated entries), `verify_flags.py` (25/25 PASS)  

---

## 1. Executive Network Health Summary

Across the 8-station network, **1 station (`S01`)** passed all completeness, physical-bound, and GPS checks cleanly (`keep`). The remaining **7 stations (`S02`–`S08`)** exhibited 14 distinct data-quality, metadata, or telemetry issues across `flags.csv`: **10 `exclude` windows** (unrecoverable sensor faults, clogged precipitation, or missing cellular packets) and **4 `correct` actions** (deterministic barometer bias removal, metadata coordinate fix, UTC clock realignment, and duplicate-day deduplication). All raw input files remain unmodified.

| Station | Site Name | Flagged Channel(s) | Action(s) | Primary Root Cause |
| :--- | :--- | :--- | :--- | :--- |
| **`S01`** | Saddle Ridge Hut | `all` | `keep` | Clean high-elevation baseline reference (`6,048/6,048` valid rows; `0.007 km` GPS match). |
| **`S02`** | North Mesa School | `pressure_hpa` | `correct` | Uncalibrated barometer replacement introduced `+6.7 hPa` positive step offset. |
| **`S03`** | Valley Library | `temp_c` (5 flags) | `exclude` | Four isolated `-40/85 °C` ADC/rail spikes and one 80.0-hour freeze at `6.5 °C`. |
| **`S04`** | Foothills Comm. Garden | `rain_mm` (2 flags) | `exclude` | Funnel clogged during Mar 29–30 storm; `33.4 mm` trapped water dumped upon clearing. |
| **`S05`** | Eastside Rec Centre | `rh_pct`, `metadata` | `exclude`, `correct` | RH probe waterlogged (`100–105%`, 77.0 h); `stations.csv` latitude transposed (`39.57`). |
| **`S06`** | South Hills Fire Station | `all` | `correct` | Post-battery-reboot logger clock booted into local time (`UTC-6`, `-360 min` shift). |
| **`S07`** | Riverbend Farm | `wind_kmh` | `exclude` | Different-brand spare anemometer wired to same port reads `~24.9%` (`~4.0x` low). |
| **`S08`** | Plains Grange Hall | `all` (2 flags) | `exclude`, `correct` | 214 missing intervals (SIM outage); 144 byte-identical duplicate rows (`2025-04-05`). |

---

## 2. Station-by-Station Findings & Locked Engineering Decisions

* **`S01` (`all` | `2025-03-01 00:00`–`2025-04-11 23:50 UTC` | `keep`):** Verified complete (`6,048` monotonic rows, zero nulls/duplicates). Station pressure (`683.5–730.1 hPa`) is physically consistent with Saddle Ridge Hut's high elevation (`~108–122 hPa` below valley stations `S02`/`S04`), and NMEA GPS median coordinates match `stations.csv` within `0.007 km`.
* **`S02` (`pressure_hpa` | `2025-03-21 17:20`–`2025-04-11 23:50 UTC` | `correct`):** Following the `2025-03-21` barometer replacement (`maintenance_log.md`), `S02` jumped abruptly at `17:20 UTC` relative to elevation-matched neighbors `S03` and `S05` (confirmed `+6.5 to +7.05 hPa` step). A fixed **`-6.7 hPa`** offset is specified (`action = correct`), reducing post-audit residual median offset against `S03`/`S05` to `0.10 hPa`.
* **`S03` (`temp_c` | 5 windows | `exclude`):**
  1. **Four isolated hardware rail spikes (`exclude`):** Single-sample full-scale excursions at `2025-03-05 14:20` (`-40.0 °C`), `2025-03-12 03:40` (`85.0 °C`), `2025-04-02 22:10` (`-40.0 °C`), and `2025-04-08 09:50 UTC` (`85.0 °C`), each bounded immediately by normal ambient temperatures (`-3.5` to `8.6 °C`).
  2. **80-hour sensor freeze (`2025-03-18 06:00`–`2025-03-21 14:00 UTC` | `exclude`):** `temp_c` locked at `6.5 °C` for `481` consecutive intervals (`80.0 h`) while concurrent `ghi_wm2`, `rh_pct`, and neighbor stations exhibited normal diurnal cycles.
* **`S04` (`rain_mm` | 2 windows | `exclude`):**
  1. **Clogged funnel (`2025-03-29 00:00`–`2025-04-02 16:00 UTC` | `exclude`):** Recorded `0.0 mm` throughout the March 29–30 regional storm while neighboring stations (`S02`, `S03`, `S05`) accumulated `25–35 mm`.
  2. **Drainage dump burst (`2025-04-02 16:10`–`2025-04-02 16:30 UTC` | `exclude`):** Immediately after funnel cleaning (`maintenance_log.md`), trapped water drained across three 10-minute intervals (`11.0`, `11.2`, and `11.2 mm`), producing a **`33.4 mm` cumulative artifact** (distinct from the **`11.2 mm` single-interval maximum**) under sunny skies (`RH <= 30%`, `GHI >= 523 W/m²`, `0.0 mm` at neighbors).
* **`S05` (`rh_pct` & `metadata`):**
  1. **Continuous saturation lock (`rh_pct` | `2025-03-07 19:10`–`2025-03-11 00:00 UTC` | `exclude`):** Probe locked continuously at `100.0–105.0%` for `462` intervals (`77.0 h`) through dry sunny afternoons (`GHI` up to `832 W/m²`; neighbors at `12–27%`). Earlier intermittent `>100%` spikes on `2025-03-07 12:10–18:50 UTC` were intentionally not merged into this unbroken saturation window.
  2. **Transposed latitude (`metadata` | `2025-03-01 00:00`–`2025-04-11 23:50 UTC` | `correct`):** `stations.csv` lists `39.57, -104.8957`, whereas `1,146` valid NMEA fixes place Eastside Rec Centre at **`39.753950, -104.895690`** (`20.454 km` transposition error).
* **`S06` (`all` | `2025-03-24 10:10`–`2025-04-11 17:50 UTC` | `correct`):** Following battery replacement after `2025-03-24 16:00 UTC`, the logger booted into `UTC-6` (`+360 min` GPS-to-logger offset verified across `435` post-reboot `$GPRMC` sentences). Because the first `36` post-reboot rows (`CSV lines 3411–3446`, logged `2025-03-24 10:10–16:00`) overlap morning timestamps (`lines 3375–3410`) with distinct afternoon weather data, **`+360 minutes` is applied strictly starting at 0-based row index `3409` (`CSV line 3411`)**, restoring `6,048` unique monotonic UTC rows.
* **`S07` (`wind_kmh` | `2025-03-26 15:40`–`2025-04-11 23:50 UTC` | `exclude`):** After fitting a different-brand spare anemometer on the same pulse port, `S07` wind speed dropped abruptly at `15:40 UTC` from `1.036x` of network median wind to `0.258x` (`~24.9%` of expected speed; `~4.0x` low) while tracking neighbor fluctuations (`r = 0.42–0.50`). Excluded rather than rescaled because the spare rotor's datasheet pulse-per-revolution `K-factor` and low-wind stall threshold are unknown.
* **`S08` (`all` | 2 windows):**
  1. **Missing telemetry (`2025-03-16 14:00`–`2025-03-18 01:30 UTC` | `exclude`):** `214` consecutive 10-minute slots (`35.67 h`) absent between `CSV lines 2245` and `2246` due to a cellular SIM outage; never interpolated.
  2. **Duplicate day export (`2025-04-05 00:00`–`2025-04-05 23:50 UTC` | `correct`):** `144` rows appended at the end of `S08.csv` (`lines 5836–5979`) replay `2025-04-05` byte-for-byte identically across all weather columns (`lines 4828–4971`); resolved via deduplication (`5,834` unique valid rows retained).

---

## 3. Least Certain Engineering Decision & Missing Evidence

* **Least Certain Decision:** Using a fixed **`-6.7 hPa`** offset for `S02` (`2025-03-21 17:20 UTC` onward) rather than excluding the post-swap barometer series.
* **Evidence For:** The offset is a physically expected zero-point bias from an uncalibrated replacement barometer (`maintenance_log.md`), remains stable across three weeks (`~+6.5 to +7.05 hPa`), and aligns `S02` within `0.10 hPa` median residual of `S03`/`S05`.
* **Evidence Against & Missing Information:** Neighboring stations sit at slightly different elevations and microclimates, introducing a **`±0.35 hPa` estimation uncertainty** (plus potential temperature-compensation drift). Neither the replacement barometer's factory calibration sheet nor a co-located reference barometer reading is present in the data pack; field verification next week is required to confirm the exact offset.

---

## 4. Prioritized Field Technician Dispatch Plan (Next Week)

No physical repairs have been performed yet; the following prioritized field actions are recommended for next week's technician visits:

1. **Priority 1 — `S07` (Riverbend Farm):** Configure the data logger's pulse-per-revolution (`K-factor`) calibration constant for the different-brand replacement anemometer (or replace with a standard-model anemometer) and verify readings against a handheld reference anemometer.
2. **Priority 2 — `S02` (North Mesa School):** Perform a co-located reference barometer check to measure the exact zero-point offset of the `2025-03-21` replacement sensor and calibrate the logger firmware.
3. **Priority 3 — `S03` (Valley Library):** Inspect thermistor wiring harness, connector moisture seals, and ADC input channel for the intermittent `-40/85 °C` open/short rail faults and the 80-hour `6.5 °C` freeze; replace the temperature probe if faults recur.
4. **Priority 4 — `S06` (South Hills Fire Station):** Verify logger firmware NTP/GPS clock-sync settings and backup RTC coin-cell battery so future power cycles retain `UTC` instead of reverting to `UTC-6`.
5. **Priority 5 — `S04` (Foothills Community Garden):** Install a debris screen / bird guard on the tipping-bucket rain funnel to prevent repeat organic blockages. *(Routine follow-up: confirm `S05` RH probe dry-out stability and verify `S08` cellular SIM modem stability.)*