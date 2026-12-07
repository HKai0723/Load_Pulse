"""澳洲 AEMO NEM 屋頂太陽能 (ROOFTOP_PV/ACTUAL) 清洗建置與混合版 SQLite 重建管線。

清洗原則（v2.2.0）：
- 合法實測類型為 TYPE IN ('DAILY', 'MEASUREMENT')，並嚴格套用 30 分鐘區間優先序：
  DAILY > MEASUREMENT > 缺漏 (NaN)。
- 徹底排除 SATELLITE，嚴禁衛星補值、線性內插或補 0。
- 若 File 3 (AU_AEMO_NEM_rooftop_pv_raw_{START_YEAR}_{END_YEAR}.parquet) 已存在於本機，
  則直接唯讀載入以確保 File 3 SHA-256 零變動。

輸出成品（皆置於 data/processed/）：
1. AU_AEMO_NEM_rooftop_pv_hourly_{START_YEAR}_{END_YEAR}.parquet (File 4：14 欄逐時實測總表)
2. AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet (File 5：電力 + 太陽能混合版，維持 1,160,542 列 × 30 欄)
3. rooftop_pv_raw_manifest.json (含各州 earliest_daily_utc / earliest_measurement_utc / earliest_actual_utc / latest_actual_utc)
4. AU_AEMO_NEM_hourly_1999_2026.db (由 File 5 按 UTC 年份重建 28 張年表 nem_1999..nem_2026)
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

PIPELINE_VERSION = "2.2.0"
CLEANING_POLICY = "DAILY > MEASUREMENT > NaN (SATELLITE strictly excluded)"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = PROJECT_ROOT / "data" / "raw" / "Australia_AEMO_Rooftop_PV"
RAW_MANIFEST_PATH = RAW_DIR / "raw_manifest.json"

PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
FULL_QC_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet"
SQLITE_OUTPUT_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026.db"
OUTPUT_MANIFEST_PATH = PROCESSED_DIR / "rooftop_pv_raw_manifest.json"

MAIN_REGIONS = ["NSW1", "QLD1", "SA1", "TAS1", "VIC1"]
LOCAL_TZ_MAP = {
    "NSW1": "Australia/Sydney",
    "QLD1": "Australia/Brisbane",
    "SA1": "Australia/Adelaide",
    "TAS1": "Australia/Hobart",
    "VIC1": "Australia/Melbourne",
}

EXPECTED_I_COLUMNS = {
    "INTERVAL_DATETIME",
    "REGIONID",
    "POWER",
    "QI",
    "TYPE",
    "LASTCHANGED",
}

PARQUET_COMPRESSION = "zstd"
PARQUET_COMPRESSION_LEVEL = 19

HASH_SPEC = (
    "SHA-256 of UTF-8 encoded lines formatted as '{relative_path}:{sha256}\\n', "
    "with all source files normalized to POSIX relative paths from project root "
    "and sorted in ascending lexicographical order by relative_path."
)


def compute_sha256(file_path: Path) -> str:
    """以串流方式計算本地檔案之 SHA-256 十六進位雜湊值。"""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def to_posix_relpath(file_path: Path) -> str:
    """將專案內檔案路徑轉為相對於專案根目錄的 POSIX 路徑。"""
    return file_path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()


def write_parquet_zstd(
    table: pa.Table,
    out_path: Path,
    custom_meta: dict[bytes, bytes],
) -> None:
    """以 ZSTD 高壓縮等級 19 原子寫入 Parquet 檔案並附加自訂 Metadata。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    merged_meta = {**(table.schema.metadata or {}), **custom_meta}
    table = table.replace_schema_metadata(merged_meta)
    tmp_path = out_path.with_suffix(".parquet.tmp")
    if tmp_path.exists():
        tmp_path.unlink()
    pq.write_table(
        table,
        tmp_path,
        compression=PARQUET_COMPRESSION,
        compression_level=PARQUET_COMPRESSION_LEVEL,
    )
    tmp_path.replace(out_path)


def verify_raw_manifest() -> tuple[dict, str, list[dict], str]:
    """[1/7] 驗證原始太陽能 CSV 存在性與 SHA-256，並計算整體 bundle_sha256。"""
    if not RAW_MANIFEST_PATH.exists():
        raise FileNotFoundError(f"找不到原始清單檔：{RAW_MANIFEST_PATH}")

    raw_manifest_sha256 = compute_sha256(RAW_MANIFEST_PATH).lower()
    raw_manifest = json.loads(RAW_MANIFEST_PATH.read_text(encoding="utf-8"))
    files_map: dict[str, dict] = raw_manifest.get("files", {})
    if not files_map:
        raise ValueError("raw_manifest.json 中沒有任何檔案紀錄")

    entries: list[dict] = []
    mismatches: list[str] = []

    for rel_key, meta in files_map.items():
        file_path = RAW_DIR / rel_key
        if not file_path.exists():
            mismatches.append(f"MISSING: {rel_key}")
            continue
        actual_sha = compute_sha256(file_path).lower()
        expected_sha = str(meta["sha256"]).lower()
        if actual_sha != expected_sha:
            mismatches.append(
                f"SHA256_MISMATCH: {rel_key} (expected={expected_sha}, actual={actual_sha})"
            )
            continue

        entries.append(
            {
                "rel_key": rel_key,
                "project_rel_path": to_posix_relpath(file_path),
                "file_name": file_path.name,
                "path": file_path,
                "kind": str(meta["kind"]),
                "expected_d_rows": int(meta["d_rows"]),
                "bytes": int(file_path.stat().st_size),
                "sha256": actual_sha,
                "meta": meta,
            }
        )

    if mismatches:
        raise RuntimeError(
            f"原始太陽能 CSV SHA-256 檢核失敗（共 {len(mismatches)} 檔）：\n"
            + "\n".join(mismatches[:20])
        )

    sorted_for_hash = sorted(entries, key=lambda x: x["project_rel_path"])
    h = hashlib.sha256()
    for item in sorted_for_hash:
        h.update(f"{item['project_rel_path']}:{item['sha256']}\n".encode("utf-8"))
    bundle_sha256 = h.hexdigest()

    entries.sort(key=lambda x: (0 if x["kind"] == "MMSDM" else 1, x["rel_key"]))

    print(
        f"[1/7] 原始太陽能 CSV 驗真完成：共 {len(entries):,} 檔，0 檔不符 | "
        f"bundle_sha256={bundle_sha256[:12]}..."
    )
    return raw_manifest, raw_manifest_sha256, entries, bundle_sha256


def parse_all_raw_csvs(entries: list[dict]) -> pd.DataFrame:
    """從原始 CSV 解析全部 D 列（僅於 File 3 尚未存在時使用）。"""
    interval_dt_list: list[str] = []
    region_list: list[str] = []
    power_list: list[float] = []
    qi_list: list[float] = []
    type_list: list[str] = []
    lastchanged_list: list[str] = []
    source_file_list: list[str] = []
    orig_order_list: list[int] = []

    running_idx = 0
    for item in entries:
        raw_text = item["path"].read_text(encoding="utf-8-sig", errors="strict")
        lines = [ln for ln in raw_text.splitlines() if ln.strip()]
        reader = csv.reader(lines)

        col_idx: dict[str, int] = {}
        file_d_count = 0
        fname = item["file_name"]

        for row in reader:
            if not row:
                continue
            rec_type = row[0].strip()
            if rec_type == "I":
                header = [c.strip() for c in row[4:]]
                if set(header) != EXPECTED_I_COLUMNS:
                    raise ValueError(f"{fname} I 列欄位不符規範：{header}")
                col_idx = {name: idx + 4 for idx, name in enumerate(header)}
            elif rec_type == "D":
                if not col_idx:
                    raise ValueError(f"{fname} 在出現 I 列之前遭遇 D 列")
                p_str = row[col_idx["POWER"]].strip()
                q_str = row[col_idx["QI"]].strip()

                interval_dt_list.append(row[col_idx["INTERVAL_DATETIME"]].strip())
                region_list.append(row[col_idx["REGIONID"]].strip())
                power_list.append(float(p_str) if p_str != "" else np.nan)
                qi_list.append(float(q_str) if q_str != "" else np.nan)
                type_list.append(row[col_idx["TYPE"]].strip())
                lastchanged_list.append(row[col_idx["LASTCHANGED"]].strip())
                source_file_list.append(fname)
                orig_order_list.append(running_idx)
                running_idx += 1
                file_d_count += 1

        if file_d_count != item["expected_d_rows"]:
            raise ValueError(
                f"{fname} D 列筆數不符：manifest={item['expected_d_rows']}, actual={file_d_count}"
            )

    source_categories = [item["file_name"] for item in entries]
    return pd.DataFrame(
        {
            "INTERVAL_DATETIME": pd.Series(interval_dt_list, dtype="string"),
            "REGIONID": pd.Series(region_list, dtype="string"),
            "POWER": pd.Series(power_list, dtype="float64"),
            "QI": pd.Series(qi_list, dtype="float64"),
            "TYPE": pd.Series(type_list, dtype="string"),
            "LASTCHANGED": pd.Series(lastchanged_list, dtype="string"),
            "source_file": pd.Categorical(
                source_file_list, categories=source_categories, ordered=False
            ),
            "_orig_order": np.array(orig_order_list, dtype=np.int64),
        }
    )


def build_file3_raw_parquet(
    df_raw: pd.DataFrame,
    out_path: Path,
    bundle_sha256: str,
    generated_at_utc: str,
) -> dict:
    """產出 File 3：太陽能未清洗原始總表。"""
    cols = [
        "INTERVAL_DATETIME",
        "REGIONID",
        "POWER",
        "QI",
        "TYPE",
        "LASTCHANGED",
        "source_file",
    ]
    schema = pa.schema(
        [
            pa.field("INTERVAL_DATETIME", pa.string()),
            pa.field("REGIONID", pa.string()),
            pa.field("POWER", pa.float64()),
            pa.field("QI", pa.float64()),
            pa.field("TYPE", pa.string()),
            pa.field("LASTCHANGED", pa.string()),
            pa.field("source_file", pa.dictionary(pa.int16(), pa.string())),
        ]
    )
    table = pa.Table.from_pandas(df_raw[cols], schema=schema, preserve_index=False)
    custom_meta = {
        b"pipeline_version": PIPELINE_VERSION.encode("utf-8"),
        b"rooftop_pv_bundle_sha256": bundle_sha256.encode("utf-8"),
        b"generated_at_utc": generated_at_utc.encode("utf-8"),
    }
    write_parquet_zstd(table, out_path, custom_meta)

    file_bytes = int(out_path.stat().st_size)
    file_sha256 = compute_sha256(out_path).lower()
    return {
        "path": to_posix_relpath(out_path),
        "rows": int(len(df_raw)),
        "bytes": file_bytes,
        "sha256": file_sha256,
    }


def load_or_build_file3(
    entries: list[dict],
    start_year: int,
    end_year: int,
    bundle_sha256: str,
    generated_at_utc: str,
) -> tuple[pd.DataFrame, dict]:
    """[2-3/7] 若 File 3 已存在則唯讀載入（確保零變動），否則自原始 CSV 建置。"""
    expected_rows = sum(item["expected_d_rows"] for item in entries)
    file3_path = PROCESSED_DIR / f"AU_AEMO_NEM_rooftop_pv_raw_{start_year}_{end_year}.parquet"

    if file3_path.exists():
        df_raw = pd.read_parquet(file3_path)
        if len(df_raw) != expected_rows:
            raise RuntimeError(
                f"既有 File 3 筆數不符原始總列數：{len(df_raw):,} != {expected_rows:,}"
            )
        df_raw = df_raw.copy()
        df_raw["_orig_order"] = np.arange(len(df_raw), dtype=np.int64)
        file_bytes = int(file3_path.stat().st_size)
        file_sha256 = compute_sha256(file3_path).lower()
        print(
            f"[2-3/7] 唯讀載入既有 File 3（零變動保護）：{file3_path.name} "
            f"({len(df_raw):,} 列, {file_bytes / (1024 * 1024):.2f} MB, sha256={file_sha256[:12]}...)"
        )
        return df_raw, {
            "path": to_posix_relpath(file3_path),
            "rows": int(len(df_raw)),
            "bytes": file_bytes,
            "sha256": file_sha256,
        }

    df_raw = parse_all_raw_csvs(entries)
    file3_info = build_file3_raw_parquet(
        df_raw=df_raw,
        out_path=file3_path,
        bundle_sha256=bundle_sha256,
        generated_at_utc=generated_at_utc,
    )
    print(f"[2-3/7] File 3 寫入完成：{file3_path.name} ({len(df_raw):,} 列)")
    return df_raw, file3_info


def build_file4_hourly_parquet(
    df_raw: pd.DataFrame,
    cutoff_utc: pd.Timestamp,
    start_year: int,
    end_year: int,
    bundle_sha256: str,
    generated_at_utc: str,
) -> tuple[pd.DataFrame, Path, dict, dict, dict]:
    """[4/7] 產出 File 4：五大主州 DAILY 優先、MEASUREMENT 次之之純實測逐時總表。"""
    # 1. 過濾保留五大主州，排除所有子分區
    df_main = df_raw.loc[df_raw["REGIONID"].isin(MAIN_REGIONS)].copy()
    df_main["_dt"] = pd.to_datetime(
        df_main["INTERVAL_DATETIME"], format="%Y/%m/%d %H:%M:%S"
    )
    df_main["_lc"] = pd.to_datetime(
        df_main["LASTCHANGED"], format="%Y/%m/%d %H:%M:%S"
    )

    # 2. 跨檔重疊列依 (INTERVAL_DATETIME, REGIONID, TYPE) 保留最新 LASTCHANGED 去重
    df_main = df_main.sort_values(
        by=["_dt", "REGIONID", "TYPE", "_lc", "_orig_order"],
        kind="mergesort",
    )
    df_dedup = df_main.drop_duplicates(
        subset=["_dt", "REGIONID", "TYPE"], keep="last"
    ).copy()

    df_dedup["interval_start_utc"] = (
        df_dedup["_dt"] - pd.Timedelta(hours=10, minutes=30)
    ).dt.tz_localize("UTC")
    df_dedup["timestamp_utc"] = df_dedup["interval_start_utc"].dt.floor("1h")
    grid_start_utc = df_dedup["interval_start_utc"].min().floor("1h")

    # 3. 僅採用 TYPE IN ('DAILY', 'MEASUREMENT') 且 POWER 非空；徹底排除 SATELLITE。
    #    實測盤點顯示原始檔 QI 無 NaN，且 QI == 0.0 與 POWER 空白 (NaN) 100% 一對一對應；
    #    過濾 POWER.notna() 可確保僅納入有效觀測 (QI ∈ {1.0, 0.7})，缺漏 DAILY 會自然退回有效 MEASUREMENT 或留 NaN。
    df_valid = df_dedup.loc[
        df_dedup["TYPE"].isin(["DAILY", "MEASUREMENT"]) & df_dedup["POWER"].notna()
    ].copy()
    df_valid["_type_prio"] = np.where(df_valid["TYPE"] == "DAILY", 0, 1)
    df_valid = df_valid.sort_values(
        by=["REGIONID", "interval_start_utc", "_type_prio"],
        kind="mergesort",
    )
    df_chosen = df_valid.drop_duplicates(
        subset=["REGIONID", "interval_start_utc"], keep="first"
    ).copy()

    # 統計各州真實最早 / 最晚起訖（DAILY、MEASUREMENT 與合併後 ACTUAL）
    actual_range_by_region: dict[str, dict] = {}
    meas_range_by_region: dict[str, dict] = {}
    first_actual_hour: dict[str, pd.Timestamp] = {}

    for reg in MAIN_REGIONS:
        sub_d = df_valid.loc[(df_valid["REGIONID"] == reg) & (df_valid["TYPE"] == "DAILY")]
        sub_m = df_valid.loc[(df_valid["REGIONID"] == reg) & (df_valid["TYPE"] == "MEASUREMENT")]
        sub_a = df_chosen.loc[df_chosen["REGIONID"] == reg]
        if sub_d.empty or sub_m.empty or sub_a.empty:
            raise RuntimeError(f"{reg} 缺少 DAILY 或 MEASUREMENT 有效紀錄")

        d_min_i = sub_d["interval_start_utc"].idxmin()
        d_max_i = sub_d["interval_start_utc"].idxmax()
        m_min_i = sub_m["interval_start_utc"].idxmin()
        m_max_i = sub_m["interval_start_utc"].idxmax()
        a_min_i = sub_a["interval_start_utc"].idxmin()
        a_max_i = sub_a["interval_start_utc"].idxmax()

        sub_m_aligned = sub_m.loc[sub_m["timestamp_utc"] <= cutoff_utc]
        sub_a_aligned = sub_a.loc[sub_a["timestamp_utc"] <= cutoff_utc]
        first_actual_hour[reg] = sub_a.loc[a_min_i, "timestamp_utc"]

        meas_range_by_region[reg] = {
            "earliest_interval_datetime_nem": str(sub_m.loc[m_min_i, "INTERVAL_DATETIME"]),
            "earliest_interval_start_utc": sub_m.loc[m_min_i, "interval_start_utc"].isoformat(),
            "earliest_hour_utc": sub_m.loc[m_min_i, "timestamp_utc"].isoformat(),
            "latest_interval_datetime_nem": str(sub_m.loc[m_max_i, "INTERVAL_DATETIME"]),
            "latest_interval_start_utc": sub_m.loc[m_max_i, "interval_start_utc"].isoformat(),
            "latest_hour_utc": sub_m.loc[m_max_i, "timestamp_utc"].isoformat(),
            "latest_hour_utc_aligned": sub_m_aligned["timestamp_utc"].max().isoformat(),
        }

        actual_range_by_region[reg] = {
            "earliest_daily_nem": str(sub_d.loc[d_min_i, "INTERVAL_DATETIME"]),
            "earliest_daily_utc": sub_d.loc[d_min_i, "interval_start_utc"].isoformat(),
            "latest_daily_nem": str(sub_d.loc[d_max_i, "INTERVAL_DATETIME"]),
            "latest_daily_utc": sub_d.loc[d_max_i, "interval_start_utc"].isoformat(),
            "earliest_measurement_nem": str(sub_m.loc[m_min_i, "INTERVAL_DATETIME"]),
            "earliest_measurement_utc": sub_m.loc[m_min_i, "interval_start_utc"].isoformat(),
            "latest_measurement_nem": str(sub_m.loc[m_max_i, "INTERVAL_DATETIME"]),
            "latest_measurement_raw_utc": sub_m.loc[m_max_i, "interval_start_utc"].isoformat(),
            "earliest_actual_utc": sub_a.loc[a_min_i, "interval_start_utc"].isoformat(),
            "earliest_actual_hour_utc": first_actual_hour[reg].isoformat(),
            "latest_actual_utc": sub_a_aligned["timestamp_utc"].max().isoformat(),
            "latest_actual_interval_start_utc_aligned": sub_a_aligned["interval_start_utc"].max().isoformat(),
            "latest_actual_raw_interval_start_utc": sub_a.loc[a_max_i, "interval_start_utc"].isoformat(),
        }

    # 4. 切齊電力截止終點後逐時聚合
    df_chosen_aligned = df_chosen.loc[df_chosen["timestamp_utc"] <= cutoff_utc].copy()
    df_chosen_aligned["_is_daily"] = (df_chosen_aligned["TYPE"] == "DAILY").astype(np.int8)
    df_chosen_aligned["_is_meas"] = (df_chosen_aligned["TYPE"] == "MEASUREMENT").astype(np.int8)

    agg_df = (
        df_chosen_aligned.groupby(["REGIONID", "timestamp_utc"], observed=True)
        .agg(
            rooftop_pv_mw=("POWER", "mean"),
            rooftop_pv_mw_min=("POWER", "min"),
            rooftop_pv_mw_max=("POWER", "max"),
            pv_interval_count=("POWER", "count"),
            daily_count=("_is_daily", "sum"),
            measurement_count=("_is_meas", "sum"),
            pv_mean_qi=("QI", "mean"),
            _qi_min=("QI", "min"),
        )
        .reset_index()
        .rename(columns={"REGIONID": "region_id"})
    )
    agg_df["region_id"] = agg_df["region_id"].astype("string")

    if int(agg_df["pv_interval_count"].max()) > 2:
        raise RuntimeError(f"逐時聚合後 pv_interval_count 超過 2：{agg_df['pv_interval_count'].max()}")
    if not (agg_df["pv_interval_count"] == agg_df["daily_count"] + agg_df["measurement_count"]).all():
        raise RuntimeError("pv_interval_count 與 daily_count + measurement_count 不相等")

    # 5. 建立五州完整連續逐時網格（grid_start_utc ~ cutoff_utc）
    full_hours = pd.date_range(grid_start_utc, cutoff_utc, freq="1h", tz="UTC")
    grid_frames = [
        pd.DataFrame(
            {
                "region_id": pd.Series(reg, index=range(len(full_hours)), dtype="string"),
                "timestamp_utc": full_hours,
            }
        )
        for reg in MAIN_REGIONS
    ]
    df_grid = pd.concat(grid_frames, ignore_index=True)

    df_hourly = df_grid.merge(
        agg_df, on=["region_id", "timestamp_utc"], how="left", validate="one_to_one"
    )
    for cnt_col in ["pv_interval_count", "daily_count", "measurement_count"]:
        df_hourly[cnt_col] = df_hourly[cnt_col].fillna(0).astype(np.int8)

    # 6. 5 態 pv_quality_flag 互斥判定
    first_actual_series = df_hourly["region_id"].map(first_actual_hour)
    cnt = df_hourly["pv_interval_count"]
    qi_min = df_hourly["_qi_min"]

    conditions = [
        df_hourly["timestamp_utc"] < first_actual_series,
        cnt == 0,
        cnt == 1,
        (cnt == 2) & (qi_min < 1.0),
    ]
    choices = ["NO_RECORD", "MISSING", "PARTIAL", "DEGRADED_QI"]
    df_hourly["pv_quality_flag"] = pd.Series(
        np.select(conditions, choices, default="OK"),
        index=df_hourly.index,
        dtype="string",
    )

    # 7. 各州 IANA 當地時間 (含 DST 與 +09:30 / +10:30 偏移)
    local_time_arr = pd.Series("", index=df_hourly.index, dtype="string")
    for reg, tz_name in LOCAL_TZ_MAP.items():
        mask = df_hourly["region_id"] == reg
        ts_loc = df_hourly.loc[mask, "timestamp_utc"].dt.tz_convert(ZoneInfo(tz_name))
        formatted = ts_loc.dt.strftime("%Y-%m-%dT%H:%M:%S%z")
        local_time_arr.loc[mask] = (
            formatted.str.slice(0, -2) + ":" + formatted.str.slice(-2)
        )
    df_hourly["local_time"] = local_time_arr

    # 8. NEM 全域絕對夜間標記與夜間非零／負值 QC 旗標
    nem_hour = (df_hourly["timestamp_utc"] + pd.Timedelta(hours=10)).dt.hour
    df_hourly["is_night"] = nem_hour.isin([21, 22, 23, 0, 1, 2, 3]).astype(np.int8)
    df_hourly["qc_negative"] = (
        (df_hourly["rooftop_pv_mw_min"] < 0).fillna(False).astype(np.int8)
    )
    df_hourly["qc_night_nonzero"] = (
        ((df_hourly["is_night"] == 1) & (df_hourly["rooftop_pv_mw_max"] > 0).fillna(False))
        .astype(np.int8)
    )

    df_hourly = df_hourly.drop(columns=["_qi_min"])
    df_hourly = df_hourly.sort_values(["region_id", "timestamp_utc"]).reset_index(drop=True)
    if df_hourly.duplicated(subset=["region_id", "timestamp_utc"]).any():
        raise RuntimeError("File 4 主鍵 (region_id, timestamp_utc) 存在重複列")

    cols = [
        "region_id",
        "timestamp_utc",
        "local_time",
        "rooftop_pv_mw",
        "rooftop_pv_mw_min",
        "rooftop_pv_mw_max",
        "pv_interval_count",
        "daily_count",
        "measurement_count",
        "pv_mean_qi",
        "is_night",
        "qc_negative",
        "qc_night_nonzero",
        "pv_quality_flag",
    ]
    dict_str = pa.dictionary(pa.int16(), pa.string())
    schema = pa.schema(
        [
            pa.field("region_id", dict_str),
            pa.field("timestamp_utc", pa.timestamp("s", tz="UTC")),
            pa.field("local_time", pa.string()),
            pa.field("rooftop_pv_mw", pa.float64()),
            pa.field("rooftop_pv_mw_min", pa.float64()),
            pa.field("rooftop_pv_mw_max", pa.float64()),
            pa.field("pv_interval_count", pa.int8()),
            pa.field("daily_count", pa.int8()),
            pa.field("measurement_count", pa.int8()),
            pa.field("pv_mean_qi", pa.float64()),
            pa.field("is_night", pa.int8()),
            pa.field("qc_negative", pa.int8()),
            pa.field("qc_night_nonzero", pa.int8()),
            pa.field("pv_quality_flag", dict_str),
        ]
    )

    out_path = PROCESSED_DIR / f"AU_AEMO_NEM_rooftop_pv_hourly_{start_year}_{end_year}.parquet"
    table = pa.Table.from_pandas(df_hourly[cols], schema=schema, preserve_index=False)
    custom_meta = {
        b"pipeline_version": PIPELINE_VERSION.encode("utf-8"),
        b"cleaning_policy": CLEANING_POLICY.encode("utf-8"),
        b"rooftop_pv_bundle_sha256": bundle_sha256.encode("utf-8"),
        b"generated_at_utc": generated_at_utc.encode("utf-8"),
    }
    write_parquet_zstd(table, out_path, custom_meta)

    file_bytes = int(out_path.stat().st_size)
    file_sha256 = compute_sha256(out_path).lower()
    print(
        f"[4/7] File 4 寫入完成：{out_path.name} "
        f"({len(df_hourly):,} 列, {len(cols)} 欄, {file_bytes / (1024 * 1024):.2f} MB)"
    )
    return (
        df_hourly[cols],
        out_path,
        {
            "path": to_posix_relpath(out_path),
            "rows": int(len(df_hourly)),
            "bytes": file_bytes,
            "sha256": file_sha256,
        },
        meas_range_by_region,
        actual_range_by_region,
    )


def build_file5_hybrid_parquet(
    df_hourly_pv: pd.DataFrame,
    bundle_sha256: str,
    file4_sha256: str,
    generated_at_utc: str,
) -> tuple[Path, dict]:
    """[5/7] 產出 File 5：以 full_qc 為主表左連接 File 4 形成三電力指標混合表。"""
    base_full_qc_sha256 = compute_sha256(FULL_QC_PATH).lower()
    base_schema = pq.read_schema(FULL_QC_PATH)
    df_base = pd.read_parquet(FULL_QC_PATH)

    expected_rows = len(df_base)
    base_cols = list(df_base.columns)

    df_left = df_base.copy()
    df_left["_reg_key"] = df_left["region_id"].astype("string")

    df_right = df_hourly_pv[
        ["region_id", "timestamp_utc", "rooftop_pv_mw", "pv_quality_flag", "pv_mean_qi", "pv_interval_count"]
    ].copy()
    df_right["_reg_key"] = df_right["region_id"].astype("string")
    df_right["timestamp_utc"] = df_right["timestamp_utc"].astype(
        df_left["timestamp_utc"].dtype
    )
    df_right = df_right.drop(columns=["region_id"])

    df_merged = df_left.merge(
        df_right,
        on=["_reg_key", "timestamp_utc"],
        how="left",
        sort=False,
        validate="one_to_one",
    )

    if len(df_merged) != expected_rows:
        raise RuntimeError(f"左連接筆數異常：{len(df_merged)} != {expected_rows}")
    if not (
        (df_merged["_reg_key"] == df_left["_reg_key"]).all()
        and (df_merged["timestamp_utc"] == df_left["timestamp_utc"]).all()
    ):
        raise RuntimeError("左連接後列順序未保持與主表一致")
    df_merged = df_merged.drop(columns=["_reg_key"])

    df_merged["pv_quality_flag"] = (
        df_merged["pv_quality_flag"].astype("string").fillna("NO_RECORD")
    )
    df_merged["pv_interval_count"] = (
        df_merged["pv_interval_count"].fillna(0).astype(np.int8)
    )
    df_merged["gross_load_mw"] = df_merged["load_mw"] + df_merged["rooftop_pv_mw"]

    load_idx = base_cols.index("load_mw")
    out_cols = [
        *base_cols[: load_idx + 1],
        "rooftop_pv_mw",
        "gross_load_mw",
        *base_cols[load_idx + 1 :],
        "pv_quality_flag",
        "pv_mean_qi",
        "pv_interval_count",
    ]

    base_fields = [base_schema.field(name) for name in base_cols]
    new_fields = [
        *base_fields[: load_idx + 1],
        pa.field("rooftop_pv_mw", pa.float64()),
        pa.field("gross_load_mw", pa.float64()),
        *base_fields[load_idx + 1 :],
        pa.field("pv_quality_flag", pa.dictionary(pa.int16(), pa.string())),
        pa.field("pv_mean_qi", pa.float64()),
        pa.field("pv_interval_count", pa.int8()),
    ]
    new_schema = pa.schema(new_fields)

    out_path = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet"
    table = pa.Table.from_pandas(
        df_merged[out_cols], schema=new_schema, preserve_index=False
    )
    if table.num_rows != 1_160_542:
        raise RuntimeError(f"File 5 列數不符 1,160,542：實際 {table.num_rows:,}")

    custom_meta = {
        b"pipeline_version": PIPELINE_VERSION.encode("utf-8"),
        b"cleaning_policy": CLEANING_POLICY.encode("utf-8"),
        b"base_full_qc_sha256": base_full_qc_sha256.encode("utf-8"),
        b"rooftop_pv_bundle_sha256": bundle_sha256.encode("utf-8"),
        b"rooftop_pv_hourly_sha256": file4_sha256.encode("utf-8"),
        b"generated_at_utc": generated_at_utc.encode("utf-8"),
    }
    write_parquet_zstd(table, out_path, custom_meta)

    file_bytes = int(out_path.stat().st_size)
    file_sha256 = compute_sha256(out_path).lower()
    print(
        f"[5/7] File 5 寫入完成：{out_path.name} "
        f"({table.num_rows:,} 列, {len(out_cols)} 欄, {file_bytes / (1024 * 1024):.2f} MB)"
    )
    return out_path, {
        "path": to_posix_relpath(out_path),
        "rows": int(table.num_rows),
        "columns": out_cols,
        "bytes": file_bytes,
        "sha256": file_sha256,
    }


def write_processed_manifest(
    raw_manifest: dict,
    raw_manifest_sha256: str,
    entries: list[dict],
    bundle_sha256: str,
    df_raw: pd.DataFrame,
    start_year: int,
    end_year: int,
    cutoff_utc: pd.Timestamp,
    cutoff_end_nem: datetime,
    meas_range_by_region: dict,
    actual_range_by_region: dict,
    file3_info: dict,
    file4_info: dict,
    generated_at_utc: str,
) -> None:
    """[6/7] 產出或更新 data/processed/rooftop_pv_raw_manifest.json。"""
    type_eras: dict[str, dict] = {}
    for pv_type, sub in df_raw.groupby("TYPE", observed=True):
        type_eras[str(pv_type)] = {
            "rows": int(len(sub)),
            "earliest_interval_datetime_nem": str(sub["INTERVAL_DATETIME"].min()),
            "latest_interval_datetime_nem": str(sub["INTERVAL_DATETIME"].max()),
        }

    type_qi_counts = {
        f"{t}|{q}": int(cnt)
        for (t, q), cnt in df_raw.groupby(["TYPE", "QI"], dropna=False).size().items()
    }
    region_counts = {
        str(k): int(v) for k, v in df_raw["REGIONID"].value_counts().sort_index().items()
    }

    mmsdm_count = sum(1 for e in entries if e["kind"] == "MMSDM")
    weekly_count = sum(1 for e in entries if e["kind"] == "ARCHIVE_WEEKLY")
    total_bytes = sum(e["bytes"] for e in entries)
    total_d_rows = sum(e["expected_d_rows"] for e in entries)

    file_records: list[dict] = []
    for e in sorted(entries, key=lambda x: x["project_rel_path"]):
        meta = e["meta"]
        rec = {
            "relative_path": e["project_rel_path"],
            "file_name": e["file_name"],
            "kind": e["kind"],
            "rows": e["expected_d_rows"],
            "bytes": e["bytes"],
            "sha256": e["sha256"],
            "source_url": meta.get("source_url"),
        }
        if e["kind"] == "MMSDM":
            rec["source_zip_name"] = meta.get("source_zip_name")
            rec["source_zip_sha256"] = meta.get("source_zip_sha256")
        else:
            rec["parent_zip_name"] = meta.get("parent_zip_name")
            rec["parent_zip_sha256"] = meta.get("parent_zip_sha256")
            rec["source_member_name"] = meta.get("source_member_name")
        file_records.append(rec)

    manifest = {
        "generated_at_utc": generated_at_utc,
        "pipeline_version": PIPELINE_VERSION,
        "cleaning_policy": CLEANING_POLICY,
        "hash_spec": HASH_SPEC,
        "bundle_sha256": bundle_sha256,
        "raw_manifest_ref": {
            "path": to_posix_relpath(RAW_MANIFEST_PATH),
            "sha256": raw_manifest_sha256,
        },
        "source_counts": {
            "mmsdm": mmsdm_count,
            "archive_weekly": weekly_count,
            "total": len(entries),
        },
        "totals": {
            "bytes": total_bytes,
            "d_rows": total_d_rows,
        },
        "start_year": start_year,
        "end_year": end_year,
        "alignment": {
            "cutoff_utc": cutoff_utc.isoformat(),
            "cutoff_end_nem": cutoff_end_nem.strftime("%Y/%m/%d %H:%M:%S"),
        },
        "earliest_raw_month": raw_manifest["mmsdm_probe"]["earliest_month"],
        "type_eras": type_eras,
        "type_qi_counts": dict(sorted(type_qi_counts.items())),
        "region_counts": region_counts,
        "actual_range_by_region": actual_range_by_region,
        "measurement_range_by_region": meas_range_by_region,
        "outputs": {
            "rooftop_pv_raw": file3_info,
            "rooftop_pv_hourly": file4_info,
        },
        "files": file_records,
    }

    tmp_path = OUTPUT_MANIFEST_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    tmp_path.replace(OUTPUT_MANIFEST_PATH)
    print(f"[6/7] 太陽能指紋清單更新完成：{OUTPUT_MANIFEST_PATH.name}")


def rebuild_sqlite_from_file5(file5_path: Path) -> dict:
    """[7/7] 直接自磁碟讀取 File 5 並重建 SQLite 28 張按 UTC 年份分表 (nem_1999..nem_2026)。"""
    df_file5 = pd.read_parquet(file5_path)
    cols = list(df_file5.columns)

    utc_years = df_file5["timestamp_utc"].dt.year
    df_sql = df_file5.copy()
    df_sql["timestamp_utc"] = df_file5["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    ddl_map = {
        "region_id": "TEXT NOT NULL",
        "timestamp_utc": "TEXT NOT NULL",
        "local_date": "TEXT NOT NULL",
        "local_hour": "INTEGER NOT NULL",
        "day_of_week": "INTEGER NOT NULL",
        "is_weekend": "INTEGER NOT NULL",
        "is_dst": "INTEGER NOT NULL",
        "load_mw": "REAL",
        "rooftop_pv_mw": "REAL",
        "gross_load_mw": "REAL",
        "day_type": "TEXT NOT NULL",
        "is_public_holiday": "INTEGER NOT NULL",
        "is_covid_period": "INTEGER NOT NULL",
        "is_missing": "INTEGER NOT NULL",
        "quality_flag": "TEXT NOT NULL",
        "iana_tz": "TEXT NOT NULL",
        "timestamp_local": "TEXT NOT NULL",
        "raw_interval_min": "INTEGER NOT NULL",
        "sample_count": "INTEGER NOT NULL",
        "expected_samples": "INTEGER NOT NULL",
        "is_partial_hour": "INTEGER NOT NULL",
        "is_duplicate": "INTEGER NOT NULL",
        "is_dst_transition": "INTEGER NOT NULL",
        "holiday_name": "TEXT",
        "source_file": "TEXT",
        "source_file_sha256": "TEXT",
        "version": "TEXT NOT NULL",
        "pv_quality_flag": "TEXT NOT NULL",
        "pv_mean_qi": "REAL",
        "pv_interval_count": "INTEGER NOT NULL",
    }
    if set(cols) != set(ddl_map):
        raise ValueError(f"File 5 欄位集合與 SQLite DDL 不符：{cols}")

    ddl_lines = [f"    {c} {ddl_map[c]}" for c in cols]
    ddl_lines.append("    PRIMARY KEY (region_id, timestamp_utc)")
    ddl_body = ",\n".join(ddl_lines)
    placeholders = ", ".join(["?"] * len(cols))

    tmp_db_path = SQLITE_OUTPUT_PATH.with_suffix(".db.tmp")
    if tmp_db_path.exists():
        tmp_db_path.unlink()

    table_counts: dict[str, int] = {}
    conn = sqlite3.connect(str(tmp_db_path))
    try:
        conn.execute("PRAGMA journal_mode = OFF;")
        conn.execute("PRAGMA synchronous = OFF;")

        for year in sorted(utc_years.unique().tolist()):
            tbl_name = f"nem_{int(year)}"
            sub = df_sql.loc[utc_years == year, cols]
            obj_df = sub.astype(object).where(sub.notna(), None)
            rows_tuples = list(obj_df.itertuples(index=False, name=None))

            with conn:
                conn.execute(f"CREATE TABLE {tbl_name} (\n{ddl_body}\n);")
                conn.executemany(
                    f"INSERT INTO {tbl_name} VALUES ({placeholders});",
                    rows_tuples,
                )
                conn.execute(
                    f"CREATE INDEX idx_{tbl_name}_region_local_date "
                    f"ON {tbl_name} (region_id, local_date);"
                )
            table_counts[tbl_name] = len(rows_tuples)
    finally:
        conn.close()

    if SQLITE_OUTPUT_PATH.exists():
        SQLITE_OUTPUT_PATH.unlink()
    tmp_db_path.replace(SQLITE_OUTPUT_PATH)

    db_mb = SQLITE_OUTPUT_PATH.stat().st_size / (1024 * 1024)
    print(
        f"[7/7] SQLite 28 張年表重建完成：{SQLITE_OUTPUT_PATH.name} "
        f"(表數={len(table_counts)}, 總列數={sum(table_counts.values()):,}, {db_mb:.2f} MB)"
    )
    return table_counts


def run_build() -> None:
    t0 = time.perf_counter()
    print("=" * 72)
    print(f"LoadPulse 屋頂太陽能建置與 SQLite 重建管線 v{PIPELINE_VERSION}")
    print(f"清洗規則：{CLEANING_POLICY}")
    print("=" * 72)

    raw_manifest, raw_manifest_sha256, entries, bundle_sha256 = verify_raw_manifest()
    cutoff_utc = pd.Timestamp(raw_manifest["alignment"]["cutoff_timestamp_utc"])
    if cutoff_utc.tzinfo is None:
        cutoff_utc = cutoff_utc.tz_localize("UTC")
    else:
        cutoff_utc = cutoff_utc.tz_convert("UTC")
    cutoff_end_nem = datetime.strptime(
        raw_manifest["alignment"]["cutoff_end_nem"], "%Y/%m/%d %H:%M:%S"
    )

    # 依原始清單動態計算時間範圍
    earliest_nem_str = min(
        str(e["meta"]["interval_datetime_min"])
        for e in entries
        if e["meta"].get("interval_datetime_min")
    )
    earliest_nem_dt = pd.to_datetime(earliest_nem_str, format="%Y/%m/%d %H:%M:%S")
    earliest_start_utc = (earliest_nem_dt - pd.Timedelta(hours=10, minutes=30)).tz_localize("UTC")
    start_year = int(earliest_start_utc.year)
    end_year = int(cutoff_utc.year)
    print(
        f"[INFO] 動態計算時間範圍：START_YEAR={start_year} "
        f"(earliest_interval_start_utc={earliest_start_utc.isoformat()}), END_YEAR={end_year}"
    )

    generated_at_utc = datetime.now(timezone.utc).isoformat()

    df_raw, file3_info = load_or_build_file3(
        entries=entries,
        start_year=start_year,
        end_year=end_year,
        bundle_sha256=bundle_sha256,
        generated_at_utc=generated_at_utc,
    )

    df_hourly_pv, _, file4_info, meas_range_by_region, actual_range_by_region = (
        build_file4_hourly_parquet(
            df_raw=df_raw,
            cutoff_utc=cutoff_utc,
            start_year=start_year,
            end_year=end_year,
            bundle_sha256=bundle_sha256,
            generated_at_utc=generated_at_utc,
        )
    )

    file5_path, _ = build_file5_hybrid_parquet(
        df_hourly_pv=df_hourly_pv,
        bundle_sha256=bundle_sha256,
        file4_sha256=file4_info["sha256"],
        generated_at_utc=generated_at_utc,
    )

    write_processed_manifest(
        raw_manifest=raw_manifest,
        raw_manifest_sha256=raw_manifest_sha256,
        entries=entries,
        bundle_sha256=bundle_sha256,
        df_raw=df_raw,
        start_year=start_year,
        end_year=end_year,
        cutoff_utc=cutoff_utc,
        cutoff_end_nem=cutoff_end_nem,
        meas_range_by_region=meas_range_by_region,
        actual_range_by_region=actual_range_by_region,
        file3_info=file3_info,
        file4_info=file4_info,
        generated_at_utc=generated_at_utc,
    )

    rebuild_sqlite_from_file5(file5_path)

    elapsed = time.perf_counter() - t0
    print("=" * 72)
    print(f"建置與重建全部完成！總耗時：{elapsed:.2f} 秒")
    print("=" * 72)


if __name__ == "__main__":
    run_build()
