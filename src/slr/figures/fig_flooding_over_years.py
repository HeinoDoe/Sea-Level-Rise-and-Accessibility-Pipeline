"""Figure in Chapter 7: new flooding in 2050, 2100 and 2150 for each scenario.

Reads outputs/atlas/northern_germany/summary.csv. The line is the median, the coloured area is
the range from the 17th to the 83rd percentile. The axis is logarithmic.

    python -m slr.figures.fig_flooding_over_years [--out DIR]
"""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from slr.config import ROOT, load
from slr.figures import diagram, style

CSV = ROOT / "outputs" / "atlas" / "northern_germany" / "summary.csv"
BLUE = "#1c5cab"


def _num(v: float) -> str:
    """Number as text: one decimal below 100, none above."""
    return f"{v:.1f}" if v < 100 else f"{v:,.0f}"


def build(out_dir: Path | None = None) -> Path:
    """Draw one panel per scenario."""
    d = pd.read_csv(CSV)
    d = d[(d["variant"] == "closed") & d["year"].notna()]
    t = d.groupby(["scenario", "year", "quantile"])["flooded_km2"].sum().unstack("quantile")
    labels = {s["id"]: s["label"] for s in load("prototype")["scenarios"]}
    order = [s for s in labels if s in t.index.get_level_values(0)]

    style.apply()
    fig, axes = plt.subplots(1, len(order), figsize=(5.906, 2.65), sharey=True)
    for ax, sid in zip(axes, order, strict=True):
        s = t.loc[sid]
        ax.fill_between(s.index, s[0.17], s[0.83], color=BLUE, alpha=0.18, linewidth=0, zorder=2)
        ax.plot(
            s.index,
            s[0.5],
            color=BLUE,
            linewidth=1.8,
            marker="o",
            markersize=4.5,
            markeredgecolor="white",
            markeredgewidth=0.8,
            zorder=3,
        )
        for year, v in s[0.5].items():
            first = int(year) == 2050  # number below the line in 2050, above it later
            ha, dx, dy = ("left", 3, -9) if first else ("right", 3, 7)
            ax.annotate(
                _num(v),
                (year, v),
                xytext=(dx, dy),
                textcoords="offset points",
                ha=ha,
                fontsize=7,
                color=diagram.INK,
                zorder=4,
            )
        label = labels[sid]
        ax.set_title(
            "SSP5-8.5\nhigh-end" if "high-end" in label.lower() else label + "\n", fontsize=8.5
        )
        ax.set_yscale("log")
        ax.set(xticks=[2050, 2100, 2150], xlim=(2043, 2157), ylim=(10, 15_000))
        ax.grid(axis="y", color="#e3e6e9", linewidth=0.6)
        ax.set_axisbelow(True)
        ax.tick_params(length=2, colors=diagram.MUTED, which="both")
        ax.minorticks_off()
    axes[0].set_yticks([10, 100, 1000, 10_000], ["10", "100", "1,000", "10,000"])
    axes[0].set_ylabel("New flooding in km² (log scale)")
    return diagram.write(fig, "fig_flooding_over_years", out_dir)


if __name__ == "__main__":
    diagram.main(build)
