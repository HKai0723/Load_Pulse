"""澳洲 AEMO NEM 屋頂太陽能與總負載還原診斷圖表繪製腳本 (v2.2.0)。

輸入（唯讀 data/processed/）：
- AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet
- AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet
- AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet

輸出（reports/figures/，英文標籤以避免字型缺字）：
1. rooftop_pv_annual_growth_2016_2026.png
2. rooftop_pv_daily_vs_measurement_overlap.png
3. net_vs_gross_load_diurnal_2017_2021_2025.png
4. rooftop_pv_quality_flag_coverage_2016_2026.png
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.gridspec as gridspec
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
FIGURES_DIR = PROJECT_ROOT / "reports" / "figures"

FILE3_RAW = PROCESSED_DIR / "AU_AEMO_NEM_rooftop_pv_raw_2016_2026.parquet"
FILE4_HOURLY = PROCESSED_DIR / "AU_AEMO_NEM_rooftop_pv_hourly_2016_2026.parquet"
FILE5_WITH_PV = PROCESSED_DIR / "AU_AEMO_NEM_hourly_1999_2026_with_pv.parquet"

MAIN_REGIONS = ["NSW1", "QLD1", "VIC1", "SA1", "TAS1"]
REGION_COLORS = {
    "NSW1": "#dc2626",
    "QLD1": "#f97316",
    "VIC1": "#ca8a04",
    "SA1": "#16a34a",
    "TAS1": "#2563eb",
}
REGION_NAMES = {
    "NSW1": "NSW1 (Sydney)",
    "QLD1": "QLD1 (Brisbane)",
    "VIC1": "VIC1 (Melbourne)",
    "SA1": "SA1 (Adelaide)",
    "TAS1": "TAS1 (Hobart)",
}

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linestyle": "--",
    }
)


def plot_fig1_annual_growth(df_f4: pd.DataFrame) -> Path:
    """圖 1：五大州 2016-2026 屋頂太陽能年度平均與年度尖峰出力趨勢。"""
    df = df_f4.copy()
    df["utc_year"] = df["timestamp_utc"].dt.year.astype(int)
    ann = (
        df.groupby(["utc_year", "region_id"], observed=True)
        .agg(mean_mw=("rooftop_pv_mw", "mean"), peak_mw=("rooftop_pv_mw", "max"))
        .reset_index()
    )

    fig, axes = plt.subplots(1, 2, figsize=(15.5, 6.2), sharex=True)
    years = sorted(ann["utc_year"].unique())

    for reg in MAIN_REGIONS:
        sub = ann.loc[ann["region_id"] == reg].sort_values("utc_year")
        c = REGION_COLORS[reg]
        axes[0].plot(
            sub["utc_year"], sub["mean_mw"], marker="o", linewidth=2.2, markersize=5, color=c, label=reg
        )
        axes[1].plot(
            sub["utc_year"], sub["peak_mw"], marker="s", linewidth=2.2, markersize=5, color=c, label=reg
        )

    # 2025 與 2026 年末點數值標註
    for ax, col in [(axes[0], "mean_mw"), (axes[1], "peak_mw")]:
        ax.axvline(2019.8, color="#475569", linestyle="--", linewidth=1.3, alpha=0.85)
        ax.axvspan(2015.7, 2016.3, color="#fef3c7", alpha=0.45, zorder=0)
        ax.axvspan(2025.7, 2026.3, color="#e0f2fe", alpha=0.45, zorder=0)
        ax.set_xticks(years)
        ax.set_xticklabels([str(y) for y in years], rotation=30, fontsize=9)
        ax.set_xlabel("UTC Year", fontsize=10.5, fontweight="bold")
        for reg in MAIN_REGIONS:
            sub26 = ann.loc[(ann["region_id"] == reg) & (ann["utc_year"] == 2026)]
            if not sub26.empty:
                val = float(sub26[col].iloc[0])
                offset_y = 0
                if col == "mean_mw" and reg == "VIC1":
                    offset_y = -12
                elif col == "mean_mw" and reg == "QLD1":
                    offset_y = 8
                ax.annotate(
                    f"{reg}: {val:,.0f}",
                    xy=(2026, val),
                    xytext=(2026.15, val + offset_y),
                    fontsize=8.3,
                    color=REGION_COLORS[reg],
                    va="center",
                    fontweight="bold",
                )
        ax.set_xlim(2015.65, 2027.35)

    axes[0].set_title("A. Annual Mean Rooftop PV Output (MW)", fontsize=11.5, fontweight="bold", pad=10)
    axes[0].set_ylabel("Mean Hourly Output (MW)", fontsize=10.5, fontweight="bold")
    axes[0].text(
        2019.9,
        axes[0].get_ylim()[1] * 0.90,
        "2019-10-20\nDAILY -> MEASUREMENT",
        fontsize=8.5,
        color="#334155",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#cbd5e1", alpha=0.9),
    )

    axes[1].set_title("B. Annual Peak Hourly Rooftop PV Output (MW)", fontsize=11.5, fontweight="bold", pad=10)
    axes[1].set_ylabel("Peak Hourly Output (MW)", fontsize=10.5, fontweight="bold")
    axes[1].text(
        2016.05,
        axes[1].get_ylim()[1] * 0.88,
        "2016 partial year\n(from 2016-07-31 14:00Z)",
        fontsize=8.2,
        color="#92400e",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="#fffbeb", edgecolor="#fcd34d", alpha=0.9),
    )
    axes[1].text(
        2021.3,
        axes[1].get_ylim()[1] * 0.90,
        "2026 YTD\n(through 2026-11-17 13:00Z)",
        fontsize=8.2,
        color="#075985",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="#f0f9ff", edgecolor="#7dd3fc", alpha=0.9),
    )
    axes[0].legend(loc="upper left", frameon=True, fontsize=9)

    fig.suptitle(
        "AEMO NEM Rooftop PV Multi-Year Growth (2016-2026, DAILY > MEASUREMENT, Zero SATELLITE)",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out_path = FIGURES_DIR / "rooftop_pv_annual_growth_2016_2026.png"
    fig.savefig(out_path, dpi=220)
    plt.close(fig)
    return out_path


def plot_fig2_overlap_diagnostic(df_f3: pd.DataFrame) -> Path:
    """圖 2：DAILY vs MEASUREMENT 重疊期 (2018-03 至 2019-10) 白天一致性診斷。"""
    m = df_f3.loc[df_f3["REGIONID"].isin(MAIN_REGIONS)].copy()
    m["_dt"] = pd.to_datetime(m["INTERVAL_DATETIME"], format="%Y/%m/%d %H:%M:%S")
    m["_lc"] = pd.to_datetime(m["LASTCHANGED"], format="%Y/%m/%d %H:%M:%S")
    m["_ord"] = np.arange(len(m), dtype=np.int64)
    m = m.sort_values(["_dt", "REGIONID", "TYPE", "_lc", "_ord"], kind="mergesort")
    ded = m.drop_duplicates(["_dt", "REGIONID", "TYPE"], keep="last").copy()
    ded["start_utc"] = (ded["_dt"] - pd.Timedelta(hours=10, minutes=30)).dt.tz_localize("UTC")

    d_df = ded.loc[ded["TYPE"] == "DAILY", ["REGIONID", "start_utc", "POWER"]].rename(columns={"POWER": "p_daily"})
    m_df = ded.loc[ded["TYPE"] == "MEASUREMENT", ["REGIONID", "start_utc", "POWER"]].rename(columns={"POWER": "p_meas"})
    ov = d_df.merge(m_df, on=["REGIONID", "start_utc"], how="inner")
    both = ov.loc[ov["p_daily"].notna() & ov["p_meas"].notna()].copy()
    day = both.loc[(both["p_daily"] > 0) | (both["p_meas"] > 0)].copy()
    day["diff"] = day["p_daily"] - day["p_meas"]
    day["abs_diff"] = day["diff"].abs()
    day["ym"] = (day["start_utc"] + pd.Timedelta(hours=10)).dt.strftime("%Y-%m")

    bias = float(day["diff"].mean())
    mae = float(day["abs_diff"].mean())
    rmse = float(np.sqrt((day["diff"] ** 2).mean()))
    r = float(np.corrcoef(day["p_daily"], day["p_meas"])[0, 1])

    monthly = (
        day.groupby(["ym", "REGIONID"], observed=True)
        .agg(mae=("abs_diff", "mean"), bias=("diff", "mean"))
        .reset_index()
    )
    yms = sorted(monthly["ym"].unique())
    x_idx = np.arange(len(yms))

    fig = plt.figure(figsize=(16.0, 6.8))
    gs = gridspec.GridSpec(2, 2, width_ratios=[1.05, 1.25], height_ratios=[1, 1], hspace=0.34, wspace=0.22)
    ax_sc = fig.add_subplot(gs[:, 0])
    ax_mae = fig.add_subplot(gs[0, 1])
    ax_bias = fig.add_subplot(gs[1, 1], sharex=ax_mae)

    for reg in MAIN_REGIONS:
        sub = day.loc[day["REGIONID"] == reg]
        ax_sc.scatter(
            sub["p_meas"],
            sub["p_daily"],
            s=6,
            alpha=0.28,
            color=REGION_COLORS[reg],
            label=reg,
            rasterized=True,
        )
    max_val = float(max(day["p_meas"].max(), day["p_daily"].max())) * 1.03
    ax_sc.plot([0, max_val], [0, max_val], "k--", linewidth=1.4, label="1:1 Parity")
    ax_sc.set_xlim(0, max_val)
    ax_sc.set_ylim(0, max_val)
    ax_sc.set_xlabel("MEASUREMENT 30-min Power (MW)", fontsize=10.5, fontweight="bold")
    ax_sc.set_ylabel("DAILY 30-min Power (MW)", fontsize=10.5, fontweight="bold")
    ax_sc.set_title("A. Daytime Parity Scatter (2018-03 to 2019-10)", fontsize=11.5, fontweight="bold")
    ax_sc.legend(loc="upper left", markerscale=2.5, fontsize=9, frameon=True)
    ax_sc.text(
        0.52,
        0.06,
        (
            f"Daytime pairs n = {len(day):,}\n"
            f"Pearson r = {r:.6f}\n"
            f"Bias (DAILY-MEAS) = {bias:+.2f} MW\n"
            f"MAE = {mae:.2f} MW | RMSE = {rmse:.2f} MW\n"
            f"DAILY missing = 0 vs MEAS missing = 185"
        ),
        transform=ax_sc.transAxes,
        fontsize=8.8,
        bbox=dict(boxstyle="round,pad=0.35", facecolor="white", edgecolor="#94a3b8", alpha=0.95),
    )

    for reg in MAIN_REGIONS:
        sub_m = monthly.loc[monthly["REGIONID"] == reg].set_index("ym").reindex(yms)
        ax_mae.plot(x_idx, sub_m["mae"], marker="o", markersize=3.5, linewidth=1.8, color=REGION_COLORS[reg], label=reg)
        ax_bias.plot(x_idx, sub_m["bias"], marker="o", markersize=3.5, linewidth=1.8, color=REGION_COLORS[reg], label=reg)

    ax_mae.set_title("B1. Monthly Daytime MAE (MW) by State", fontsize=11, fontweight="bold")
    ax_mae.set_ylabel("MAE (MW)", fontsize=10, fontweight="bold")
    ax_mae.set_ylim(0, float(monthly["mae"].max()) * 1.22)
    ax_mae.legend(loc="upper left", ncol=5, fontsize=8.3, frameon=True)

    ax_bias.axhline(0.0, color="#0f172a", linestyle="--", linewidth=1.0)
    ax_bias.set_title("B2. Monthly Daytime Bias = DAILY - MEASUREMENT (MW)", fontsize=11, fontweight="bold")
    ax_bias.set_ylabel("Bias (MW)", fontsize=10, fontweight="bold")
    ax_bias.set_xlabel("NEM Month (Overlap Period: 2018-03 to 2019-10)", fontsize=10, fontweight="bold")
    ax_bias.set_xticks(x_idx[::2])
    ax_bias.set_xticklabels([yms[i] for i in range(0, len(yms), 2)], rotation=30, fontsize=8.5)

    fig.suptitle(
        "Overlap Consistency Audit: DAILY vs MEASUREMENT (30-min Intervals, 5 NEM States)",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    fig.subplots_adjust(top=0.90, bottom=0.12, left=0.07, right=0.97)
    out_path = FIGURES_DIR / "rooftop_pv_daily_vs_measurement_overlap.png"
    fig.savefig(out_path, dpi=220)
    plt.close(fig)
    return out_path


def plot_fig3_net_vs_gross_diurnal(df_f5: pd.DataFrame) -> Path:
    """圖 3：2017、2021、2025 完整年度淨負載 (load_mw) vs 還原總消耗量 (gross_load_mw) 日內曲線。"""
    target_years = [2017, 2021, 2025]
    sub = df_f5.loc[df_f5["timestamp_utc"].dt.year.isin(target_years)].copy()
    sub["utc_year"] = sub["timestamp_utc"].dt.year.astype(int)

    diurnal = (
        sub.groupby(["region_id", "utc_year", "local_hour"], observed=True)
        .agg(net_mw=("load_mw", "mean"), gross_mw=("gross_load_mw", "mean"))
        .reset_index()
    )

    nem_diurnal = (
        diurnal.groupby(["utc_year", "local_hour"], observed=True)
        .agg(net_mw=("net_mw", "sum"), gross_mw=("gross_mw", "sum"))
        .reset_index()
    )

    year_colors = {2017: "#2563eb", 2021: "#f97316", 2025: "#dc2626"}
    fig, axes = plt.subplots(2, 3, figsize=(16.2, 9.4), sharex=True)
    axes_flat = axes.flatten()

    for idx, reg in enumerate(MAIN_REGIONS):
        ax = axes_flat[idx]
        rsub = diurnal.loc[diurnal["region_id"] == reg]
        for yr in target_years:
            ysub = rsub.loc[rsub["utc_year"] == yr].sort_values("local_hour")
            c = year_colors[yr]
            ax.plot(
                ysub["local_hour"],
                ysub["gross_mw"],
                color=c,
                linestyle="-",
                linewidth=2.0,
                label=f"{yr} Gross Load",
            )
            ax.plot(
                ysub["local_hour"],
                ysub["net_mw"],
                color=c,
                linestyle="--",
                linewidth=1.8,
                label=f"{yr} Net Load",
            )
            if yr == 2025:
                ax.fill_between(
                    ysub["local_hour"], ysub["net_mw"], ysub["gross_mw"], color=c, alpha=0.12
                )
        ax.set_title(REGION_NAMES[reg], fontsize=11, fontweight="bold")
        ax.set_ylabel("Mean Power (MW)", fontsize=9.5, fontweight="bold")
        ax.set_xticks([0, 4, 8, 12, 16, 20, 23])

    ax_nem = axes_flat[5]
    for yr in target_years:
        ysub = nem_diurnal.loc[nem_diurnal["utc_year"] == yr].sort_values("local_hour")
        c = year_colors[yr]
        ax_nem.plot(ysub["local_hour"], ysub["gross_mw"], color=c, linestyle="-", linewidth=2.1, label=f"{yr} Gross")
        ax_nem.plot(ysub["local_hour"], ysub["net_mw"], color=c, linestyle="--", linewidth=1.9, label=f"{yr} Net")
        if yr == 2025:
            ax_nem.fill_between(ysub["local_hour"], ysub["net_mw"], ysub["gross_mw"], color=c, alpha=0.12)
    ax_nem.set_title("NEM 5-State Sum (Hourly Means)", fontsize=11, fontweight="bold")
    ax_nem.set_ylabel("Sum of Mean Power (MW)", fontsize=9.5, fontweight="bold")
    ax_nem.set_xticks([0, 4, 8, 12, 16, 20, 23])

    for ax in axes[1, :]:
        ax.set_xlabel("Local Civil Hour (0-23)", fontsize=10, fontweight="bold")

    handles, labels = axes_flat[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.945), ncol=6, fontsize=9, frameon=True)
    fig.suptitle(
        "Net Operational Load (Dashed) vs Reconstructed Gross Load (Solid): 2017, 2021, 2025",
        fontsize=13.5,
        fontweight="bold",
        y=0.985,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.91])
    out_path = FIGURES_DIR / "net_vs_gross_load_diurnal_2017_2021_2025.png"
    fig.savefig(out_path, dpi=220)
    plt.close(fig)
    return out_path


def plot_fig4_quality_coverage(df_f4: pd.DataFrame) -> Path:
    """圖 4：2016-2026 File 4 5 態品質旗標與來源組成覆蓋率分析。"""
    df = df_f4.copy()
    df["utc_year"] = df["timestamp_utc"].dt.year.astype(int)
    years = sorted(df["utc_year"].unique())

    yr_flags = pd.crosstab(df["utc_year"], df["pv_quality_flag"]).reindex(index=years, fill_value=0)
    for col in ["OK", "DEGRADED_QI", "PARTIAL", "MISSING", "NO_RECORD"]:
        if col not in yr_flags.columns:
            yr_flags[col] = 0
    yr_totals = yr_flags.sum(axis=1)
    yr_pct = yr_flags.div(yr_totals, axis=0) * 100.0

    fig, axes = plt.subplots(1, 2, figsize=(16.0, 6.2))
    x = np.arange(len(years))

    # Panel A：堆疊呈現非 OK 旗標占比（0-5% 清晰可讀），並於柱頂標註 OK %
    deg = yr_pct["DEGRADED_QI"].to_numpy()
    par = yr_pct["PARTIAL"].to_numpy()
    mis = yr_pct["MISSING"].to_numpy()
    ok_pct = yr_pct["OK"].to_numpy()

    axes[0].bar(x, deg, color="#f59e0b", label="DEGRADED_QI (QI<1.0)")
    axes[0].bar(x, par, bottom=deg, color="#8b5cf6", label="PARTIAL (1/2 intervals)")
    axes[0].bar(x, mis, bottom=deg + par, color="#ef4444", label="MISSING (0 intervals)")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels([str(y) for y in years], rotation=30, fontsize=9)
    axes[0].set_xlabel("UTC Year (File 4 Active Window: 2016-07-31 14:00Z to 2026-11-17 13:00Z)", fontsize=9.8, fontweight="bold")
    axes[0].set_ylabel("Non-OK Hours Share (%)", fontsize=10.5, fontweight="bold")
    axes[0].set_title("A. Annual Non-OK Quality Flag Share & OK Rate", fontsize=11.5, fontweight="bold")
    max_non_ok = float((deg + par + mis).max())
    axes[0].set_ylim(0, max(6.3, max_non_ok * 1.38))

    for i, yr in enumerate(years):
        top_h = deg[i] + par[i] + mis[i]
        m_cnt = int(yr_flags.loc[yr, "MISSING"])
        p_cnt = int(yr_flags.loc[yr, "PARTIAL"])
        extra = f"\n(M:{m_cnt}, P:{p_cnt})" if (m_cnt + p_cnt) > 0 else ""
        axes[0].text(
            i,
            top_h + 0.12,
            f"OK\n{ok_pct[i]:.2f}%{extra}",
            ha="center",
            va="bottom",
            fontsize=7.6,
            color="#0f172a",
        )
    axes[0].legend(loc="upper right", fontsize=8.8, frameon=True)

    # Panel B：各州來源組成 (DAILY vs MEASUREMENT vs Missing/Partial)
    reg_stats = []
    for reg in MAIN_REGIONS:
        sub = df.loc[df["region_id"] == reg]
        daily_hrs = int((sub["daily_count"] > 0).sum())
        meas_hrs = int((sub["measurement_count"] > 0).sum())
        miss_hrs = int((sub["pv_quality_flag"] == "MISSING").sum())
        part_hrs = int((sub["pv_quality_flag"] == "PARTIAL").sum())
        deg_hrs = int((sub["pv_quality_flag"] == "DEGRADED_QI").sum())
        reg_stats.append(
            {
                "region_id": reg,
                "daily_pct": daily_hrs / len(sub) * 100.0,
                "meas_pct": meas_hrs / len(sub) * 100.0,
                "miss_pct": miss_hrs / len(sub) * 100.0,
                "daily_hrs": daily_hrs,
                "meas_hrs": meas_hrs,
                "miss_hrs": miss_hrs,
                "part_hrs": part_hrs,
                "deg_hrs": deg_hrs,
                "total": len(sub),
            }
        )
    rs = pd.DataFrame(reg_stats)
    xr = np.arange(len(MAIN_REGIONS))
    axes[1].bar(xr, rs["daily_pct"], color="#0ea5e9", label="DAILY-sourced hours (2016-08 to 2019-10)")
    axes[1].bar(xr, rs["meas_pct"], bottom=rs["daily_pct"], color="#10b981", label="MEASUREMENT-sourced hours (2019-10 to 2026-11)")
    axes[1].bar(xr, rs["miss_pct"], bottom=rs["daily_pct"] + rs["meas_pct"], color="#ef4444", label="MISSING hours")

    for i, row in rs.iterrows():
        axes[1].text(
            i,
            row["daily_pct"] / 2.0,
            f"DAILY\n{row['daily_hrs']:,}h\n({row['daily_pct']:.1f}%)",
            ha="center",
            va="center",
            fontsize=8.5,
            color="white",
            fontweight="bold",
        )
        axes[1].text(
            i,
            row["daily_pct"] + row["meas_pct"] / 2.0,
            f"MEASUREMENT\n{row['meas_hrs']:,}h\n({row['meas_pct']:.1f}%)",
            ha="center",
            va="center",
            fontsize=8.5,
            color="white",
            fontweight="bold",
        )
        axes[1].text(
            i,
            101.0,
            f"Valid: {(row['daily_hrs'] + row['meas_hrs']) / row['total'] * 100:.3f}%\nM={row['miss_hrs']}, P={row['part_hrs']}, DQ={row['deg_hrs']}",
            ha="center",
            va="bottom",
            fontsize=7.8,
            color="#0f172a",
        )

    axes[1].set_xticks(xr)
    axes[1].set_xticklabels(MAIN_REGIONS, fontsize=10, fontweight="bold")
    axes[1].set_ylim(0, 127)
    axes[1].set_xlabel("NEM Region (Total 90,264 Hours / State, NO_RECORD = 0)", fontsize=10, fontweight="bold")
    axes[1].set_ylabel("Share of Active Window (%)", fontsize=10.5, fontweight="bold")
    axes[1].set_title("B. File 4 Source Composition & Valid Coverage by State", fontsize=11.5, fontweight="bold")
    axes[1].legend(loc="upper center", ncol=1, fontsize=8.3, frameon=True, framealpha=0.95)

    fig.suptitle(
        "Rooftop PV Quality Flag & Source Coverage (v2.2.0: DAILY Priority + MEASUREMENT, 451,320 Hours)",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out_path = FIGURES_DIR / "rooftop_pv_quality_flag_coverage_2016_2026.png"
    fig.savefig(out_path, dpi=220)
    plt.close(fig)
    return out_path


def main() -> None:
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    df_f3 = pd.read_parquet(FILE3_RAW)
    df_f4 = pd.read_parquet(FILE4_HOURLY)
    df_f5 = pd.read_parquet(FILE5_WITH_PV)

    outs = [
        plot_fig1_annual_growth(df_f4),
        plot_fig2_overlap_diagnostic(df_f3),
        plot_fig3_net_vs_gross_diurnal(df_f5),
        plot_fig4_quality_coverage(df_f4),
    ]
    for p in outs:
        print(f"[FIG] Saved {p.relative_to(PROJECT_ROOT).as_posix()} ({p.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
