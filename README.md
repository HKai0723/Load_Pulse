# LoadPulse — Australia AEMO NEM 全歷史電力負載與屋頂太陽能資料工程管線 (v2.2.0)

> 版本演進與最新異動請參閱 **[CHANGELOG.md](CHANGELOG.md)**。

本專案建構 **LoadPulse** 電力負載預測系統的資料工程與標準化管線，整合澳洲能源市場營運商（AEMO）國家電力市場（NEM）五大調度區之長期官方淨調度負載（`1999–2026`，塔州 `2006–2026`）與表後屋頂太陽能實測發電量（`ROOFTOP_PV/ACTUAL`，`2016–2026`），產出具備 **統一 UTC 複合主鍵、三電力指標（`load_mw`, `rooftop_pv_mw`, `gross_load_mw`）、各州真實民用時區與夏令時間（DST）標記、純三分類日型與 SHA-256 溯源機制** 的 5 份標準化 Parquet 資料集與按年分表 SQLite 資料庫。

---

## 1. 專案範圍與核心資料資產

### 主力資料覆蓋範圍
- **調度區**：`NSW1`（新南威爾斯）、`QLD1`（昆士蘭）、`SA1`（南澳）、`TAS1`（塔斯馬尼亞）、`VIC1`（維多利亞）。
- **電網淨負載（File 1 / File 2 / File 5）**：
  - `NSW1`、`QLD1`、`SA1`、`VIC1`：`1999-01-01T00:00:00Z` 至 `2026-11-17T13:00:00Z`（各 `244,382` 小時）。
  - `TAS1`：`2006-01-01T00:00:00Z` 至 `2026-11-17T13:00:00Z`（`183,014` 小時）。
  - 全庫共 `1,160,542` 列；`2021-10-01`（AEST）同步由 30 分鐘結算切換為 5 分鐘結算並精準逐時聚合。
- **屋頂太陽能純電錶實測（File 4 / File 5 有效涵蓋）**：
  - 五大主州同步自 **`earliest_actual_utc = 2016-07-31T14:00:00+00:00`**（`DAILY` 起點，NEM `2016/08/01 00:30:00`）至 **`latest_actual_utc = 2026-11-17T13:00:00+00:00`**（`MEASUREMENT` 對齊終點，NEM `2026/11/18 00:00:00` 結束），每州 `90,264` 小時（合計 `451,320` 小時）。
  - 清洗規則：**`DAILY` 優先、`MEASUREMENT` 次之、徹底排除 `SATELLITE`（嚴禁衛星補值／線性內插／補 0）**，兩者重疊期（`2018-03`–`2019-10`）白天皮爾森相關係數達 `r = 0.999846` 且由 `DAILY` 補齊 `MEASUREMENT` 的 `185` 筆缺漏。

### 處理後主力資料集（`data/processed/`）
| 檔案名稱 | 大小 | 筆數 × 欄數 / 表數 | 用途說明 |
| :--- | :---: | :---: | :--- |
| `AU_AEMO_NEM_raw_1998_2026.parquet` | 28.74 MB | 4,585,729 × 6 | 1,603 份原始電力月 CSV 無損整合底稿（ZSTD） |
| `raw_bundle_manifest.json` | 532.92 KB | 1,605 筆來源 | 電力原始檔與外部靜態檔之頂層 `master_sources_sha256` 與明細 |
| `AU_AEMO_NEM_hourly_1999_2026.parquet` (**File 1**) | 9.37 MB | 1,160,542 × 13 | **純電力主長表**：淨調度負載、民用時區／DST、三分類日型與疫情標記 |
| `AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet` (**File 2**) | 10.49 MB | 1,160,542 × 25 | **純電力完整稽核表**：含樣本數、當地 ISO 時間、假日名稱、SHA-256 溯源 |
| `AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet` (**File 3**) | 10.24 MB | 3,214,350 × 7 | **屋頂太陽能未清洗原始總表**：2,139 份原始 CSV 全量 `D` 列無損合併 |
| `AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet` (**File 4**) | 4.68 MB | 451,320 × 14 | **屋頂太陽能已清洗逐時實測表**：五主州 `DAILY > MEASUREMENT` 實測、來源計數與 5 態旗標 |
| `AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet` (**File 5**) | 12.37 MB | 1,160,542 × 30 | **電力 + 太陽能混合長表**：含三電力指標（`load_mw`, `rooftop_pv_mw`, `gross_load_mw`）與 3 太陽能 QC 欄 |
| `rooftop_pv_raw_manifest.json` | 1.75 MB | 2,139 筆來源 | 太陽能原始檔 `bundle_sha256`、五州真實起訖邊界與輸出指紋清單 |
| `AU_AEMO_NEM_hourly_1999_2026.db` | 393.45 MB | 28 張年表 (`nem_1999`–`nem_2026`) | **按 UTC 年份分表 SQLite 資料庫**（由 File 5 重建，含 30 欄，列於 `.gitignore`） |

### 外部靜態日曆表（`data/external/`）
- `au_public_holidays.csv`（1,519 筆）：由 [fetch_au_holidays.py](src/data_collection/fetch_au_holidays.py) 產出之各州靜態國定假日表（含法定跨週末補假）。

---

## 2. 核心指標規格與 SQLite 年表查詢方式

### 三電力指標與 5 態 `pv_quality_flag`（File 5，30 欄）
- **複合主鍵（PK）**：`(region_id, timestamp_utc)`（嚴格唯一、`1,160,542` 筆、`0` 重複）
- **三電力指標**：
  - `load_mw`：電網逐時平均淨調度負載（MW；真實缺值保留 `NaN`）
  - `rooftop_pv_mw`：屋頂太陽能逐時實測功率（MW；`DAILY > MEASUREMENT > NaN`）
  - `gross_load_mw`：還原終端總消耗量（`= load_mw + rooftop_pv_mw`，任一端為 `NaN` 則為 `NaN`）
- **太陽能 QC 欄位與 5 態旗標**（`pv_quality_flag`, `pv_mean_qi`, `pv_interval_count`）：
  - `NO_RECORD`（`709,222`）：早於 `earliest_actual_hour_utc`（`2016-07-31T14:00:00Z`）
  - `MISSING`（`143`）：位於有效紀錄期內但 `pv_interval_count == 0`（含純衛星時段，保留 `NaN`）
  - `PARTIAL`（`11`）：`pv_interval_count == 1`
  - `DEGRADED_QI`（`7,779`）：`pv_interval_count == 2` 且含 `QI < 1.0`（`0.7`）
  - `OK`（`443,387`）：`pv_interval_count == 2` 且兩筆皆 `QI == 1.0`
- **純三分類日型標籤（`day_type`）**：優先序 `PUBLIC_HOLIDAY`（`36,158`）> `WEEKEND`（`325,301`）> `WEEKDAY`（`799,083`）。

### 按年分表 SQLite 資料庫查詢範例（`AU_AEMO_NEM_hourly_1999_2026.db`）
資料庫內依 UTC 年份拆分為 `nem_1999` 至 `nem_2026` 共 28 張 30 欄資料表，每張表皆具備 `PRIMARY KEY (region_id, timestamp_utc)` 與 `idx_nem_{YYYY}_region_local_date (region_id, local_date)` 索引：

```sql
-- 查詢 2025 年南澳 (SA1) 屋頂光電倒灌淨負載與還原總消耗量
SELECT region_id, timestamp_utc, local_date, local_hour,
       load_mw, rooftop_pv_mw, gross_load_mw, pv_quality_flag
FROM nem_2025
WHERE region_id = 'SA1' AND load_mw < 0
ORDER BY timestamp_utc;

-- 跨年份查詢 2024–2025 昆士蘭 (QLD1) 完整實測時段
SELECT region_id, timestamp_utc, load_mw, rooftop_pv_mw, gross_load_mw
FROM nem_2024 WHERE region_id = 'QLD1' AND pv_quality_flag IN ('OK', 'DEGRADED_QI')
UNION ALL
SELECT region_id, timestamp_utc, load_mw, rooftop_pv_mw, gross_load_mw
FROM nem_2025 WHERE region_id = 'QLD1' AND pv_quality_flag IN ('OK', 'DEGRADED_QI')
ORDER BY timestamp_utc;
```

---

## 3. 目錄結構與技術報告

```text
Load_Pulse/
├── archive/                                        # 封存舊期多國資料、2021-01 試跑產出與拆分原始檔（不上 Git）
├── data/
│   ├── external/                                   # 靜態國定假日表與歷史事件參考檔
│   ├── processed/                                  # 5 份標準化 Parquet、SHA-256 清單與 SQLite 年表庫
│   └── raw/
│       ├── Australia_AEMO/                         # 唯讀官方電力月 CSV 與 raw_manifest.json（不上 Git）
│       └── Australia_AEMO_Rooftop_PV/              # 唯讀官方屋頂光電原始 CSV（2,139 檔，不上 Git）
├── data_pipeline/
│   ├── build_raw_parquet.py                        # 電力原始月 CSV 無損打包與總清單產生器
│   ├── core_pipeline.py                            # 電力核心清洗與 SQLite 分表函式庫 (v2.1.0)
│   ├── run_australia_pipeline.py                   # 電力 1999–2026 長表建置入口
│   ├── fetch_rooftop_pv.py                         # 屋頂光電 MMSDM + ARCHIVE 全歷史擷取器 (v2.2.0)
│   ├── build_rooftop_pv.py                         # 屋頂光電 DAILY>MEASUREMENT 清洗、混合版與 SQLite 重建管線
│   └── verify_rooftop_pv.py                        # File 1–5、SQLite 與重疊期一致性自動化對帳腳本
├── outputs/figures/                                # 早期純電力品質、熱圖與地理分佈圖
├── reports/
│   ├── data_dictionary.md                          # v2.2.0 完整資料字典（5 份 Parquet + 30 欄 SQLite 規格）
│   ├── rooftop_pv_and_gross_load_report.md         # v2.2.0 屋頂太陽能實測、重疊期對帳與總消耗量分析報告
│   ├── figures/                                    # v2.2.0 4 張屋頂太陽能與淨／總負載診斷圖表
│   └── archive/                                    # 歸檔舊版 (v1.0.0–v2.0.0) 報告與索引 (reports/archive/README.md)
├── src/
│   ├── data_collection/                            # 原始檔下載、國定假日產生與檢核腳本
│   └── visualization/                              # 資料品質、地理圖與 plot_rooftop_pv_v220.py 視覺化腳本
├── .gitignore
├── CHANGELOG.md                                    # 中文版本變更紀錄
└── README.md
```

### 現行正式文件導覽（`v2.2.0`）
- [reports/data_dictionary.md](reports/data_dictionary.md)：5 份 Parquet、30 欄欄位定義、`DAILY > MEASUREMENT` 合併規則、5 態 `pv_quality_flag` 與 `earliest_actual_utc` 邊界契約。
- [reports/rooftop_pv_and_gross_load_report.md](reports/rooftop_pv_and_gross_load_report.md)：資料源探勘、`DAILY` vs `MEASUREMENT` 重疊期量化對帳與十年成長／日內重塑圖解。
- [reports/archive/README.md](reports/archive/README.md)：`v1.0.0`～`v2.0.0` 舊版報告歸檔索引（共 8 份）。
