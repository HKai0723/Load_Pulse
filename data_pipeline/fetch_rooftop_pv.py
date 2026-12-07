"""完整擷取澳洲 AEMO NEM 屋頂太陽能 (ROOFTOP_PV/ACTUAL) 全歷史原始檔案並產出原始清單。

流程與規範：
1. 讀取既定電力完整稽核表 AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet 的 max(timestamp_utc)
   作為 2026 太陽能對齊截止點（cutoff_utc 與對應 NEM 時間 cutoff_end_nem）。
2. 自 2015-01 至 2026-12 動態探勘 AEMO MMSDM 歷史月檔庫，自動相容
   PUBLIC_DVD_ROOFTOP_PV_ACTUAL_*.zip 與 PUBLIC_ARCHIVE#ROOFTOP_PV_ACTUAL#*.zip，
   嚴格排除 FORECAST，並將壓縮檔內原始 CSV 位元組原封不動存於
   data/raw/Australia_AEMO_Rooftop_PV/MMSDM/。
3. 若最新 MMSDM 月檔尚未涵蓋至 cutoff_end_nem + 12 小時緩衝，則由
   https://nemweb.com.au/Reports/ARCHIVE/ROOFTOP_PV/ACTUAL/ 滾動週檔銜接補齊，
   原封不動展開內層 CSV 存於 ARCHIVE_WEEKLY/{MEASUREMENT,SATELLITE}/。
4. 產生 data/raw/Australia_AEMO_Rooftop_PV/raw_manifest.json。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import re
import shutil
import time
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urljoin

import pandas as pd
import pyarrow.parquet as pq
import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = PROJECT_ROOT / "data" / "raw" / "Australia_AEMO_Rooftop_PV"
FULL_QC_PATH = (
    PROJECT_ROOT / "data" / "processed" / "AU_AEMO_NEM_hourly_1999_2026_full_qc.parquet"
)

SCAN_START = (2015, 1)
SCAN_END = (2026, 12)
BUFFER = timedelta(hours=12)

ARCHIVE_URL = "https://nemweb.com.au/Reports/ARCHIVE/ROOFTOP_PV/ACTUAL/"
MMSDM_YEAR_TMPL = (
    "https://nemweb.com.au/Data_Archive/Wholesale_Electricity/MMSDM/{yyyy}/"
)
MMSDM_DATA_TMPL = (
    "https://nemweb.com.au/Data_Archive/Wholesale_Electricity/MMSDM/"
    "{yyyy}/MMSDM_{yyyy}_{mm:02d}/MMSDM_Historical_Data_SQLLoader/DATA/"
)

MAIN_REGIONS = ("NSW1", "QLD1", "SA1", "TAS1", "VIC1")
EXPECTED_I_COLUMNS = {
    "INTERVAL_DATETIME",
    "REGIONID",
    "POWER",
    "QI",
    "TYPE",
    "LASTCHANGED",
}

HEADERS = {
    "Accept": "application/zip,text/csv,text/html,*/*",
}


def compute_sha256_bytes(data: bytes) -> str:
    """計算位元組內容之 SHA-256 十六進位雜湊值。"""
    return hashlib.sha256(data).hexdigest()


def write_bytes_atomic(dest: Path, content: bytes) -> None:
    """以暫存檔原子替換寫入位元組，確保不留半截檔案且不改動行尾編碼。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".tmp")
    tmp_path.write_bytes(content)
    tmp_path.replace(dest)


def get_with_retry(
    session: requests.Session,
    url: str,
    timeout: int = 120,
    max_retries: int = 4,
) -> requests.Response | None:
    """具備退避重試之 HTTP GET；遇 404 回傳 None，請求間加入友善延遲。"""
    backoff_seconds = [5, 15, 30, 60]
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            time.sleep(random.uniform(0.3, 0.8))
            resp = session.get(url, timeout=timeout)
            if resp.status_code == 404:
                return None
            if resp.status_code in {429, 500, 502, 503, 504}:
                if attempt < max_retries:
                    wait = backoff_seconds[attempt] + random.uniform(0.3, 1.5)
                    print(
                        f"   [HTTP {resp.status_code}] 等待 {wait:.1f}s 後第 {attempt + 1} 次重試: {url}"
                    )
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
            resp.raise_for_status()
            return resp
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            last_exc = exc
            if attempt < max_retries:
                wait = backoff_seconds[attempt] + random.uniform(0.3, 1.5)
                print(
                    f"   [連線異常] 等待 {wait:.1f}s 後第 {attempt + 1} 次重試: {exc}"
                )
                time.sleep(wait)
            else:
                raise RuntimeError(f"HTTP GET 重試耗盡失敗：{url}") from exc

    if last_exc is not None:
        raise last_exc
    return None


def read_electricity_cutoff() -> tuple[pd.Timestamp, datetime]:
    """讀取既有電力完整稽核表的精確 UTC 截止時間與對應 NEM 區間結束時間。"""
    if not FULL_QC_PATH.exists():
        raise FileNotFoundError(f"找不到既定電力完整稽核表：{FULL_QC_PATH}")

    tbl = pq.read_table(FULL_QC_PATH, columns=["timestamp_utc"])
    ts_series = tbl.column("timestamp_utc").to_pandas()
    cutoff_ts = pd.Timestamp(ts_series.max())
    if cutoff_ts.tzinfo is None:
        cutoff_ts = cutoff_ts.tz_localize("UTC")
    else:
        cutoff_ts = cutoff_ts.tz_convert("UTC")

    # 最後一小時桶（例如 13:00 UTC）包含至該小時結束（+1h -> 14:00 UTC = 00:00 NEM）
    cutoff_end_nem = (cutoff_ts + pd.Timedelta(hours=11)).tz_localize(None).to_pydatetime()
    return cutoff_ts, cutoff_end_nem


def inspect_mms_csv_bytes(
    csv_bytes: bytes,
    region_meas_max: dict[str, datetime],
) -> dict:
    """無損解析單一 MMS CSV 位元組流並統計筆數、欄位順序與起訖時間。"""
    text = csv_bytes.decode("utf-8-sig", errors="strict")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    reader = csv.reader(lines)

    i_header: list[str] | None = None
    col_idx: dict[str, int] = {}
    d_rows = 0
    dt_min: str | None = None
    dt_max: str | None = None
    type_counts: Counter[str] = Counter()
    region_counts: Counter[str] = Counter()

    for row in reader:
        if not row:
            continue
        rec_type = row[0].strip()
        if rec_type == "I":
            i_header = [c.strip() for c in row[4:]]
            if set(i_header) != EXPECTED_I_COLUMNS:
                raise ValueError(f"I 列欄位不符規範：{i_header}")
            col_idx = {name: idx + 4 for idx, name in enumerate(i_header)}
        elif rec_type == "D":
            if not col_idx:
                raise ValueError("在出現 I 列之前遭遇 D 列")
            d_rows += 1
            dt_str = row[col_idx["INTERVAL_DATETIME"]].strip()
            reg = row[col_idx["REGIONID"]].strip()
            pv_type = row[col_idx["TYPE"]].strip()

            if dt_min is None or dt_str < dt_min:
                dt_min = dt_str
            if dt_max is None or dt_str > dt_max:
                dt_max = dt_str
            type_counts[pv_type] += 1
            region_counts[reg] += 1

            if pv_type == "MEASUREMENT" and reg in MAIN_REGIONS:
                dt_val = datetime.strptime(dt_str, "%Y/%m/%d %H:%M:%S")
                prev = region_meas_max.get(reg)
                if prev is None or dt_val > prev:
                    region_meas_max[reg] = dt_val

    if i_header is None:
        raise ValueError("CSV 缺少 I 表頭列")

    return {
        "d_rows": d_rows,
        "i_header": i_header,
        "interval_datetime_min": dt_min,
        "interval_datetime_max": dt_max,
        "type_counts": dict(sorted(type_counts.items())),
        "region_counts": dict(sorted(region_counts.items())),
    }


def iter_scan_months() -> list[tuple[int, int]]:
    """產生掃描區間內所有 (yyyy, mm) 組合。"""
    months: list[tuple[int, int]] = []
    y, m = SCAN_START
    while (y, m) <= SCAN_END:
        months.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


def list_year_months(session: requests.Session, yyyy: int) -> set[str]:
    """列出 MMSDM 單一年份目錄下的可用 YYYYMM 月份資料夾。"""
    url = MMSDM_YEAR_TMPL.format(yyyy=yyyy)
    resp = get_with_retry(session, url)
    if resp is None:
        return set()
    hrefs = re.findall(r'HREF="([^"]+)"', resp.text, flags=re.IGNORECASE)
    available: set[str] = set()
    for href in hrefs:
        m = re.search(rf"MMSDM_{yyyy}_(\d{{2}})/?$", href, flags=re.IGNORECASE)
        if m:
            available.add(f"{yyyy}{m.group(1)}")
    return available


def detect_pattern(unquoted_name_upper: str) -> str:
    """識別 AEMO MMSDM 檔案命名格式。"""
    if "PUBLIC_ARCHIVE#" in unquoted_name_upper:
        return "PUBLIC_ARCHIVE#"
    if "PUBLIC_DVD" in unquoted_name_upper:
        return "PUBLIC_DVD"
    return "OTHER"


def fetch_all() -> dict:
    """執行 MMSDM 全歷史探勘下載與 ARCHIVE 滾動週檔銜接，並寫出 raw_manifest.json。"""
    cutoff_utc, cutoff_end_nem = read_electricity_cutoff()
    print("=" * 72)
    print("LoadPulse AEMO 屋頂太陽能 (ROOFTOP_PV/ACTUAL) 全歷史原始檔擷取")
    print(f"電力對齊終點 UTC：{cutoff_utc.isoformat()} | NEM 區間結束：{cutoff_end_nem:%Y-%m-%d %H:%M:%S}")
    print("=" * 72)

    if RAW_DIR.exists():
        print(f"[INIT] 清除既有原始目錄以從頭重抓：{RAW_DIR}")
        shutil.rmtree(RAW_DIR)

    mmsdm_dir = RAW_DIR / "MMSDM"
    weekly_meas_dir = RAW_DIR / "ARCHIVE_WEEKLY" / "MEASUREMENT"
    weekly_sat_dir = RAW_DIR / "ARCHIVE_WEEKLY" / "SATELLITE"
    mmsdm_dir.mkdir(parents=True, exist_ok=True)
    weekly_meas_dir.mkdir(parents=True, exist_ok=True)
    weekly_sat_dir.mkdir(parents=True, exist_ok=True)

    scan_months = iter_scan_months()
    files_manifest: dict[str, dict] = {}
    mmsdm_probe_records: list[dict] = []
    region_meas_max: dict[str, datetime] = {}

    total_bytes = 0
    total_d_rows = 0
    mmsdm_file_count = 0
    weekly_file_count = 0
    patterns_seen: set[str] = set()
    last_mmsdm_max: datetime | None = None

    with requests.Session() as session:
        session.headers.update(HEADERS)

        # 1. 掃描各年份索引頁
        year_available_months: dict[int, set[str]] = {}
        for yyyy in range(SCAN_START[0], SCAN_END[0] + 1):
            year_available_months[yyyy] = list_year_months(session, yyyy)
            print(f"[PROBE-YEAR] {yyyy}: 發現 {len(year_available_months[yyyy])} 個月份目錄")

        # 2. 逐月探勘與下載 MMSDM ROOFTOP_PV_ACTUAL
        for yyyy, mm in scan_months:
            ym = f"{yyyy:04d}{mm:02d}"
            if ym not in year_available_months.get(yyyy, set()):
                mmsdm_probe_records.append(
                    {
                        "ym": ym,
                        "month_dir_exists": False,
                        "matched_files": [],
                        "pattern": None,
                    }
                )
                continue

            data_dir_url = MMSDM_DATA_TMPL.format(yyyy=yyyy, mm=mm)
            dir_resp = get_with_retry(session, data_dir_url)
            if dir_resp is None:
                mmsdm_probe_records.append(
                    {
                        "ym": ym,
                        "month_dir_exists": False,
                        "matched_files": [],
                        "pattern": None,
                    }
                )
                continue

            hrefs = re.findall(r'HREF="([^"]+)"', dir_resp.text, flags=re.IGNORECASE)
            matched_items: list[tuple[str, str]] = []
            for href in hrefs:
                unq_name = Path(unquote(href)).name
                upper_name = unq_name.upper()
                if (
                    "ROOFTOP_PV_ACTUAL" in upper_name
                    and "FORECAST" not in upper_name
                    and upper_name.endswith(".ZIP")
                ):
                    matched_items.append((unq_name, href))

            matched_items.sort(key=lambda x: x[0])
            month_patterns = sorted({detect_pattern(n.upper()) for n, _ in matched_items})
            patterns_seen.update(month_patterns)

            mmsdm_probe_records.append(
                {
                    "ym": ym,
                    "month_dir_exists": True,
                    "matched_files": [n for n, _ in matched_items],
                    "pattern": month_patterns[0] if len(month_patterns) == 1 else (
                        ",".join(month_patterns) if month_patterns else None
                    ),
                }
            )

            if not matched_items:
                continue

            for part_idx, (unq_name, href) in enumerate(matched_items, start=1):
                file_url = urljoin(data_dir_url, href)
                zip_resp = get_with_retry(session, file_url)
                if zip_resp is None:
                    raise RuntimeError(f"MMSDM 清單中存在但下載 404：{file_url}")

                zip_bytes = zip_resp.content
                zip_sha256 = compute_sha256_bytes(zip_bytes)
                zip_size = len(zip_bytes)

                with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                    csv_members = [
                        info
                        for info in zf.infolist()
                        if not info.is_dir() and info.filename.lower().endswith(".csv")
                    ]
                    if len(csv_members) != 1:
                        raise RuntimeError(
                            f"{unq_name} 內 CSV 檔數量異常 ({len(csv_members)})"
                        )
                    member_info = csv_members[0]
                    csv_bytes = zf.read(member_info)

                if part_idx == 1:
                    out_name = f"AU_AEMO_ROOFTOP_PV_RAW_{ym}.csv"
                else:
                    out_name = f"AU_AEMO_ROOFTOP_PV_RAW_{ym}_FILE{part_idx:02d}.csv"

                rel_key = f"MMSDM/{out_name}"
                out_path = RAW_DIR / rel_key
                write_bytes_atomic(out_path, csv_bytes)

                stats = inspect_mms_csv_bytes(csv_bytes, region_meas_max)
                csv_sha256 = compute_sha256_bytes(csv_bytes)
                csv_size = len(csv_bytes)

                if stats["interval_datetime_max"]:
                    dt_max_obj = datetime.strptime(
                        stats["interval_datetime_max"], "%Y/%m/%d %H:%M:%S"
                    )
                    if last_mmsdm_max is None or dt_max_obj > last_mmsdm_max:
                        last_mmsdm_max = dt_max_obj

                files_manifest[rel_key] = {
                    "kind": "MMSDM",
                    "ym": ym,
                    "source_url": file_url,
                    "source_zip_name": unq_name,
                    "source_zip_sha256": zip_sha256,
                    "source_zip_bytes": zip_size,
                    "source_member_name": member_info.filename,
                    "bytes": csv_size,
                    "sha256": csv_sha256,
                    **stats,
                    "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
                }

                mmsdm_file_count += 1
                total_bytes += csv_size
                total_d_rows += stats["d_rows"]

                print(
                    f"[MMSDM] {ym} -> {out_name} | D={stats['d_rows']:,} | "
                    f"{stats['interval_datetime_min']}..{stats['interval_datetime_max']} | "
                    f"types={list(stats['type_counts'].keys())}"
                )

        # 檢查最早與最晚可用月份之間是否存在缺漏月
        available_yms = [
            rec["ym"] for rec in mmsdm_probe_records if rec["matched_files"]
        ]
        if not available_yms:
            raise RuntimeError("MMSDM 掃描未發現任何 ROOFTOP_PV_ACTUAL 檔案")
        earliest_ym = available_yms[0]
        latest_ym = available_yms[-1]
        mmsdm_gaps: list[str] = []
        for rec in mmsdm_probe_records:
            if earliest_ym <= rec["ym"] <= latest_ym and not rec["matched_files"]:
                mmsdm_gaps.append(rec["ym"])
                print(f"[WARN] MMSDM 區間內發現空缺月份：{rec['ym']}")

        # 3. 滾動週檔銜接補齊至 cutoff_end_nem + BUFFER
        assert last_mmsdm_max is not None
        archive_probe_info: dict = {
            "url": ARCHIVE_URL,
            "needed": False,
            "last_mmsdm_interval_max_nem": last_mmsdm_max.strftime("%Y/%m/%d %H:%M:%S"),
            "listed_zip_count": 0,
            "earliest_file_date": None,
            "latest_file_date": None,
            "selected_weeks": [],
        }

        if last_mmsdm_max < cutoff_end_nem + BUFFER:
            archive_probe_info["needed"] = True
            print(
                f"\n[ARCHIVE] 最新 MMSDM ({last_mmsdm_max:%Y-%m-%d %H:%M}) 早於目標緩衝終點 "
                f"({cutoff_end_nem + BUFFER:%Y-%m-%d %H:%M})，改由 ARCHIVE 週檔補齊..."
            )
            arch_resp = get_with_retry(session, ARCHIVE_URL)
            if arch_resp is None:
                raise RuntimeError(f"無法讀取 ARCHIVE 目錄：{ARCHIVE_URL}")

            hrefs = re.findall(r'HREF="([^"]+\.zip)"', arch_resp.text, flags=re.IGNORECASE)
            parsed_weeks: list[dict] = []
            for href in hrefs:
                zip_name = Path(unquote(href)).name
                m = re.match(
                    r"^PUBLIC_ROOFTOP_PV_ACTUAL_(MEASUREMENT|SATELLITE)_(\d{8})\.zip$",
                    zip_name,
                    flags=re.IGNORECASE,
                )
                if not m:
                    continue
                pv_type = m.group(1).upper()
                d_str = m.group(2)
                d_dt = datetime.strptime(d_str, "%Y%m%d")
                cov_start = d_dt - timedelta(minutes=30)
                cov_end = d_dt + timedelta(days=7) - timedelta(hours=1)
                parsed_weeks.append(
                    {
                        "pv_type": pv_type,
                        "date_str": d_str,
                        "zip_name": zip_name,
                        "url": urljoin(ARCHIVE_URL, href),
                        "cov_start": cov_start,
                        "cov_end": cov_end,
                    }
                )

            all_dates = sorted({item["date_str"] for item in parsed_weeks})
            archive_probe_info["listed_zip_count"] = len(parsed_weeks)
            archive_probe_info["earliest_file_date"] = all_dates[0] if all_dates else None
            archive_probe_info["latest_file_date"] = all_dates[-1] if all_dates else None

            selected = [
                item
                for item in parsed_weeks
                if item["cov_start"] <= cutoff_end_nem + BUFFER
                and item["cov_end"] >= last_mmsdm_max - BUFFER
            ]
            selected.sort(key=lambda x: (x["pv_type"], x["date_str"]))
            archive_probe_info["selected_weeks"] = [
                {
                    "type": item["pv_type"],
                    "date": item["date_str"],
                    "zip_name": item["zip_name"],
                    "coverage_start_nem": item["cov_start"].strftime("%Y/%m/%d %H:%M:%S"),
                    "coverage_end_nem": item["cov_end"].strftime("%Y/%m/%d %H:%M:%S"),
                }
                for item in selected
            ]

            for item in selected:
                print(f"[ARCHIVE-DOWN] {item['zip_name']} ...")
                w_resp = get_with_retry(session, item["url"])
                if w_resp is None:
                    raise RuntimeError(f"週檔下載 404：{item['url']}")

                parent_bytes = w_resp.content
                parent_sha256 = compute_sha256_bytes(parent_bytes)
                parent_size = len(parent_bytes)
                pv_type = item["pv_type"]

                with zipfile.ZipFile(io.BytesIO(parent_bytes)) as outer_zf:
                    inner_infos = sorted(
                        [i for i in outer_zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".zip")],
                        key=lambda i: i.filename,
                    )
                    for inner_info in inner_infos:
                        inner_name = Path(inner_info.filename).name
                        ts_match = re.search(r"_(\d{12})\d{2}_\d+\.zip$", inner_name, flags=re.IGNORECASE)
                        if not ts_match:
                            raise RuntimeError(f"無法自內層週檔名解析時間戳：{inner_name}")
                        ts12 = ts_match.group(1)

                        inner_zip_bytes = outer_zf.read(inner_info)
                        with zipfile.ZipFile(io.BytesIO(inner_zip_bytes)) as inner_zf:
                            csv_members = [
                                ci
                                for ci in inner_zf.infolist()
                                if not ci.is_dir() and ci.filename.lower().endswith(".csv")
                            ]
                            if len(csv_members) != 1:
                                raise RuntimeError(
                                    f"內層週檔 CSV 數異常 ({len(csv_members)}): {inner_name}"
                                )
                            csv_info = csv_members[0]
                            csv_bytes = inner_zf.read(csv_info)

                        out_name = f"AU_AEMO_ROOFTOP_PV_RAW_{pv_type}_{ts12}.csv"
                        rel_key = f"ARCHIVE_WEEKLY/{pv_type}/{out_name}"
                        write_bytes_atomic(RAW_DIR / rel_key, csv_bytes)

                        stats = inspect_mms_csv_bytes(csv_bytes, region_meas_max)
                        csv_sha256 = compute_sha256_bytes(csv_bytes)
                        csv_size = len(csv_bytes)

                        files_manifest[rel_key] = {
                            "kind": "ARCHIVE_WEEKLY",
                            "pv_type_archive": pv_type,
                            "week_date": item["date_str"],
                            "source_url": item["url"],
                            "parent_zip_name": item["zip_name"],
                            "parent_zip_url": item["url"],
                            "parent_zip_sha256": parent_sha256,
                            "parent_zip_bytes": parent_size,
                            "source_member_name": f"{inner_name}/{csv_info.filename}",
                            "bytes": csv_size,
                            "sha256": csv_sha256,
                            **stats,
                            "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
                        }

                        weekly_file_count += 1
                        total_bytes += csv_size
                        total_d_rows += stats["d_rows"]

                print(f"   -> 完成展開 {item['zip_name']} ({len(inner_infos)} 份內層 CSV)")

        # 4. 驗證五州 MEASUREMENT 皆已覆蓋至電力截止時間點
        missing_coverage: list[str] = []
        for reg in MAIN_REGIONS:
            reg_max = region_meas_max.get(reg)
            if reg_max is None or reg_max < cutoff_end_nem:
                missing_coverage.append(
                    f"{reg} (max={reg_max.strftime('%Y/%m/%d %H:%M:%S') if reg_max else 'NONE'})"
                )
        if missing_coverage:
            raise RuntimeError(
                f"五州 MEASUREMENT 覆蓋未達 cutoff_end_nem ({cutoff_end_nem:%Y/%m/%d %H:%M:%S})："
                + ", ".join(missing_coverage)
            )

        ordered_files = dict(sorted(files_manifest.items(), key=lambda kv: kv[0]))
        raw_manifest = {
            "source_id": "AEMO_NEM_ROOFTOP_PV_ACTUAL",
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "alignment": {
                "cutoff_timestamp_utc": cutoff_utc.isoformat(),
                "cutoff_end_nem": cutoff_end_nem.strftime("%Y/%m/%d %H:%M:%S"),
                "buffer_hours": int(BUFFER.total_seconds() // 3600),
            },
            "mmsdm_probe": {
                "scan_range": {
                    "start_ym": f"{SCAN_START[0]:04d}{SCAN_START[1]:02d}",
                    "end_ym": f"{SCAN_END[0]:04d}{SCAN_END[1]:02d}",
                },
                "months_scanned": len(mmsdm_probe_records),
                "months_with_files": len(available_yms),
                "earliest_month": earliest_ym,
                "latest_month": latest_ym,
                "patterns_seen": sorted(patterns_seen),
                "gaps": mmsdm_gaps,
                "months": mmsdm_probe_records,
            },
            "archive_probe": archive_probe_info,
            "summary": {
                "mmsdm_files": mmsdm_file_count,
                "archive_weekly_files": weekly_file_count,
                "total_files": len(ordered_files),
                "total_bytes": total_bytes,
                "total_d_rows": total_d_rows,
                "measurement_max_nem_by_region": {
                    reg: region_meas_max[reg].strftime("%Y/%m/%d %H:%M:%S")
                    for reg in MAIN_REGIONS
                },
            },
            "files": ordered_files,
        }

        manifest_path = RAW_DIR / "raw_manifest.json"
        write_bytes_atomic(
            manifest_path,
            json.dumps(raw_manifest, indent=2, ensure_ascii=False).encode("utf-8"),
        )

        print("\n" + "=" * 72)
        print(
            f"擷取完成！MMSDM={mmsdm_file_count} 檔 | ARCHIVE_WEEKLY={weekly_file_count} 檔 | "
            f"總檔數={len(ordered_files)} | 總 D 列={total_d_rows:,}"
        )
        print(f"MMSDM 最早月份：{earliest_ym} | 最晚月份：{latest_ym} | 空缺：{mmsdm_gaps}")
        print(f"原始清單：{manifest_path}")
        print("=" * 72)
        return raw_manifest


if __name__ == "__main__":
    fetch_all()
