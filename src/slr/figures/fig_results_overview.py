"""Figure in Chapter 7: new flooding and land behind defences along the whole coast.

The 10 m results of the 14 compartments are summed on cells of 1 km. A 1 km cell is coloured
as land behind defences if at least half of it lies behind defences. New flooding is summed
again on cells of 10 km and drawn as a circle whose area shows the flooded km². Where
compartments overlap, a cell belongs to the one it lies deepest inside, as everywhere in the
thesis. The printed totals are the exact sums of the 10 m cells.

    python -m slr.figures.fig_results_overview [--layer ssp245_2100_q50] [--out DIR]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib.patheffects as pe
import numpy as np
import rasterio
from matplotlib.colors import ListedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from pyproj import Transformer

from slr.config import ROOT
from slr.exposure import owner
from slr.figures import style
from slr.figures.fig_compartments_gauges import (
    CRS,
    FRAME,
    LAND_DE,
    LAND_OTHER,
    WATER,
    _basemap,
    _compartments,
)

CELL = 1000  # size of the map cells in m
BEHIND = "#d9b26a"  # land behind defences, the amber of the atlas
NEW = "#1c5cab"  # new flooding
GROUP = 10  # 1 km cells summed into one circle (10 km)
NEW_MIN = 0.05  # 10 km cells with less new flooding (km²) get no circle
AREA = 9  # circle area in pt² per km² of new flooding
LEGEND_KM2 = (1, 5, 15)  # circle sizes in the legend
PLACES = {
    "Emden": (53.367, 7.206),
    "Bremen": (53.079, 8.802),
    "Bremerhaven": (53.540, 8.581),
    "Cuxhaven": (53.861, 8.694),
    "Hamburg": (53.551, 9.994),
    "Husum": (54.477, 9.051),
    "Kiel": (54.323, 10.123),
    "Lübeck": (53.866, 10.687),
    "Rostock": (54.088, 12.140),
    "Stralsund": (54.309, 13.082),
}


def _sum_cells(layer: str) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Count the 10 m cells of new flooding and behind defences on the 1 km grid.

    Returns the two counts per 1 km cell (number of 10 m cells, rows from north to south) and
    the totals in km².
    """
    left, bottom, right, top = FRAME
    nx, ny = (right - left) // CELL, (top - bottom) // CELL
    new = np.zeros((ny, nx), dtype="int32")
    behind = np.zeros((ny, nx), dtype="int32")
    comps = [(name, tuple(r["bounds"])) for name, r in _compartments()]
    xc = left + (np.arange(nx) + 0.5) * CELL
    yc = top - (np.arange(ny) + 0.5) * CELL
    own = owner(*np.meshgrid(xc, yc), comps)
    for k, (name, b) in enumerate(comps):
        gdir = ROOT / "outputs" / "prototype" / name / "geotiff"
        with rasterio.open(gdir / f"{layer}__closed_depth.tif") as d, \
                rasterio.open(gdir / f"{layer}__closed_isolated.tif") as s:
            f = int(round(CELL / d.res[0]))
            c0, r0 = int((b[0] - left) // CELL), int((top - b[3]) // CELL)
            ncol, nrow = d.width // f, d.height // f
            for i in range(nrow):  # one row of 1 km cells at a time, to keep memory small
                win = ((i * f, (i + 1) * f), (0, ncol * f))
                dep = d.read(1, window=win)
                iso = s.read(1, window=win)
                a = np.nan_to_num(dep, nan=0.0).reshape(f, ncol, f).transpose(1, 0, 2) > 0
                n_new = a.reshape(ncol, -1).sum(1)
                n_beh = (iso.reshape(f, ncol, f).transpose(1, 0, 2) > 0).reshape(ncol, -1).sum(1)
                row = r0 + i
                if not 0 <= row < ny:
                    continue
                cols = np.arange(c0, c0 + ncol)
                ok = (cols >= 0) & (cols < nx)
                mine = own[row, cols[ok]] == k
                new[row, cols[ok][mine]] += n_new[ok][mine]
                behind[row, cols[ok][mine]] += n_beh[ok][mine]
    cell_km2 = (CELL / f) ** 2 / 1e6
    return new, behind, new.sum() * cell_km2, behind.sum() * cell_km2


def build(layer: str = "ssp245_2100_q50", out_dir: Path | None = None) -> Path:
    """Draw the map."""
    new, behind, new_km2, behind_km2 = _sum_cells(layer)
    print(f"{layer}: new flooding {new_km2:,.1f} km², behind defences {behind_km2:,.0f} km²")
    full = (CELL / 10) ** 2
    countries, states, lakes = _basemap()
    left, bottom, right, top = FRAME
    fig, ax = style.figure(width_frac=1.0, aspect=(top - bottom) / (right - left))
    ax.set_facecolor(WATER)
    is_de = countries["ADM0_A3"] == "DEU"
    countries[~is_de].plot(ax=ax, color=LAND_OTHER, edgecolor="#b9b6ae", linewidth=0.4)
    countries[is_de].plot(ax=ax, color=LAND_DE, edgecolor="#9a968c", linewidth=0.5)
    states.plot(ax=ax, color="#a9a59b", linewidth=0.4, linestyle=(0, (3, 2)))
    lakes.plot(ax=ax, color=WATER, linewidth=0)

    ext = (left, right, bottom, top)
    beh = np.where(behind >= full / 2, 1.0, np.nan)
    ax.imshow(beh, extent=ext, cmap=ListedColormap([BEHIND]), interpolation="nearest", zorder=3)
    ny, nx = new.shape
    g = GROUP
    km2 = new[: ny // g * g, : nx // g * g].reshape(ny // g, g, nx // g, g).sum((1, 3)) * 1e-4
    rows, cols = np.nonzero(km2 > NEW_MIN)
    ax.scatter(left + (cols + 0.5) * g * CELL, top - (rows + 0.5) * g * CELL,
               s=km2[rows, cols] * AREA, color=NEW, alpha=0.75, edgecolor="white",
               linewidth=0.4, zorder=5)

    halo = [pe.withStroke(linewidth=2.2, foreground="white")]
    to_utm = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
    for place, (lat, lon) in PLACES.items():
        x, y = to_utm.transform(lon, lat)
        ax.plot(x, y, "o", markersize=2.2, color="black", zorder=6)
        ax.annotate(place, (x, y), xytext=(3, 2), textcoords="offset points", fontsize=6.5,
                    zorder=6, path_effects=halo)

    x0, y0 = left + 15_000, bottom + 15_000
    ax.plot([x0, x0 + 100_000], [y0, y0], color="black", linewidth=1.2, zorder=6)
    for x in (x0, x0 + 50_000, x0 + 100_000):
        ax.plot([x, x], [y0, y0 + 3_000], color="black", linewidth=0.8, zorder=6)
    for km in (0, 50, 100):
        ax.text(x0 + km * 1_000, y0 + 5_000, f"{km} km" if km == 100 else str(km),
                ha="center", va="bottom", fontsize=6.5, zorder=6)

    sc, year, _q = layer.split("_")
    name = {"ssp126": "SSP1-2.6", "ssp245": "SSP2-4.5", "ssp585": "SSP5-8.5"}.get(sc, sc)
    handles = [Patch(facecolor=BEHIND, label=f"Land behind defences ({behind_km2:,.0f} km²)")]
    handles += [
        Line2D([], [], marker="o", linestyle="", markersize=np.sqrt(k * AREA), color=NEW,
               alpha=0.75, label=f"{k} km² new flooding")
        for k in LEGEND_KM2
    ]
    ax.legend(handles=handles, loc="lower right", frameon=True, framealpha=0.95,
              edgecolor="#cccccc", fontsize=6.5, title_fontsize=7, labelspacing=0.9,
              title=f"{name}, {year}, median\nnew flooding per 10 km cell, "
              f"total {new_km2:,.0f} km²")

    ax.set_xlim(left, right)
    ax.set_ylim(bottom, top)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_linewidth(0.5)

    name = "fig_results_overview"
    if out_dir is None:
        return style.save(fig, name)
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_dir / f"{name}.pdf")
    fig.savefig(out_dir / f"{name}.png", dpi=200)
    print(f"wrote {out_dir / name}.pdf and .png")
    return out_dir / f"{name}.pdf"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--layer", default="ssp245_2100_q50", help="scenario, year and percentile")
    parser.add_argument("--out", type=Path, help="write a preview here instead of outputs/figures/")
    a = parser.parse_args()
    build(a.layer, a.out)
