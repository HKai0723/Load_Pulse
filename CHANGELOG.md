# 版本變更紀錄（Changelog）

本文件記錄 **LoadPulse** 澳洲 AEMO NEM 電力負載與屋頂太陽能資料工程管線之各版本結構、口徑與輸出變更。

---

## 2026-12-07 (v2.2.0)

### 新增
- **正式屋頂太陽能（`ROOFTOP_PV/ACTUAL`）全歷史管線與對帳系統**：
  - [data_pipeline/fetch_rooftop_pv.py](data_pipeline/fetch_rooftop_pv.py)：動態掃描 AEMO MMSDM 歷史月檔庫（實測最早有資料月為 `2016-08`，共 `123` 份月檔至 `2026-10`，自動相容 `PUBLIC_DVD` 與 `PUBLIC_ARCHIVE#` 並排除 `FORECAST`），搭配 `Reports/ARCHIVE/ROOFTOP_PV/ACTUAL/` 滾動週檔（`2,016` 份內層 CSV）無損對齊至 `2026-11-17T13:00:00Z`，合計 `2,139` 檔、`3,214,350` 筆 `D` 列。
  - [data_pipeline/build_rooftop_pv.py](data_pipeline/build_rooftop_pv.py)：納入 **`DAILY` 優先、`MEASUREMENT` 次之、徹底排除 `SATELLITE`（嚴禁衛星補值／線性內插／補 0）** 規則建置新版太陽能與混合表，並重建 SQLite 28 張年表。
  - [data_pipeline/verify_rooftop_pv.py](data_pipeline/verify_rooftop_pv.py)：自動化核對 File 1–5、受保護檔案 SHA-256、零衛星值、5 態 `pv_quality_flag`、SQLite 28 張年表 100% 一致性及 `DAILY` vs `MEASUREMENT` 重疊期量化對帳。
  - [data/processed/rooftop_pv_raw_manifest.json](data/processed/rooftop_pv_raw_manifest.json)：記錄 `2,139` 份原始檔 SHA-256、整體 `bundle_sha256`（`3549fb81cb5e...`）與五州真實起訖邊界（`earliest_daily_utc`、`earliest_measurement_utc`、`earliest_actual_utc = 2016-07-31T14:00:00+00:00`、`latest_actual_utc = 2026-11-17T13:00:00+00:00`）。
- **3 份新版標準化 Parquet（與既有 File 1／File 2 合計 5 份，皆採 ZSTD 高壓縮）**：
  - `AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet`（**File 3**，`3,214,350` 列 × `7` 欄，`10.24 MB`）：未清洗原始總表。
  - `AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet`（**File 4**，`451,320` 列 × `14` 欄，`4.68 MB`）：五大主州純電錶實測逐時表，含 `daily_count`、`measurement_count` 與 5 態 `pv_quality_flag`（`OK=443,387`、`DEGRADED_QI=7,779`、`MISSING=143`、`PARTIAL=11`）。
  - `AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet`（**File 5**，`1,160,542` 列 × `30` 欄，`12.37 MB`）：電力 + 太陽能混合版，維持與 File 2 `load_mw` 誤差 `0.0`，新增三電力指標（`load_mw`, `rooftop_pv_mw`, `gross_load_mw = load_mw + rooftop_pv_mw`）與 3 個太陽能 QC 欄（`pv_quality_flag`, `pv_mean_qi`, `pv_interval_count`；`NO_RECORD=709,222`）。
- **SQLite 28 張年表重灌**：由 File 5 重建 `AU_AEMO_NEM_hourly_1999_2026.db` 內 `nem_1999`～`nem_2026`（`30` 欄、`393.45 MB`），維持 `(region_id, timestamp_utc)` 主鍵與 `(region_id, local_date)` 索引。
- **視覺化診斷圖與正式分析報告**：
  - 新增 [src/visualization/plot_rooftop_pv_v220.py](src/visualization/plot_rooftop_pv_v220.py) 並產出 4 張診斷圖於 `reports/figures/`（`rooftop_pv_annual_growth_2016_2026.png`、`rooftop_pv_daily_vs_measurement_overlap.png`、`net_vs_gross_load_diurnal_2017_2021_2025.png`、`rooftop_pv_quality_flag_coverage_2016_2026.png`）。
  - 新增 [reports/rooftop_pv_and_gross_load_report.md](reports/rooftop_pv_and_gross_load_report.md)，完整呈現資料源探勘、`DAILY` vs `MEASUREMENT` 重疊期對帳（`r = 0.999846`、白天 Bias `+0.6055 MW`、MAE `3.6469 MW`，並由 `DAILY` 修補 `MEASUREMENT` 的 `185` 個缺口）、5 態品質統計與物理特性解讀。

### 變更與整理
- 更新 [reports/data_dictionary.md](reports/data_dictionary.md) 與 [README.md](README.md) 至 `v2.2.0`，補齊 5 份 Parquet、30 欄混合表／SQLite 規格、三電力指標與 `earliest_actual_utc` 邊界契約。
- 整理 `reports/` 目錄：根目錄僅保留最新版 [reports/data_dictionary.md](reports/data_dictionary.md) 與 [reports/rooftop_pv_and_gross_load_report.md](reports/rooftop_pv_and_gross_load_report.md)；將 8 份舊版（`v1.0.0`–`v2.0.0`）報告統一移入 `reports/archive/` 並新建 [reports/archive/README.md](reports/archive/README.md) 索引表：
  - [reports/archive/au_data_quality_report.md](reports/archive/au_data_quality_report.md)
  - [reports/archive/au_emergency_closures_report.md](reports/archive/au_emergency_closures_report.md)
  - [reports/archive/coverage_report.md](reports/archive/coverage_report.md)
  - [reports/archive/data_quality_spec.md](reports/archive/data_quality_spec.md)
  - [reports/archive/data_source_review.md](reports/archive/data_source_review.md)
  - [reports/archive/pipeline_v2_release_notes.md](reports/archive/pipeline_v2_release_notes.md)
  - [reports/archive/statistical_potential_and_anomalies_report.md](reports/archive/statistical_potential_and_anomalies_report.md)
  - [reports/archive/timestamp_availability.md](reports/archive/timestamp_availability.md)

### 移除
- **移除曾入庫之西澳電力市場探索性試跑目錄 `wa_wem_pilot/`**（含該目錄下之 `report.md`、`fetch.py`、`run.py` 與試跑圖表），專案專注於東澳 AEMO NEM 電網與表後屋頂太陽能整合管線。

---

## 2026-11-24 (v2.1.0)

### 新增
- **按 UTC 年份分表之 SQLite 資料庫輸出**：於 `data_pipeline/core_pipeline.py` 與 `data_pipeline/run_australia_pipeline.py` 新增 `AU_AEMO_NEM_hourly_1999_2026.db` 自動建庫流程，依 `timestamp_utc` 年份建立 `nem_1999`、`nem_2000`、…、`nem_2026` 共 **28 張獨立年表**（`nem_1999`–`nem_2005` 含 4 州、`nem_2006`–`nem_2026` 含 5 州），每張年表均設定 `PRIMARY KEY (region_id, timestamp_utc)` 並建立 `(region_id, local_date)` 查詢索引。

### 修正
- **對齊完整 UTC 起始年份邊界**：
  - `NSW1`、`QLD1`、`SA1`、`VIC1` 裁切自完整年份起點 `1999-01-01 00:00:00+00:00` 起算（移除 1998 年 12 月非完整開市週次）。
  - `TAS1` 裁切自完整年份起點 `2006-01-01 00:00:00+00:00` 起算（移除 2005 年 5–12 月非完整併網年份）。
  - `2026` 年維持現有最新時段（至 `2026-11-17 13:00:00+00:00`）不裁切；`1999–2025` 各完整 UTC 年每州均無時間軸缺口（平年 `8,760` 筆、閏年 `8,784` 筆），全庫總列數更新為 **`1,160,542`** 筆。
- **產物命名同步更新**：清洗後雙 Parquet 更名為 `AU_AEMO_NEM_hourly_1999_2026.parquet`（13 欄主訓練長表）與 `AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet`（25 欄完整稽核長表），並清理舊版 `1998_2026` 逐時 Parquet 產物避免混淆。

### 移除
- **移除緊急停班覆寫與 `BOTH` 類別，精簡 `day_type` 為純三分類**：
  - 停用 `au_emergency_closures.csv` 覆寫邏輯，自輸出資料集移除 `is_emergency_closure`、`emergency_event_category` 與 `emergency_scope` 欄位，不再產出 `EMERGENCY_CLOSURE` 與 `BOTH` 日型。
  - `day_type` 嚴格收斂為 **`PUBLIC_HOLIDAY` > `WEEKEND` > `WEEKDAY`** 純三分類：凡 `is_public_holiday == 1`（含法定跨週末補假），無論是否落在週六日一律標記為 `PUBLIC_HOLIDAY`（`36,158` 筆）；非國定假日之週六日標記為 `WEEKEND`（`325,301` 筆）；其餘一律標記為 `WEEKDAY`（`799,083` 筆）。

---

## 2026-11-23 (v2.0.0)

### 新增
- 建立 `data_pipeline/build_raw_parquet.py`，將 1,603 份官方月 CSV 無損打包為 `AU_AEMO_NEM_raw_1998_2026.parquet` 並產出 `raw_bundle_manifest.json` 三層 SHA-256 指紋清單。
- 導入五州真實民用 IANA 時區、夏令時間（`is_dst` / `is_dst_transition`）、靜態國定假日（`au_public_holidays.csv`）與 WHO 疫情期間旗標（`is_covid_period`）。

### 修正
- 由單月寬表重構為複合主鍵 `(region_id, timestamp_utc)` 之全歷史向量化長表，分段處理 `2021-10-01` 30min→5min 結算切換，並停用硬性 MW 上下限與 `1.5×IQR` 過濾以保留 `SA1` 屋頂光電倒灌負淨負載。

---

## 2026-11-17 (v1.0.0)

### 新增
- 完成初始跨國資料源評估與 `2021-01` 單月寬表清洗 Pilot 管線基準。
