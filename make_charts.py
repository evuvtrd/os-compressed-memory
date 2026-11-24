#!/usr/bin/env python3
"""Render charts for the merged deck from data/sim_results.json."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter

PLAIN = FuncFormatter(lambda v, _: f"{v:g}")

NAVY, BLUE, TEAL, ORANGE, RED, GREY, PURPLE = (
    "#0f2a44", "#2563eb", "#0d9488", "#f59e0b", "#dc2626", "#94a3b8", "#7c3aed"
)

LABEL = {
    "lz4_block": "LZ4",
    "zstd_l1": "zstd 1",
    "zstd_l3": "zstd 3",
    "zlib_l1": "zlib 1",
    "zlib_l6": "zlib 6",
    "bz2": "bz2 9",
    "lzma": "lzma",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Render presentation charts from sim_results.json.")
    root = Path(__file__).resolve().parent
    parser.add_argument(
        "-i", "--input", type=Path, default=root / "data/sim_results.json",
        help="Input benchmark JSON file (default: data/sim_results.json).",
    )
    parser.add_argument(
        "-o", "--output-dir", type=Path, default=root / "charts",
        help="Output directory for PNG charts (default: charts/).",
    )
    args = parser.parse_args()

    data = json.loads(args.input.read_text(encoding="utf-8"))
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)

    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans", "Noto Sans", "Liberation Sans", "Arial"],
        "font.size": 15,
        "axes.edgecolor": "#cbd5e1",
        "axes.labelcolor": NAVY,
        "xtick.color": NAVY,
        "ytick.color": NAVY,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "axes.titleweight": "bold",
        "axes.titlesize": 16,
    })

    bench = data["benchmarks"]
    primary = "zstd_l3" if "zstd_l3" in bench["repeated_text"] else (
        "zlib_l6" if "zlib_l6" in bench["repeated_text"] else next(iter(bench["repeated_text"]))
    )
    primary_lbl = LABEL.get(primary, primary)

    def save(fig: plt.Figure, name: str) -> None:
        fig.tight_layout()
        fig.savefig(out / name, dpi=200)
        plt.close(fig)

    # 1. Ratio by page pattern (zstd 3) -- log scale
    pats = [
        ("all_zero", "All-zero", TEAL),
        ("repeated_text", "Repeated text", BLUE),
        ("structured_numeric", "Structured numeric", ORANGE),
        ("high_entropy", "High-entropy", RED),
    ]
    fig, ax = plt.subplots(figsize=(11, 4.6))
    vals = [bench[p][primary]["compression_ratio"] for p, _, _ in pats]
    y = list(range(len(pats))[::-1])
    ax.barh(y, vals, color=[c for *_, c in pats], height=0.6)
    ax.set_xscale("log")
    ax.set_yticks(y)
    ax.set_yticklabels([lbl for _, lbl, _ in pats])
    ax.axvline(1, color=NAVY, lw=1, ls="--")
    for yi, v in zip(y, vals):
        ax.text(
            v * 1.08, yi, f"{v:.2f}×" if v < 10 else f"{v:.0f}×",
            va="center", fontweight="bold", color=NAVY,
        )
    xlab_codec = "zstd level 3" if primary == "zstd_l3" else primary_lbl
    ax.set_xlabel(f"Compression ratio (original ÷ compressed), log scale — {xlab_codec}")
    ax.set_xlim(0.7, max(600.0, max(vals) * 2.5))
    ax.xaxis.set_major_locator(FixedLocator([1, 2, 5, 10, 50, 200]))
    ax.xaxis.set_major_formatter(PLAIN)
    ax.grid(axis="x", color="#e2e8f0")
    save(fig, "ratio_by_pattern.png")

    # 2. Mixed workload: ratio vs decompression latency
    mix = bench["mixed_realistic"]
    fig, ax = plt.subplots(figsize=(11, 5))
    colors = {
        "lz4_block": PURPLE,
        "zstd_l1": TEAL,
        "zstd_l3": TEAL,
        "zlib_l1": BLUE,
        "zlib_l6": BLUE,
        "bz2": ORANGE,
        "lzma": RED,
    }
    offs = {
        "lz4_block": (10, 6),
        "zstd_l1": (10, 6),
        "zstd_l3": (10, -18),
        "zlib_l1": (10, -6),
        "zlib_l6": (10, 6),
        "bz2": (-20, 12),
        "lzma": (-20, 12),
    }
    mix_keys = [k for k in LABEL if k in mix]
    for k in mix_keys:
        r = mix[k]
        off = offs.get(k, (10, 6))
        ax.scatter(
            r["mean_decomp_us"], r["compression_ratio"], s=220,
            color=colors.get(k, BLUE), edgecolor="white", lw=1.5, zorder=3,
        )
        ax.annotate(
            LABEL.get(k, k), (r["mean_decomp_us"], r["compression_ratio"]),
            textcoords="offset points", xytext=off, fontsize=14,
            color=NAVY, fontweight="bold",
            ha="right" if off[0] < 0 else "left",
        )
    decomp_vals = [mix[k]["mean_decomp_us"] for k in mix_keys]
    ratio_vals = [mix[k]["compression_ratio"] for k in mix_keys]
    ax.set_xscale("log")
    ax.set_xlabel("Mean decompression time per 4 KiB page (µs, log) — lower is better")
    ax.set_ylabel("Compression ratio")
    ax.set_ylim(min(1.9, min(ratio_vals) - 0.15), max(3.0, max(ratio_vals) + 0.18))
    x_min = min(1.5, min(decomp_vals) * 0.65)
    x_max = max(150.0, max(decomp_vals) * 1.8)
    ax.set_xlim(x_min, x_max)
    xticks = [t for t in [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500] if x_min <= t <= x_max]
    ax.xaxis.set_major_locator(FixedLocator(xticks))
    ax.xaxis.set_major_formatter(PLAIN)
    ax.grid(color="#e2e8f0")
    save(fig, "mixed_ratio_vs_latency.png")

    # 3. Compression & decompression CPU per page, mixed workload (bar, log)
    fig, ax = plt.subplots(figsize=(11, 4.6))
    ks = [k for k in LABEL if k in mix]
    cv = [mix[k]["mean_comp_us"] for k in ks]
    dv = [mix[k]["mean_decomp_us"] for k in ks]
    x = list(range(len(ks)))
    ax.bar([i - 0.2 for i in x], cv, 0.4, color=BLUE, label="Compress")
    ax.bar([i + 0.2 for i in x], dv, 0.4, color=TEAL, label="Decompress")
    ax.set_yscale("log")
    ax.set_xticks(x)
    ax.set_xticklabels([LABEL.get(k, k) for k in ks])
    for i, v in zip(x, cv):
        ax.text(
            i - 0.2, v * 1.15, f"{v:.0f}" if v >= 10 else f"{v:.1f}",
            ha="center", fontsize=12, color=NAVY,
        )
    for i, v in zip(x, dv):
        ax.text(
            i + 0.2, v * 1.15, f"{v:.0f}" if v >= 10 else f"{v:.1f}",
            ha="center", fontsize=12, color=NAVY,
        )
    ax.set_ylabel("µs per 4 KiB page (log)")
    y_min = min(1.0, min(cv + dv) * 0.6)
    y_max = max(2500.0, max(cv + dv) * 2.2)
    ax.set_ylim(y_min, y_max)
    yticks = [t for t in [0.1, 1, 10, 100, 1000, 10000] if y_min <= t <= y_max]
    ax.yaxis.set_major_locator(FixedLocator(yticks))
    ax.yaxis.set_major_formatter(PLAIN)
    ax.legend(frameon=False, loc="upper left")
    ax.grid(axis="y", color="#e2e8f0")
    save(fig, "mixed_cpu.png")

    # 4. Sensitivity sweep: capacity multiplier vs compressible share
    sw = data["mix_sensitivity_sweep"]
    xs = [s["compressible_pct"] for s in sw]
    fig, ax = plt.subplots(figsize=(11, 5))
    sweep_series = [
        ("lzma", RED, "o"),
        ("zlib_l6", BLUE, "s"),
        ("zstd_l3", TEAL, "D"),
        ("zlib_l1", ORANGE, "^"),
    ]
    present_series = [(k, c, m) for k, c, m in sweep_series if k in sw[0]["algorithms"]]
    has_both_mid = ("zlib_l6" in sw[-1]["algorithms"] and "zstd_l3" in sw[-1]["algorithms"]
                    and abs(sw[-1]["algorithms"]["zlib_l6"]["capacity_multiplier"]
                            - sw[-1]["algorithms"]["zstd_l3"]["capacity_multiplier"]) < 0.2)
    for k, c, m in present_series:
        ys = [s["algorithms"][k]["capacity_multiplier"] for s in sw]
        ax.plot(xs, ys, marker=m, color=c, lw=3, ms=9, label=LABEL.get(k, k))
        dy = ({"zlib_l6": 0.09, "zstd_l3": -0.09}.get(k, 0) if has_both_mid else 0)
        ax.text(
            103, ys[-1] + dy, f"{ys[-1]:.2f}×", va="center", color=c,
            fontweight="bold", fontsize=13,
        )
    ax.axhline(1, color=GREY, ls="--", lw=1.5)
    ax.set_xticks(xs)
    ax.set_xticklabels([f"{v}%" for v in xs])
    ax.set_xlim(-3, 112)
    ax.set_xlabel("Share of compressible pages (rest = high-entropy)")
    ax.set_ylabel("Capacity multiplier (64 MiB pool)")
    ax.legend(frameon=False, loc="upper left")
    ax.grid(color="#e2e8f0")
    save(fig, "sweep.png")

    # 5. Bypass: high-entropy pages, pages retained with vs without bypass
    he = bench["high_entropy"]
    ks2 = [k for k in ["zstd_l3", "zlib_l1", "bz2"] if k in he]
    fig, ax = plt.subplots(figsize=(7.5, 4.6))
    nb = [he[k]["budget_model_no_bypass"]["capacity_multiplier"] for k in ks2]
    wb = [he[k]["budget_model_with_bypass"]["capacity_multiplier"] for k in ks2]
    x = list(range(len(ks2)))
    ax.bar([i - 0.2 for i in x], nb, 0.4, color=RED, label="No bypass")
    ax.bar([i + 0.2 for i in x], wb, 0.4, color=TEAL, label="Bypass ≥ 3584 B")
    for i, (a, b) in enumerate(zip(nb, wb)):
        ax.text(i - 0.2, a + 0.01, f"{a:.2f}×", ha="center", fontsize=13, color=NAVY)
        ax.text(i + 0.2, b + 0.01, f"{b:.2f}×", ha="center", fontsize=13, color=NAVY)
    ax.set_xticks(x)
    ax.set_xticklabels([LABEL.get(k, k) for k in ks2])
    ax.set_ylim(min(0.8, min(nb) - 0.05), max(1.12, max(wb) + 0.08))
    ax.set_ylabel("Capacity multiplier")
    ax.legend(frameon=False, loc="upper center", ncol=2, fontsize=13)
    ax.grid(axis="y", color="#e2e8f0")
    save(fig, "bypass.png")

    # 6. Fixed 64 MiB RAM budget: logical 4 KiB pages retained (zstd 3 vs uncompressed)
    base_pages = data["parameters"]["ram_budget_physical_pages"]
    rows = [
        ("Repeated text", bench["repeated_text"][primary]["budget_model_with_bypass"], BLUE),
        ("Mixed realistic", bench["mixed_realistic"][primary]["budget_model_with_bypass"], TEAL),
        ("Structured numeric", bench["structured_numeric"][primary]["budget_model_with_bypass"], ORANGE),
        ("High-entropy (bypass)", bench["high_entropy"][primary]["budget_model_with_bypass"], RED),
        ("Uncompressed (64 MiB)", {
            "logical_pages_retained": base_pages,
            "effective_ram_mib": 64.0,
            "capacity_multiplier": 1.0,
        }, GREY),
    ]
    fig, ax = plt.subplots(figsize=(11, 4.7))
    y = list(range(len(rows))[::-1])
    vals = [r["logical_pages_retained"] for _, r, _ in rows]
    ax.barh(y, vals, color=[c for *_, c in rows], height=0.6)
    ax.axvline(base_pages, color=NAVY, lw=1.2, ls="--")
    for yi, (_, r, _) in zip(y, rows):
        p = r["logical_pages_retained"]
        mib = r["effective_ram_mib"]
        mult = r["capacity_multiplier"]
        ax.text(
            p + 1200, yi, f"{p:,} pages ({mib:.0f} MiB · {mult:.2f}×)",
            va="center", fontweight="bold", fontsize=13, color=NAVY,
        )
    ax.set_yticks(y)
    ax.set_yticklabels([lbl for lbl, _, _ in rows])
    ax.set_xlim(0, max(128000, int(max(vals) * 1.6)))
    ax.xaxis.set_major_locator(FixedLocator([0, 20000, 40000, 60000, 80000, 100000]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(v):,}"))
    ax.set_xlabel(f"Logical 4 KiB pages retained in a 64 MiB pool ({primary_lbl}, with bypass)")
    ax.grid(axis="x", color="#e2e8f0")
    save(fig, "budget_pages.png")
    print("ok")


if __name__ == "__main__":
    main()
