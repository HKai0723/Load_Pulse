# LoadPulse 澳洲 NEM 逐小時資料集獨立資料字典（Data Dictionary, v2.2.0）

本文件定義 LoadPulse `v2.2.0` 資料工程管線產出之 **5 份標準化 Parquet 長表** 與 **按 UTC 年份分表 SQLite 資料庫** 欄位規格及下游特徵工程使用契約：

| 序號 | 檔案路徑 | 規格（列數 × 欄數） | 大小 | 用途與定位 |
| :-: | :--- | :---: | :---: | :--- |
| **File 1** | `data/processed/AU_AEMO_NEM_hourly_1999_2026.parquet` | `1,160,542` × `13` 欄 | `9.37 MB` | **純電力主訓練表**（`v2.1.0` 基準，逐時淨調度負載、時區、三分類日型） |
| **File 2** | `data/processed/AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet` | `1,160,542` × `25` 欄 | `10.49 MB` | **純電力完整稽核表**（`v2.1.0` 基準，含樣本數、假日名稱、SHA-256 溯源） |
| **File 3** | `data/processed/AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet` | `3,214,350` × `7` 欄 | `10.24 MB` | **屋頂太陽能未清洗原始總表**（`2,139` 原始 CSV 所有 `D` 列無損合併） |
| **File 4** | `data/processed/AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet` | `451,320` × `14` 欄 | `4.68 MB` | **屋頂太陽能已清洗逐時實測表**（五主州、`DAILY > MEASUREMENT`、零衛星補值） |
| **File 5** | `data/processed/AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet` | `1,160,542` × `30` 欄 | `12.37 MB` | **電力 + 太陽能混合版**（含三電力指標與太陽能 5 態 QC，與 File 2 精確對齊） |
| **SQLite** | `data/processed/AU_AEMO_NEM_hourly_1999_2026.db` | `1,160,542`（28 張年表 × 30 欄） | `393.45 MB` | **按 UTC 年份分表 SQLite**（由 File 5 重建 `nem_1999`～`nem_2026`） |

- **複合主鍵（Primary Key）**：`(region_id, timestamp_utc)`（嚴格唯一、`0` 重複、升冪排序）
- **各州時間覆蓋範圍**：
  - 電力資料（File 1 / File 2 / File 5）：`NSW1`、`QLD1`、`SA1`、`VIC1` 自 `1999-01-01T00:00:00Z`；`TAS1` 自 `2006-01-01T00:00:00Z`，五州均截至 `2026-11-17T13:00:00Z`。
  - 屋頂太陽能實測（File 4 / File 5 有效覆蓋）：五大主州一致自 **`earliest_actual_utc = 2016-07-31T14:00:00+00:00`**（`DAILY` 起點，NEM `2016/08/01 00:30:00`）至 **`latest_actual_utc = 2026-11-17T13:00:00+00:00`**（`MEASUREMENT` 對齊終點，NEM `2026/11/18 00:00:00` 結束）；`earliest_measurement_utc` 為 `2018-03-05T23:00:00+00:00`。

---

## 1. File 1 / File 2 / File 5 與 SQLite 電力＋混合主表欄位定義（共 30 欄）

> **對應關係**：File 1 包含序號 `1–13`（排除太陽能欄位）；File 2 包含序號 `1–25`（排除太陽能欄位）；**File 5 與 SQLite 28 張年表完整包含下表全數 30 欄**。

| # | 欄位名稱 | Parquet 型別 (Arrow) | SQLite 型別 | 物理單位 | 實測值域 / 缺值數 | 業務定義與說明 |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- |
| 1 | `region_id` | `dictionary<int16, string>` | `TEXT NOT NULL` | — | `{NSW1, QLD1, SA1, TAS1, VIC1}`（null: 0） | AEMO NEM 東澳五大調度區代碼（複合主鍵第 1 欄）。 |
| 2 | `timestamp_utc` | `timestamp[ms, tz=UTC]` | `TEXT NOT NULL` | UTC 時間 | `1999-01-01 00:00Z` ~ `2026-11-17 13:00Z`（null: 0） | 逐小時區間起點（Interval-Beginning）UTC 時間戳（SQLite 儲存格式為 `YYYY-MM-DDTHH:MM:SSZ`）。 |
| 3 | `local_date` | `string` | `TEXT NOT NULL` | 日期 | `1999-01-01` ~ `2026-11-18`（`YYYY-MM-DD`，null: 0） | 依各州真實民用 IANA 時區換算之當地日曆日期，用於對齊國定假日表。 |
| 4 | `local_hour` | `int8` | `INTEGER NOT NULL` | 小時 | `0` ~ `23`（null: 0） | 當地民用時間之小時整數（註：`SA1` 為半小時時區，UTC 整點對應當地 `HH:30`）。 |
| 5 | `day_of_week` | `int8` | `INTEGER NOT NULL` | 星期 | `1` ~ `7`（ISO-8601：`1`=週一、`7`=週日，null: 0） | 依當地民用時間計算之星期幾。 |
| 6 | `is_weekend` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（null: 0） | `day_of_week` 為 `6` 或 `7` 時標記 `1`，否則 `0`。 |
| 7 | `is_dst` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `437,696`，`QLD1` 恆 `0`，null: 0） | 該州於該時刻是否處於當地夏令時間（Daylight Saving Time）。 |
| 8 | `load_mw` | `double` (`float64`) | `REAL` | MW | `-280.12` ~ `14,509.95`（null: `16`） | **指標 1 — 電網淨調度負載**：`TOTALDEMAND` 算術平均（不含表後屋頂光電；真實缺值保留 `NaN`/`NULL`，負值代表光電倒灌）。 |
| 9 | `rooftop_pv_mw` | `double` (`float64`) | `REAL` | MW | `0.00` ~ `6,502.78`（null: `709,365`） | **指標 2 — 屋頂太陽能實測發電功率**（File 5 新增）：依 `DAILY > MEASUREMENT` 逐時均值；`NO_RECORD`/`MISSING` 為 `NaN`/`NULL`。 |
| 10 | `gross_load_mw` | `double` (`float64`) | `REAL` | MW | `616.72` ~ `14,894.15`（null: `709,365`） | **指標 3 — 還原終端總消耗量**（File 5 新增）：`load_mw + rooftop_pv_mw`；任一端為 `NaN` 則傳遞為 `NaN`/`NULL`。 |
| 11 | `day_type` | `dictionary<int16, string>` | `TEXT NOT NULL` | 類別 | `{PUBLIC_HOLIDAY, WEEKEND, WEEKDAY}`（null: 0） | **純三分類日型標籤**（優先序 `PUBLIC_HOLIDAY` > `WEEKEND` > `WEEKDAY`）。 |
| 12 | `is_public_holiday` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `36,158`，null: 0） | 該州當地日期是否為靜態法定國定假日（含法定跨週末補假；來源：`au_public_holidays.csv`）。 |
| 13 | `is_covid_period` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `143,044`，null: 0） | `local_date` 落於 WHO 疫情緊急事件期間 `2020-01-30` ~ `2023-05-05`（含端點）標為 `1`。 |
| 14 | `is_missing` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `16`，null: 0） | 電網負載 `load_mw` 無官方原始結算紀錄時標為 `1`。 |
| 15 | `quality_flag` | `dictionary<int16, string>` | `TEXT NOT NULL` | 類別 | `{OK, PARTIAL_HOUR, MISSING}`（null: 0） | 電網負載結構性品質旗標（`OK`: `1,160,502`、`PARTIAL_HOUR`: `24`、`MISSING`: `16`）。 |
| 16 | `iana_tz` | `dictionary<int16, string>` | `TEXT NOT NULL` | 時區名稱 | 5 個 IANA 民用時區（null: 0） | `NSW1`: `Australia/Sydney`、`QLD1`: `Australia/Brisbane`、`SA1`: `Australia/Adelaide`、`TAS1`: `Australia/Hobart`、`VIC1`: `Australia/Melbourne`。 |
| 17 | `timestamp_local` | `string` | `TEXT NOT NULL` | ISO-8601 | 含冒號偏移字串（如 `1999-01-01T11:00:00+11:00`，null: 0） | 該州當地民用時間完整 ISO-8601 字串。 |
| 18 | `raw_interval_min` | `int8` | `INTEGER NOT NULL` | 分鐘 | `{30, 5}`（null: 0） | 電網負載原始結算週期：`2021-09-30 14:00Z` 前為 `30`，之後為 `5`。 |
| 19 | `sample_count` | `int8` | `INTEGER NOT NULL` | 筆數 | `0`、`1`、`2`、`12`（null: 0） | 電網負載實際彙整之有效原始結算區間筆數（缺值小時為 `0`）。 |
| 20 | `expected_samples` | `int8` | `INTEGER NOT NULL` | 筆數 | `{2, 12}`（null: 0） | 電網負載理論應有之原始區間筆數（30 分鐘時期為 `2`，5 分鐘時期為 `12`）。 |
| 21 | `is_partial_hour` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `24`，null: 0） | 電網負載非缺值但實收樣本數不足時標為 `1`。 |
| 22 | `is_duplicate` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0}`（null: 0） | 複合主鍵重複檢核旗標（全庫已驗證為 `0`）。 |
| 23 | `is_dst_transition` | `int8` | `INTEGER NOT NULL` | 布林 (0/1) | `{0, 1}`（`1`: `210`，null: 0） | 當地 UTC 偏移量較前一小時發生變動（夏令切換時刻）標為 `1`。 |
| 24 | `holiday_name` | `dictionary<int16, string>` | `TEXT` | 名稱 | 法定假日名稱（非假日為 `null`） | 對應 `au_public_holidays.csv` 之法定假日名稱；非假日為 `null`。 |
| 25 | `source_file` | `dictionary<int16, string>` | `TEXT` | 檔名 | 官方月 CSV 檔名（null: `16`） | 電網負載所屬之原始月檔名；缺失小時為 `null`。 |
| 26 | `source_file_sha256` | `dictionary<int16, string>` | `TEXT` | Hex 字串 | 64 碼小寫 SHA-256（null: `16`） | 對應電力 `source_file` 之原始檔指紋。 |
| 27 | `version` | `dictionary<int16, string>` | `TEXT NOT NULL` | 版本標籤 | `v2.1.0+src.<12>+raw.<12>`（null: 0） | 電力底稿版本標籤（`v2.2.0` 完整太陽能指紋同步寫入 File 5 Schema Metadata）。 |
| 28 | `pv_quality_flag` | `dictionary<int16, string>` | `TEXT NOT NULL` | 類別 | 5 態旗標（null: 0） | **太陽能 QC 旗標**（File 5 新增）：`NO_RECORD` (`709,222`)、`OK` (`443,387`)、`DEGRADED_QI` (`7,779`)、`MISSING` (`143`)、`PARTIAL` (`11`)。 |
| 29 | `pv_mean_qi` | `double` (`float64`) | `REAL` | 品質指標 | `{0.7, 0.85, 1.0}`（null: `709,365`） | **太陽能平均品質指標**（File 5 新增）：`NO_RECORD`/`MISSING` 為 `NaN`/`NULL`；嚴格排除 `0.6` 衛星值。 |
| 30 | `pv_interval_count` | `int8` | `INTEGER NOT NULL` | 筆數 | `{0, 1, 2}`（null: 0） | **太陽能實測區間筆數**（File 5 新增）：該小時彙整之有效 30 分鐘實測筆數（`0`/`1`/`2`）。 |

---

## 2. File 3 與 File 4 屋頂太陽能專用資料表規格

### 2.1 File 3：屋頂太陽能未清洗原始總表 (`AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet`，7 欄)

直接無損合併 `data/raw/Australia_AEMO_Rooftop_PV/` 內 `2,139` 份原始 CSV 之全部 `3,214,350` 筆 `D` 列，不做區域過濾、類型過濾或數值改動：

| # | 欄位名稱 | Parquet 型別 (Arrow) | 說明 |
| :-: | :--- | :--- | :--- |
| 1 | `INTERVAL_DATETIME` | `string` | 原始 NEM 市場時間（`UTC+10` 區間結束時間，格式 `YYYY/MM/DD HH:MM:SS`）。 |
| 2 | `REGIONID` | `string` | 原始區域代碼（含 5 主州與 `QLDC/QLDN/QLDS/TASN/TASS` 共 10 區）。 |
| 3 | `POWER` | `double` (`float64`) | 原始 30 分鐘發電功率（MW；空白列為 `NaN`）。 |
| 4 | `QI` | `double` (`float64`) | 品質指標（`DAILY`/`MEASUREMENT` 有效值為 `1.0`/`0.7`，空白列為 `0.0`；`SATELLITE` 主為 `0.6`）。 |
| 5 | `TYPE` | `string` | 資料類型（`DAILY`、`MEASUREMENT`、`SATELLITE`）。 |
| 6 | `LASTCHANGED` | `string` | AEMO 發布或最後修訂時間戳。 |
| 7 | `source_file` | `dictionary<int16, string>` | 來源原始 CSV 檔名。 |

### 2.2 File 4：屋頂太陽能已清洗純實測逐時總表 (`AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet`，14 欄)

覆蓋五大主州自 `2016-07-31T14:00:00Z` 至 `2026-11-17T13:00:00Z` 共 `451,320` 列（每州 `90,264` 小時）：

| # | 欄位名稱 | Parquet 型別 (Arrow) | 說明 |
| :-: | :--- | :--- | :--- |
| 1 | `region_id` | `dictionary<int16, string>` | 五大主州代碼（`NSW1`, `QLD1`, `SA1`, `TAS1`, `VIC1`）。 |
| 2 | `timestamp_utc` | `timestamp[s, tz=UTC]` | 逐小時區間起點 UTC 時間戳（`floor(INTERVAL_DATETIME - 10h30m, '1h')`）。 |
| 3 | `local_time` | `string` | 各州當地 IANA 民用時間 ISO-8601 字串（含 DST 與半小時時差）。 |
| 4 | `rooftop_pv_mw` | `double` (`float64`) | 逐時平均屋頂太陽能功率（MW）；`MISSING` 時為 `NaN`。 |
| 5 | `rooftop_pv_mw_min` | `double` (`float64`) | 該小時內有效 30 分鐘樣本之最小功率（MW）。 |
| 6 | `rooftop_pv_mw_max` | `double` (`float64`) | 該小時內有效 30 分鐘樣本之最大功率（MW）。 |
| 7 | `pv_interval_count` | `int8` | 有效 30 分鐘實測樣本數（`0`, `1`, `2`，恆等於 `daily_count + measurement_count`）。 |
| 8 | `daily_count` | `int8` | 該小時採自 `TYPE == 'DAILY'` 之區間數（`0`, `1`, `2`；合計 `140,999` 小時含 `DAILY`）。 |
| 9 | `measurement_count` | `int8` | 該小時採自 `TYPE == 'MEASUREMENT'` 之區間數（`0`, `1`, `2`；合計 `310,178` 小時含 `MEASUREMENT`）。 |
| 10 | `pv_mean_qi` | `double` (`float64`) | 該小時有效區間之平均 `QI`（`{0.7, 0.85, 1.0}`）。 |
| 11 | `is_night` | `int8` | NEM 固定夜間窗口標記（`nem_hour ∈ {21, 22, 23, 0, 1, 2, 3}` 時為 `1`）。 |
| 12 | `qc_negative` | `int8` | 該小時是否出現負功率（`rooftop_pv_mw_min < 0`；全庫實測為 `0`）。 |
| 13 | `qc_night_nonzero` | `int8` | 夜間窗口內是否出現 `rooftop_pv_mw_max > 0`（全庫實測為 `0`）。 |
| 14 | `pv_quality_flag` | `dictionary<int16, string>` | 5 態太陽能品質旗標（見第 3.2 節定義）。 |

---

## 3. 合併規則、品質判定與下游查詢防呆規範

### 3.1 `DAILY` 優先合併與絕對排除衛星規則

1. 僅保留五大主州（`NSW1`, `QLD1`, `SA1`, `TAS1`, `VIC1`），排除子分區（`QLDC/N/S`, `TASN/S`）。
2. 跨檔重疊列先依 `(INTERVAL_DATETIME, REGIONID, TYPE)` 保留最新 `LASTCHANGED` 去重。
3. 僅保留 `TYPE IN ('DAILY', 'MEASUREMENT')` 且 `POWER` 非空（實測確認 raw `QI == 0.0` 與 `POWER` 空白 1:1 對應，故有效實測 `QI ∈ {1.0, 0.7}`）；對每個 30 分鐘區間套用 **`DAILY` > `MEASUREMENT` > `NaN`**。
4. 嚴格排除 `TYPE == 'SATELLITE'`（`QI=0.6`），嚴禁線性內插或補 0；純衛星時段誠實留為 `NaN` 並標記 `MISSING`。

### 3.2 5 態 `pv_quality_flag` 互斥判定優先序

| 優先序 | 旗標值 | 判定條件 | `rooftop_pv_mw` / `gross_load_mw` | File 4 筆數 | File 5 筆數 |
| :-: | :--- | :--- | :---: | ---: | ---: |
| 1 | **`NO_RECORD`** | `timestamp_utc < earliest_actual_hour_utc`（早於 `2016-07-31T14:00:00Z`） | `NaN` | `0` | `709,222` |
| 2 | **`MISSING`** | 落在有效紀錄期內但 `pv_interval_count == 0` | `NaN` | `143` | `143` |
| 3 | **`PARTIAL`** | `pv_interval_count == 1` | 單筆實測值 | `11` | `11` |
| 4 | **`DEGRADED_QI`** | `pv_interval_count == 2` 且該小時含 `QI < 1.0`（如 `0.7`） | 實測均值 | `7,779` | `7,779` |
| 5 | **`OK`** | `pv_interval_count == 2` 且兩筆皆 `QI == 1.0` | 實測均值 | `443,387` | `443,387` |

### 3.3 下游查詢防呆與 SQLite 分表規範

- **屋頂太陽能與總消耗量有效起始邊界**：下游程式讀取 `rooftop_pv_mw` 或 `gross_load_mw` 前，應依 `data/processed/rooftop_pv_raw_manifest.json` 內之 **`earliest_actual_utc = 2016-07-31T14:00:00+00:00`** 與 **`latest_actual_utc = 2026-11-17T13:00:00+00:00`** 檢核查詢窗口，或過濾 `pv_quality_flag != 'NO_RECORD'`。
- **純三分類 `day_type`**：優先序維持 `PUBLIC_HOLIDAY`（`36,158`）> `WEEKEND`（`325,301`）> `WEEKDAY`（`799,083`）。
- **防跨越缺口滑動視窗**：計算 Lag 或滾動特徵時應維持連續 UTC 網格執行 `.shift()`，再於樣本建構階段排除含 `NaN` 之視窗。
- **SQLite 28 張年表（`nem_1999`～`nem_2026`）**：結構擴充為與 File 5 一致之 30 欄，維持 `PRIMARY KEY (region_id, timestamp_utc)` 與 `idx_nem_{YYYY}_region_local_date (region_id, local_date)` 索引。
