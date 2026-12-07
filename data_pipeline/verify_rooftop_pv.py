"""自動化對帳驗證與 DAILY vs MEASUREMENT 重疊期分析腳本（v2.2.0）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

PIPELINE_VERSION = "2.2.0"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
RAW_ELEC_DIR = PROJECT_ROOT / "data" / "raw" / "Australia_AEMO"
RAW_PV_DIR = PROJECT_ROOT / "data" / "raw" / "Australia_AEMO_Rooftop_PV"

FILE1_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026.parquet"
FILE2_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet"
FILE5_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet"
SQLITE_PATH = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026.db"
PV_MANIFEST_PATH = PROCESSED_DIR / "rooftop_pv_raw_manifest.json"
HANDOFF_PATH = PROCESSED_DIR / "pv_v220_handoff.json"

MAIN_REGIONS = ["NSW1", "QLD1", "SA1", "TAS1", "VIC1"]

PROTECTED_BASELINES = {
    "data/processed/AU_AEMO_NEM_hourly_1999_2026.parquet": (
        "99b9e7eb8bfba9c417e4ef95819a28d16ac0a6ac9866780aec0f17c3cc61ac2c"
    ),
    "data/processed/AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet": (
        "37c9e185b74ce871750857355eef774c77c6262f8841538f5ff4e154d958bd91"
    ),
    "data/processed/AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet": (
        "4029f12a867e2d6cc24ba4a56c9a0247fc0c86b3ef2ec6e247c9bdebf5bfbbe5"
    ),
    "data/processed/AU_AEMO_NEM_raw_1998_2026.parquet": (
        "ba37ed923620fc985e791243559acf310ea02f1dab51923aae6929f111e458e7"
    ),
    "data/processed/raw_bundle_manifest.json": (
        "71597658f4d7e1dac971f957b8ebb2b26fe24896c06da531a72c97bed247f7a5"
    ),
    "data/raw/Australia_AEMO/raw_manifest.json": (
        "1b8869f7b904d468da35c036e37bca3e662556a908ebbf336954628f1a09326b"
    ),
    "data/raw/Australia_AEMO_Rooftop_PV/raw_manifest.json": (
        "70f44c6558c489e400e7bbb71ed83b864f412771a4f16e781062926108f20504"
    ),
}


def compute_sha256(file_path: Path) -> str:
    """以串流方式計算本地檔案之 SHA-256 十六進位雜湊值。"""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def series_equal_with_nan(s1: pd.Series, s2: pd.Series, name: str) -> None:
    """比對兩組 Series（字串/類別轉 str、NaN 與 NaN 視為相等、數值完全相等）。"""
    na1 = s1.isna().to_numpy()
    na2 = s2.isna().to_numpy()
    assert np.array_equal(na1, na2), f"欄位 {name} 缺失值位置不一致"
    if pd.api.types.is_numeric_dtype(s1.dtype) and pd.api.types.is_numeric_dtype(s2.dtype):
        v1 = s1.to_numpy(dtype=np.float64)[~na1]
        v2 = s2.to_numpy(dtype=np.float64)[~na2]
        assert np.array_equal(v1, v2), f"欄位 {name} 數值不相等（max_diff={np.max(np.abs(v1 - v2))}）"
    else:
        v1 = s1[~na1].astype(str).to_numpy()
        v2 = s2[~na2].astype(str).to_numpy()
        assert np.array_equal(v1, v2), f"欄位 {name} 字串值不相等"


def compute_overlap_metrics(sub: pd.DataFrame) -> dict:
    """計算重疊區間內 DAILY vs MEASUREMENT 之一致性指標（diff = DAILY - MEASUREMENT）。"""
    d = sub["diff"].to_numpy(dtype=np.float64)
    ad = np.abs(d)
    r = float(np.corrcoef(sub["p_daily"], sub["p_meas"])[0, 1])
    return {
        "n": int(len(sub)),
        "daily_mean_mw": round(float(sub["p_daily"].mean()), 4),
        "measurement_mean_mw": round(float(sub["p_meas"].mean()), 4),
        "bias_mw": round(float(d.mean()), 4),
        "mae_mw": round(float(ad.mean()), 4),
        "rmse_mw": round(float(np.sqrt(np.mean(d ** 2))), 4),
        "pearson_r": round(r, 6),
        "max_abs_diff_mw": round(float(ad.max()), 4),
        "exact_match_pct": round(float((ad < 0.01).mean() * 100.0), 4),
        "p95_abs_diff_mw": round(float(np.percentile(ad, 95)), 4),
    }


def analyze_daily_vs_measurement_overlap(df_f3_dedup: pd.DataFrame) -> dict:
    """針對 File 3 去重後五大主州 30 分鐘資料執行 DAILY vs MEASUREMENT 重疊期量化一致性分析。"""
    d_df = (
        df_f3_dedup.loc[df_f3_dedup["TYPE"] == "DAILY", ["REGIONID", "interval_start_utc", "INTERVAL_DATETIME", "POWER", "QI"]]
        .rename(columns={"POWER": "p_daily", "QI": "qi_daily", "INTERVAL_DATETIME": "nem_daily"})
    )
    m_df = (
        df_f3_dedup.loc[df_f3_dedup["TYPE"] == "MEASUREMENT", ["REGIONID", "interval_start_utc", "INTERVAL_DATETIME", "POWER", "QI"]]
        .rename(columns={"POWER": "p_meas", "QI": "qi_meas", "INTERVAL_DATETIME": "nem_meas"})
    )

    ov_start_utc = max(d_df["interval_start_utc"].min(), m_df["interval_start_utc"].min())
    ov_end_utc = min(d_df["interval_start_utc"].max(), m_df["interval_start_utc"].max())
    ov_start_nem = (ov_start_utc + pd.Timedelta(hours=10, minutes=30)).strftime("%Y/%m/%d %H:%M:%S")
    ov_end_nem = (ov_end_utc + pd.Timedelta(hours=10, minutes=30)).strftime("%Y/%m/%d %H:%M:%S")

    grid_times = pd.date_range(ov_start_utc, ov_end_utc, freq="30min", tz="UTC")
    full_idx = (
        pd.MultiIndex.from_product([MAIN_REGIONS, grid_times], names=["REGIONID", "interval_start_utc"])
        .to_frame()
        .reset_index(drop=True)
    )
    ov = (
        full_idx.merge(d_df, on=["REGIONID", "interval_start_utc"], how="left")
        .merge(m_df, on=["REGIONID", "interval_start_utc"], how="left")
    )

    d_valid = ov["p_daily"].notna()
    m_valid = ov["p_meas"].notna()
    both_valid = int((d_valid & m_valid).sum())
    daily_only_valid = int((d_valid & ~m_valid).sum())
    meas_only_valid = int((~d_valid & m_valid).sum())
    neither_valid = int((~d_valid & ~m_valid).sum())

    meas_absent_rows = int(ov["qi_meas"].isna().sum())
    meas_blank_qi0_rows = int((ov["qi_meas"] == 0.0).sum())

    daily_only_by_region = {
        reg: {
            "total_missing_in_measurement": int(((ov["REGIONID"] == reg) & d_valid & ~m_valid).sum()),
            "absent_row": int(((ov["REGIONID"] == reg) & ov["qi_meas"].isna()).sum()),
            "blank_power_qi0": int(((ov["REGIONID"] == reg) & (ov["qi_meas"] == 0.0)).sum()),
        }
        for reg in MAIN_REGIONS
    }

    qi_crosstab: dict[str, int] = {}
    q_d_str = ov["qi_daily"].fillna(-1.0).map(lambda v: "ABSENT" if v < 0 else f"{v:.1f}")
    q_m_str = ov["qi_meas"].fillna(-1.0).map(lambda v: "ABSENT" if v < 0 else f"{v:.1f}")
    for (qd, qm), cnt in pd.DataFrame({"qd": q_d_str, "qm": q_m_str}).value_counts().items():
        qi_crosstab[f"DAILY={qd} | MEASUREMENT={qm}"] = int(cnt)

    both = ov.loc[d_valid & m_valid].copy()
    both["diff"] = both["p_daily"] - both["p_meas"]
    daytime = both.loc[(both["p_daily"] > 0) | (both["p_meas"] > 0)].copy()

    all_intervals_stats = {"NEM": compute_overlap_metrics(both)}
    daytime_stats = {"NEM": compute_overlap_metrics(daytime)}
    for reg in MAIN_REGIONS:
        all_intervals_stats[reg] = compute_overlap_metrics(both.loc[both["REGIONID"] == reg])
        daytime_stats[reg] = compute_overlap_metrics(daytime.loc[daytime["REGIONID"] == reg])

    daytime["ym"] = (daytime["interval_start_utc"] + pd.Timedelta(hours=10)).dt.strftime("%Y-%m")
    monthly_daytime = {}
    for ym, sub_ym in daytime.groupby("ym", sort=True):
        monthly_daytime[ym] = {
            "n": int(len(sub_ym)),
            "bias_mw": round(float(sub_ym["diff"].mean()), 4),
            "mae_mw": round(float(sub_ym["diff"].abs().mean()), 4),
            "rmse_mw": round(float(np.sqrt(np.mean(sub_ym["diff"] ** 2))), 4),
            "max_abs_diff_mw": round(float(sub_ym["diff"].abs().max()), 4),
        }

    big = daytime.loc[daytime["diff"].abs() > 80.0].copy()
    big["nem_date"] = (big["interval_start_utc"] + pd.Timedelta(hours=10)).dt.strftime("%Y-%m-%d")
    large_deviation_events = []
    for (nem_date, reg), sub_b in big.groupby(["nem_date", "REGIONID"], sort=True):
        idx_max = sub_b["diff"].abs().idxmax()
        large_deviation_events.append(
            {
                "nem_date": str(nem_date),
                "region_id": str(reg),
                "interval_count_gt_80mw": int(len(sub_b)),
                "peak_diff_mw": round(float(sub_b.loc[idx_max, "diff"]), 3),
                "daily_mw_at_peak": round(float(sub_b.loc[idx_max, "p_daily"]), 3),
                "measurement_mw_at_peak": round(float(sub_b.loc[idx_max, "p_meas"]), 3),
                "measurement_qi_min": float(sub_b["qi_meas"].min()),
            }
        )

    tail_win = both.loc[both["interval_start_utc"] >= (ov_end_utc - pd.Timedelta(days=3))]
    tail_metrics = {
        "window_utc_start": (ov_end_utc - pd.Timedelta(days=3)).isoformat(),
        "window_utc_end": ov_end_utc.isoformat(),
        "n": int(len(tail_win)),
        "mae_mw": round(float(tail_win["diff"].abs().mean()), 4),
        "max_abs_diff_mw": round(float(tail_win["diff"].abs().max()), 4),
    }

    return {
        "overlap_window": {
            "start_utc": ov_start_utc.isoformat(),
            "end_utc": ov_end_utc.isoformat(),
            "start_nem": ov_start_nem,
            "end_nem": ov_end_nem,
            "total_slots_5reg": int(len(ov)),
            "slots_per_region": int(len(ov) // len(MAIN_REGIONS)),
        },
        "completeness_and_qi": {
            "both_valid_power": both_valid,
            "daily_valid_only": daily_only_valid,
            "measurement_valid_only": meas_only_valid,
            "neither_valid": neither_valid,
            "measurement_absent_rows": meas_absent_rows,
            "measurement_blank_qi0_rows": meas_blank_qi0_rows,
            "daily_only_by_region": daily_only_by_region,
            "qi_crosstab": dict(sorted(qi_crosstab.items())),
        },
        "all_intervals_metrics": all_intervals_stats,
        "daytime_metrics": daytime_stats,
        "monthly_daytime_metrics": monthly_daytime,
        "large_deviation_events_gt_80mw": large_deviation_events,
        "retirement_boundary_last_3days": tail_metrics,
    }


def verify_all() -> dict:
    t0 = time.perf_counter()
    checks: dict[str, dict] = {}

    pv_manifest = json.loads(PV_MANIFEST_PATH.read_text(encoding="utf-8"))
    start_year = int(pv_manifest["start_year"])
    end_year = int(pv_manifest["end_year"])
    file3_path = PROJECT_ROOT / pv_manifest["outputs"]["rooftop_pv_raw"]["path"]
    file4_path = PROJECT_ROOT / pv_manifest["outputs"]["rooftop_pv_hourly"]["path"]

    # --------------------------------------------------
    # 1. 受保護檔案、舊試跑殘留與既有純電力原始檔驗證
    # --------------------------------------------------
    for pilot_dir in ["au_rooftop_pv_pilot", "wa_wem_pilot"]:
        assert not (PROJECT_ROOT / pilot_dir).exists(), f"試跑目錄不應存在：{pilot_dir}"

    actual_protected: dict[str, str] = {}
    for rel_path, expected_sha in PROTECTED_BASELINES.items():
        actual_sha = compute_sha256(PROJECT_ROOT / rel_path)
        assert actual_sha == expected_sha, (
            f"受保護檔案雜湊變動：{rel_path} ({actual_sha} != {expected_sha})"
        )
        actual_protected[rel_path] = actual_sha

    elec_manifest = json.loads((RAW_ELEC_DIR / "raw_manifest.json").read_text(encoding="utf-8"))
    for rel_key, meta in elec_manifest["files"].items():
        p = RAW_ELEC_DIR / rel_key
        assert p.exists(), f"既有電力原始檔缺失：{rel_key}"
        assert compute_sha256(p) == meta["sha256"].lower(), f"既有電力原始檔 SHA 變動：{rel_key}"
    elec_disk_count = sum(1 for p in RAW_ELEC_DIR.rglob("*") if p.is_file())
    assert elec_disk_count == 1604, f"data/raw/Australia_AEMO 檔案數應為 1604，實際 {elec_disk_count}"

    checks["protected_files"] = {
        "status": "PASS",
        "protected_baseline_count": len(actual_protected),
        "raw_electricity_files_verified": len(elec_manifest["files"]),
        "raw_electricity_disk_total": elec_disk_count,
        "pilot_dirs_removed": True,
    }
    print("[PASS 1/7] 受保護基準檔 (含 File 1/2/3)、1,604 電力原始檔與舊試跑清除驗證通過。")

    # --------------------------------------------------
    # 2. 太陽能原始檔與 bundle_sha256 驗證
    # --------------------------------------------------
    h_bundle = hashlib.sha256()
    for item in sorted(pv_manifest["files"], key=lambda x: x["relative_path"]):
        p = PROJECT_ROOT / item["relative_path"]
        assert p.exists(), f"太陽能原始檔缺失：{item['relative_path']}"
        sha = compute_sha256(p)
        assert sha == item["sha256"].lower(), f"太陽能原始檔 SHA 不符：{item['relative_path']}"
        h_bundle.update(f"{item['relative_path']}:{sha}\n".encode("utf-8"))
    recomputed_bundle = h_bundle.hexdigest().lower()
    assert recomputed_bundle == pv_manifest["bundle_sha256"].lower(), (
        f"bundle_sha256 不符：{recomputed_bundle} != {pv_manifest['bundle_sha256']}"
    )
    pv_disk_count = sum(1 for p in RAW_PV_DIR.rglob("*") if p.is_file())
    assert pv_disk_count == 2140, f"data/raw/Australia_AEMO_Rooftop_PV 檔案數應為 2140，實際 {pv_disk_count}"

    checks["raw_pv_files"] = {
        "status": "PASS",
        "files_verified": len(pv_manifest["files"]),
        "disk_total_with_manifest": pv_disk_count,
        "bundle_sha256": recomputed_bundle,
    }
    print(f"[PASS 2/7] 太陽能原始檔 ({len(pv_manifest['files']):,} 檔) 與 bundle_sha256 驗證通過。")

    # --------------------------------------------------
    # 3. File 5 與 full_qc 主表一致與 load_mw 誤差為 0.0
    # --------------------------------------------------
    df_full_qc = pd.read_parquet(FILE2_PATH)
    df_file5 = pd.read_parquet(FILE5_PATH)

    assert len(df_full_qc) == 1_160_542
    assert len(df_file5) == 1_160_542
    assert (df_file5["region_id"].astype(str) == df_full_qc["region_id"].astype(str)).all()
    assert (df_file5["timestamp_utc"] == df_full_qc["timestamp_utc"]).all()

    for col in df_full_qc.columns:
        series_equal_with_nan(df_file5[col], df_full_qc[col], f"File5.{col}")

    load_diff = (df_file5["load_mw"] - df_full_qc["load_mw"]).abs().max()
    assert float(load_diff) == 0.0, f"load_mw 最大誤差不為 0：{load_diff}"

    checks["file5_vs_full_qc"] = {
        "status": "PASS",
        "rows": int(len(df_file5)),
        "load_mw_max_abs_diff": 0.0,
        "original_25_columns_identical": True,
    }
    print("[PASS 3/7] File 5 與 full_qc 之 1,160,542 列與 25 個原始欄位完全一致 (load_mw diff=0.0)。")

    # --------------------------------------------------
    # 4. gross_load_mw 定義核對
    # --------------------------------------------------
    both_valid = df_file5["load_mw"].notna() & df_file5["rooftop_pv_mw"].notna()
    assert np.array_equal(df_file5["gross_load_mw"].notna().to_numpy(), both_valid.to_numpy())
    gross_diff = (
        df_file5.loc[both_valid, "gross_load_mw"]
        - (df_file5.loc[both_valid, "load_mw"] + df_file5.loc[both_valid, "rooftop_pv_mw"])
    ).abs().max()
    assert float(gross_diff) == 0.0

    checks["gross_load_mw"] = {
        "status": "PASS",
        "valid_rows": int(both_valid.sum()),
        "max_abs_diff": 0.0,
    }
    print("[PASS 4/7] gross_load_mw 精確等於 load_mw + rooftop_pv_mw 且 NaN 傳遞正確。")

    # --------------------------------------------------
    # 5. 獨立重算 DAILY > MEASUREMENT > NaN 與零 SATELLITE 污染檢核
    # --------------------------------------------------
    df_file3 = pd.read_parquet(file3_path)
    df_file4 = pd.read_parquet(file4_path)

    df_f3_main = df_file3.loc[df_file3["REGIONID"].isin(MAIN_REGIONS)].copy()
    df_f3_main["_dt"] = pd.to_datetime(df_f3_main["INTERVAL_DATETIME"], format="%Y/%m/%d %H:%M:%S")
    df_f3_main["_lc"] = pd.to_datetime(df_f3_main["LASTCHANGED"], format="%Y/%m/%d %H:%M:%S")
    df_f3_main["_orig_order"] = np.arange(len(df_f3_main), dtype=np.int64)
    df_f3_main = df_f3_main.sort_values(
        by=["_dt", "REGIONID", "TYPE", "_lc", "_orig_order"], kind="mergesort"
    )
    df_f3_dedup = df_f3_main.drop_duplicates(subset=["_dt", "REGIONID", "TYPE"], keep="last").copy()
    df_f3_dedup["interval_start_utc"] = (
        df_f3_dedup["_dt"] - pd.Timedelta(hours=10, minutes=30)
    ).dt.tz_localize("UTC")
    df_f3_dedup["timestamp_utc"] = df_f3_dedup["interval_start_utc"].dt.floor("1h")

    overlap_analysis = analyze_daily_vs_measurement_overlap(df_f3_dedup)

    cutoff_utc = pd.Timestamp(pv_manifest["alignment"]["cutoff_utc"])
    df_f3_valid = df_f3_dedup.loc[
        df_f3_dedup["TYPE"].isin(["DAILY", "MEASUREMENT"])
        & df_f3_dedup["POWER"].notna()
    ].copy()
    df_f3_valid["_prio"] = np.where(df_f3_valid["TYPE"] == "DAILY", 0, 1)
    df_f3_valid = df_f3_valid.sort_values(
        by=["REGIONID", "interval_start_utc", "_prio"], kind="mergesort"
    )
    df_f3_chosen = df_f3_valid.drop_duplicates(
        subset=["REGIONID", "interval_start_utc"], keep="first"
    ).copy()
    df_f3_chosen = df_f3_chosen.loc[df_f3_chosen["timestamp_utc"] <= cutoff_utc].copy()
    df_f3_chosen["_is_d"] = (df_f3_chosen["TYPE"] == "DAILY").astype(np.int8)
    df_f3_chosen["_is_m"] = (df_f3_chosen["TYPE"] == "MEASUREMENT").astype(np.int8)

    observed_valid_qis = set(df_f3_chosen["QI"].dropna().unique().tolist())
    assert 0.6 not in observed_valid_qis, "有效實測不應含 0.6 QI"
    allowed_mean_qis = {0.5 * (a + b) for a in observed_valid_qis for b in observed_valid_qis} | observed_valid_qis

    recomp_agg = (
        df_f3_chosen.groupby(["REGIONID", "timestamp_utc"], observed=True)
        .agg(
            recomp_pv_mw=("POWER", "mean"),
            recomp_cnt=("POWER", "count"),
            recomp_daily_cnt=("_is_d", "sum"),
            recomp_meas_cnt=("_is_m", "sum"),
            recomp_qi_mean=("QI", "mean"),
            recomp_qi_min=("QI", "min"),
        )
        .reset_index()
        .rename(columns={"REGIONID": "region_id"})
    )

    f4_check = df_file4.copy()
    f4_check["_reg"] = f4_check["region_id"].astype("string")
    f4_check["timestamp_utc"] = f4_check["timestamp_utc"].dt.tz_convert("UTC")
    recomp_agg["_reg"] = recomp_agg["region_id"].astype("string")
    recomp_agg["timestamp_utc"] = recomp_agg["timestamp_utc"].astype(f4_check["timestamp_utc"].dtype)

    merged_f4 = f4_check.merge(
        recomp_agg[
            [
                "_reg",
                "timestamp_utc",
                "recomp_pv_mw",
                "recomp_cnt",
                "recomp_daily_cnt",
                "recomp_meas_cnt",
                "recomp_qi_mean",
                "recomp_qi_min",
            ]
        ],
        on=["_reg", "timestamp_utc"],
        how="left",
        validate="one_to_one",
    )
    for c in ["recomp_cnt", "recomp_daily_cnt", "recomp_meas_cnt"]:
        merged_f4[c] = merged_f4[c].fillna(0).astype(np.int8)

    series_equal_with_nan(merged_f4["rooftop_pv_mw"], merged_f4["recomp_pv_mw"], "File4.rooftop_pv_mw")
    series_equal_with_nan(merged_f4["pv_interval_count"], merged_f4["recomp_cnt"], "File4.pv_interval_count")
    series_equal_with_nan(merged_f4["daily_count"], merged_f4["recomp_daily_cnt"], "File4.daily_count")
    series_equal_with_nan(merged_f4["measurement_count"], merged_f4["recomp_meas_cnt"], "File4.measurement_count")
    series_equal_with_nan(merged_f4["pv_mean_qi"], merged_f4["recomp_qi_mean"], "File4.pv_mean_qi")
    assert (merged_f4["pv_interval_count"] == merged_f4["daily_count"] + merged_f4["measurement_count"]).all()

    actual_mean_qis = set(df_file4["pv_mean_qi"].dropna().unique().tolist())
    assert actual_mean_qis.issubset(allowed_mean_qis)
    assert 0.6 not in actual_mean_qis

    sat_keys = set(
        zip(
            df_f3_dedup.loc[
                (df_f3_dedup["TYPE"] == "SATELLITE") & (df_f3_dedup["timestamp_utc"] <= cutoff_utc),
                "REGIONID",
            ].astype(str),
            df_f3_dedup.loc[
                (df_f3_dedup["TYPE"] == "SATELLITE") & (df_f3_dedup["timestamp_utc"] <= cutoff_utc),
                "timestamp_utc",
            ],
        )
    )
    actual_keys = set(zip(df_f3_chosen["REGIONID"].astype(str), df_f3_chosen["timestamp_utc"]))
    sat_only_keys = sat_keys - actual_keys
    if sat_only_keys:
        f4_key_series = list(zip(f4_check["_reg"].astype(str), f4_check["timestamp_utc"]))
        is_sat_only = pd.Series([k in sat_only_keys for k in f4_key_series], index=f4_check.index)
        assert f4_check.loc[is_sat_only, "rooftop_pv_mw"].isna().all()
        assert set(f4_check.loc[is_sat_only, "pv_quality_flag"].astype(str).unique()).issubset(
            {"MISSING", "NO_RECORD"}
        )

    f5_match = df_file5.copy()
    f5_match["_reg"] = f5_match["region_id"].astype("string")
    f4_cmp = f4_check[["_reg", "timestamp_utc", "rooftop_pv_mw", "pv_quality_flag", "pv_mean_qi", "pv_interval_count"]].copy()
    f4_cmp["timestamp_utc"] = f4_cmp["timestamp_utc"].astype(f5_match["timestamp_utc"].dtype)
    joined_5_4 = f5_match.merge(
        f4_cmp, on=["_reg", "timestamp_utc"], how="inner", suffixes=("_f5", "_f4"), validate="one_to_one"
    )
    assert len(joined_5_4) == len(df_file4)
    for col in ["rooftop_pv_mw", "pv_quality_flag", "pv_mean_qi", "pv_interval_count"]:
        series_equal_with_nan(joined_5_4[f"{col}_f5"], joined_5_4[f"{col}_f4"], f"File5_vs_File4.{col}")

    checks["zero_satellite_and_daily_priority"] = {
        "status": "PASS",
        "observed_valid_qis": sorted(observed_valid_qis),
        "actual_file4_mean_qis": sorted(actual_mean_qis),
        "satellite_only_hours_verified_nan": len(sat_only_keys),
        "matched_file5_file4_rows": int(len(joined_5_4)),
        "daily_interval_hours_count": int((df_file4["daily_count"] > 0).sum()),
        "measurement_interval_hours_count": int((df_file4["measurement_count"] > 0).sum()),
    }
    print(
        f"[PASS 5/7] 零 SATELLITE 混入且 DAILY>MEASUREMENT 重算完全吻合 "
        f"(sat_only={len(sat_only_keys)}, daily_hours={(df_file4['daily_count'] > 0).sum():,})。"
    )

    # --------------------------------------------------
    # 6. 5 態 pv_quality_flag 互斥與邊界規則驗證
    # --------------------------------------------------
    for label, df_chk in [("File4", df_file4), ("File5", df_file5)]:
        no_or_miss = df_chk["pv_quality_flag"].astype(str).isin(["NO_RECORD", "MISSING"])
        assert df_chk.loc[no_or_miss, "rooftop_pv_mw"].isna().all(), f"{label} NO_RECORD/MISSING 含非 NaN PV"
        assert df_chk.loc[no_or_miss, "pv_mean_qi"].isna().all(), f"{label} NO_RECORD/MISSING 含非 NaN QI"
        assert (df_chk.loc[no_or_miss, "pv_interval_count"] == 0).all(), f"{label} NO_RECORD/MISSING count != 0"
        if label == "File5":
            assert df_chk.loc[no_or_miss, "gross_load_mw"].isna().all()

        is_partial = df_chk["pv_quality_flag"].astype(str) == "PARTIAL"
        assert ((df_chk["pv_interval_count"] == 1) == is_partial).all()

    is_ok = merged_f4["pv_quality_flag"].astype(str) == "OK"
    assert ((merged_f4.loc[is_ok, "pv_interval_count"] == 2) & (merged_f4.loc[is_ok, "recomp_qi_min"] == 1.0)).all()
    is_deg = merged_f4["pv_quality_flag"].astype(str) == "DEGRADED_QI"
    assert ((merged_f4.loc[is_deg, "pv_interval_count"] == 2) & (merged_f4.loc[is_deg, "recomp_qi_min"] < 1.0)).all()

    for reg, rmeta in pv_manifest["actual_range_by_region"].items():
        first_hr = pd.Timestamp(rmeta["earliest_actual_hour_utc"])
        sub4 = f4_check.loc[f4_check["_reg"] == reg]
        before = sub4["timestamp_utc"] < first_hr
        assert ((sub4["pv_quality_flag"].astype(str) == "NO_RECORD") == before).all()

    grid_start_utc = df_file4["timestamp_utc"].min()
    before_grid = df_file5["timestamp_utc"] < grid_start_utc
    assert (df_file5.loc[before_grid, "pv_quality_flag"].astype(str) == "NO_RECORD").all()

    checks["five_state_flags"] = {
        "status": "PASS",
        "file4_flag_counts": {str(k): int(v) for k, v in df_file4["pv_quality_flag"].value_counts().items()},
        "file5_flag_counts": {str(k): int(v) for k, v in df_file5["pv_quality_flag"].value_counts().items()},
    }
    print("[PASS 6/7] 5 態 pv_quality_flag 互斥與邊界檢核全數通過。")

    # --------------------------------------------------
    # 7. SQLite 28 張年表結構、索引與全表對帳
    # --------------------------------------------------
    expected_tables = [f"nem_{y}" for y in range(1999, 2027)]
    f5_cols = list(df_file5.columns)

    conn = sqlite3.connect(str(SQLITE_PATH))
    try:
        tables = sorted(
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'nem_%';"
            ).fetchall()
        )
        assert tables == expected_tables, f"SQLite 表清單不符：{tables}"

        sql_frames: list[pd.DataFrame] = []
        per_table_rows: dict[str, int] = {}
        f5_year_counts = df_file5["timestamp_utc"].dt.year.value_counts().to_dict()

        for tbl in expected_tables:
            yr = int(tbl.split("_")[1])
            tinfo = conn.execute(f"PRAGMA table_info({tbl});").fetchall()
            tbl_cols = [row[1] for row in tinfo]
            assert tbl_cols == f5_cols, f"{tbl} 欄位順序不符：{tbl_cols}"

            idx_list = conn.execute(f"PRAGMA index_list({tbl});").fetchall()
            idx_names = {row[1] for row in idx_list}
            assert any(name.startswith("sqlite_autoindex_") for name in idx_names), f"{tbl} 缺少主鍵索引"
            assert f"idx_{tbl}_region_local_date" in idx_names, f"{tbl} 缺少 region_local_date 索引"

            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0])
            assert cnt == int(f5_year_counts[yr]), f"{tbl} 筆數不符：{cnt} != {f5_year_counts[yr]}"
            per_table_rows[tbl] = cnt

            sql_frames.append(pd.read_sql_query(f"SELECT * FROM {tbl};", conn))
    finally:
        conn.close()

    assert sum(per_table_rows.values()) == 1_160_542
    df_sql_all = pd.concat(sql_frames, ignore_index=True)
    df_sql_all = df_sql_all.sort_values(["region_id", "timestamp_utc"]).reset_index(drop=True)

    df_f5_cmp = df_file5.copy()
    df_f5_cmp["_reg_str"] = df_f5_cmp["region_id"].astype(str)
    df_f5_cmp["timestamp_utc"] = df_f5_cmp["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    df_f5_cmp = df_f5_cmp.sort_values(["_reg_str", "timestamp_utc"]).reset_index(drop=True)

    for col in f5_cols:
        series_equal_with_nan(df_sql_all[col], df_f5_cmp[col], f"SQLite.{col}")

    checks["sqlite_28_tables"] = {
        "status": "PASS",
        "table_count": len(expected_tables),
        "total_rows": sum(per_table_rows.values()),
        "columns_match_file5": True,
        "full_values_match_file5": True,
    }
    print("[PASS 7/7] SQLite 28 張年表欄位、主鍵索引與全部 1,160,542 列數值 100% 吻合 File 5。")

    # --------------------------------------------------
    # 寫出暫時交棒指標 JSON (pv_v220_handoff.json，收尾階段清除)
    # --------------------------------------------------
    def parquet_entry(file_idx: int, role: str, path: Path) -> dict:
        meta = pq.read_metadata(path)
        schema = pq.read_schema(path)
        b = int(path.stat().st_size)
        return {
            "file_index": file_idx,
            "role": role,
            "path": path.relative_to(PROJECT_ROOT).as_posix(),
            "rows": int(meta.num_rows),
            "columns": [name for name in schema.names],
            "column_count": int(len(schema.names)),
            "bytes": b,
            "size_mb": round(b / (1024 * 1024), 4),
            "sha256": compute_sha256(path),
        }

    parquet_files = [
        parquet_entry(1, "electricity_hourly_main", FILE1_PATH),
        parquet_entry(2, "electricity_hourly_full_qc", FILE2_PATH),
        parquet_entry(3, "rooftop_pv_raw_unfiltered", file3_path),
        parquet_entry(4, "rooftop_pv_hourly_daily_priority_actual", file4_path),
        parquet_entry(5, "electricity_plus_rooftop_pv_hybrid", FILE5_PATH),
    ]

    file4_by_region = {
        reg: {str(k): int(v) for k, v in sub["pv_quality_flag"].value_counts().items()}
        for reg, sub in df_file4.groupby("region_id", observed=True, sort=True)
    }

    df_f5_stats = df_file5.copy()
    df_f5_stats["utc_year"] = df_f5_stats["timestamp_utc"].dt.year.astype(int)
    df_f5_stats["reg_str"] = df_f5_stats["region_id"].astype(str)
    df_f5_stats["flag_str"] = df_f5_stats["pv_quality_flag"].astype(str)

    file5_by_year_region_flag: dict[str, dict[str, dict[str, int]]] = {}
    for (yr, reg, flag), cnt in (
        df_f5_stats.groupby(["utc_year", "reg_str", "flag_str"]).size().items()
    ):
        file5_by_year_region_flag.setdefault(str(yr), {}).setdefault(reg, {})[flag] = int(cnt)

    def summarize_energy(sub: pd.DataFrame) -> dict:
        pv_mask = sub["rooftop_pv_mw"].notna() & sub["load_mw"].notna()
        hours = int(len(sub))
        pv_hours = int(pv_mask.sum())
        load_gwh = float(sub["load_mw"].sum(skipna=True) / 1000.0)
        mean_load_mw = float(sub["load_mw"].mean(skipna=True)) if sub["load_mw"].notna().any() else None

        if pv_hours > 0:
            load_gwh_pv = float(sub.loc[pv_mask, "load_mw"].sum() / 1000.0)
            pv_gwh = float(sub.loc[pv_mask, "rooftop_pv_mw"].sum() / 1000.0)
            gross_gwh = float(sub.loc[pv_mask, "gross_load_mw"].sum() / 1000.0)
            mean_pv_mw = float(sub.loc[pv_mask, "rooftop_pv_mw"].mean())
            mean_gross_mw = float(sub.loc[pv_mask, "gross_load_mw"].mean())
            pv_share = float(pv_gwh / gross_gwh * 100.0) if gross_gwh > 0 else None
        else:
            load_gwh_pv = pv_gwh = gross_gwh = mean_pv_mw = mean_gross_mw = pv_share = None

        return {
            "hours": hours,
            "pv_hours": pv_hours,
            "load_gwh": round(load_gwh, 4),
            "load_gwh_pv_hours": round(load_gwh_pv, 4) if load_gwh_pv is not None else None,
            "rooftop_pv_gwh": round(pv_gwh, 4) if pv_gwh is not None else None,
            "gross_load_gwh": round(gross_gwh, 4) if gross_gwh is not None else None,
            "mean_load_mw": round(mean_load_mw, 4) if mean_load_mw is not None else None,
            "mean_rooftop_pv_mw": round(mean_pv_mw, 4) if mean_pv_mw is not None else None,
            "mean_gross_load_mw": round(mean_gross_mw, 4) if mean_gross_mw is not None else None,
            "pv_share_of_gross_pct": round(pv_share, 4) if pv_share is not None else None,
        }

    annual_energy_summary: dict[str, dict[str, dict]] = {}
    for yr, yr_sub in df_f5_stats.groupby("utc_year", sort=True):
        yr_dict: dict[str, dict] = {}
        for reg in MAIN_REGIONS:
            reg_sub = yr_sub.loc[yr_sub["reg_str"] == reg]
            if not reg_sub.empty:
                yr_dict[reg] = summarize_energy(reg_sub)
        yr_dict["NEM"] = summarize_energy(yr_sub)
        annual_energy_summary[str(yr)] = yr_dict

    sqlite_bytes = int(SQLITE_PATH.stat().st_size)
    handoff = {
        "handoff_id": "pv_v220",
        "pipeline_version": PIPELINE_VERSION,
        "cleaning_policy": pv_manifest.get("cleaning_policy"),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "start_year": start_year,
        "end_year": end_year,
        "nem_cutoff_timestamp_utc": pv_manifest["alignment"]["cutoff_utc"],
        "parquet_files": parquet_files,
        "sqlite": {
            "path": SQLITE_PATH.relative_to(PROJECT_ROOT).as_posix(),
            "bytes": sqlite_bytes,
            "size_mb": round(sqlite_bytes / (1024 * 1024), 4),
            "table_count": len(expected_tables),
            "per_table_rows": per_table_rows,
            "columns": f5_cols,
        },
        "rooftop_pv_raw": {
            "manifest_path": PV_MANIFEST_PATH.relative_to(PROJECT_ROOT).as_posix(),
            "manifest_sha256": compute_sha256(PV_MANIFEST_PATH),
            "bundle_sha256": recomputed_bundle,
            "file_counts": pv_manifest["source_counts"],
            "earliest_raw_month": pv_manifest["earliest_raw_month"],
            "type_eras": pv_manifest["type_eras"],
        },
        "pv_actual_range_by_region": pv_manifest["actual_range_by_region"],
        "daily_vs_measurement_overlap": overlap_analysis,
        "pv_quality_flag_counts": {
            "file4_by_region": file4_by_region,
            "file5_totals": checks["five_state_flags"]["file5_flag_counts"],
            "file5_by_year_region_flag": file5_by_year_region_flag,
        },
        "annual_energy_summary": annual_energy_summary,
        "verification": checks,
        "protected_files_sha256": actual_protected,
    }

    tmp_handoff = HANDOFF_PATH.with_suffix(".json.tmp")
    tmp_handoff.write_text(
        json.dumps(handoff, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    tmp_handoff.replace(HANDOFF_PATH)

    elapsed = time.perf_counter() - t0
    print("=" * 72)
    print(f"全部 7 項自動化對帳通過！暫存摘要已寫入：{HANDOFF_PATH.name} ({elapsed:.2f}s)")
    print("=" * 72)
    return checks


if __name__ == "__main__":
    verify_all()
