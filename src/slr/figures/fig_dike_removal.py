"""Figure in Chapter 4: how a dike is removed for the variant "Dikes removed".

Uses a main dike on the east shore of the Jade Bay (Butjadingen). The same function as in the
model (``connect.remove_dikes``) lowers a corridor along the official dike line to the height of
the land just outside it, with the settings of ``dikes.removal`` in config/prototype.yml. Shows the
highest ground of each 10 m cell as grey relief before and after, how much was removed, and a
cross-section through the dike.
Only the official dike line is used here; the model also removes dikes that are only in OSM.

    python -m slr.figures.fig_dike_removal [--out DIR]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import rasterio
from matplotlib.colors import LightSource
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from slr.acquire import dike_lines
from slr.config import ROOT, load
from slr.connect import remove_dikes
from slr.figures import diagram, style

MOSAIC = "data/interim/prototype/weser_bremen_NI-HH-SH-MV-HB_10m_mosaic.tif"
TERRAIN = "outputs/prototype/weser_bremen/geotiff/_terrain.tif"
CENTRE = (454_906, 5_924_417)  # point on the dike line, m (EPSG:25832)
HALF = 600  # half the width of the map, m
MARGIN = 400  # extra terrain around the map, so the land next to the dike is complete
PROFILE = 150  # half the length of the cross-section, m
LIMITS = (-1, 11.8)  # height range of the cross-section, m NHN
REMOVED_MAX = 9  # top of the colour scale for the removed height, m


def _profile_line(lines, centre: tuple[float, float]):
    """Direction across the dike at the centre point: start and end of the cross-section."""
    from shapely.geometry import Point

    p = Point(centre)
    line = min(lines.geometry, key=p.distance)
    s = line.project(p)
    a, b = line.interpolate(s - 20), line.interpolate(s + 20)
    dx, dy = b.x - a.x, b.y - a.y
    n = np.hypot(dx, dy)
    nx, ny = -dy / n, dx / n
    q = line.interpolate(s)
    return (q.x - nx * PROFILE, q.y - ny * PROFILE), (q.x + nx * PROFILE, q.y + ny * PROFILE)


def build(out_dir: Path | None = None) -> Path:
    """Draw the two relief maps and the cross-section."""
    cfg = load("prototype")["dikes"]["removal"]
    cx, cy = CENTRE
    big = (cx - HALF - MARGIN, cy - HALF - MARGIN, cx + HALF + MARGIN, cy + HALF + MARGIN)
    with rasterio.open(ROOT / MOSAIC) as ds:
        win = ds.window(*big).round_offsets().round_lengths()
        crest, mean = ds.read(1, window=win), ds.read(2, window=win)
        transform = ds.window_transform(win)
        res = ds.res[0]
    with rasterio.open(ROOT / TERRAIN) as ds:
        water = ds.read(3, window=ds.window(*big).round_offsets().round_lengths()) > 0
    land = np.isfinite(mean) & ~water
    lines = dike_lines().cx[big[0]:big[2], big[1]:big[3]]
    _mean2, crest2, _corridor = remove_dikes(lines, mean, crest, land, transform, cfg)

    # Cut the margin off again.
    m = int(MARGIN / res)
    crest, crest2 = (a[m:-m, m:-m] for a in (crest, crest2))
    left, top = transform.c + m * res, transform.f - m * res
    ext = (left, left + crest.shape[1] * res, top - crest.shape[0] * res, top)

    def cell(x: float, y: float) -> tuple[int, int]:
        return int((top - y) // res), int((x - left) // res)

    a, b = _profile_line(lines, CENTRE)
    dist = np.arange(-PROFILE, PROFILE + 1, res / 2)
    xs = a[0] + (b[0] - a[0]) * (dist + PROFILE) / (2 * PROFILE)
    ys = a[1] + (b[1] - a[1]) * (dist + PROFILE) / (2 * PROFILE)
    rc = [cell(x, y) for x, y in zip(xs, ys, strict=True)]
    before = np.array([crest[r, c] for r, c in rc])
    after = np.array([crest2[r, c] for r, c in rc])
    low = np.nanmin(after[np.abs(dist) < 20])
    print(f"crest {np.nanmax(before):.1f} m NHN, lowered to {low:.1f}")

    style.apply()
    fig = plt.figure(figsize=(style.TEXTWIDTH_IN, 5.0))
    grid = fig.add_gridspec(2, 2, height_ratios=[1.45, 1])
    relief = LightSource(azdeg=315, altdeg=35)
    halo = [pe.withStroke(linewidth=2.0, foreground="white")]
    w_corr = float(cfg["corridor_half_width_m"])
    for k, (name, z) in enumerate([("(a) With the dike", crest), ("(b) Dike removed", crest2)]):
        ax = fig.add_subplot(grid[0, k])
        shade = relief.hillshade(np.nan_to_num(z), vert_exag=8, dx=res, dy=res)
        ax.imshow(shade, cmap="gray", vmin=-0.2, vmax=1.1, extent=ext)
        if k == 1:
            removed = np.where(crest - crest2 > 0.3, crest - crest2, np.nan)
            im = ax.imshow(removed, cmap="Oranges", vmin=0, vmax=REMOVED_MAX, alpha=0.8,
                           extent=ext)
            cb = fig.colorbar(im, ax=ax, fraction=0.045, pad=0.02)
            cb.set_label("lowered by, m", fontsize=7)
            cb.ax.tick_params(labelsize=6.5)
        ax.plot([a[0], b[0]], [a[1], b[1]], color="black", linewidth=1.1)
        ax.text(a[0], a[1], "A", fontsize=7.5, ha="right", va="top", path_effects=halo)
        ax.text(b[0], b[1], "B", fontsize=7.5, ha="left", va="bottom", path_effects=halo)
        if k == 0:
            x0, y0 = ext[0] + 60, ext[2] + 60
            ax.plot([x0, x0 + 250], [y0, y0], color="black", linewidth=1.4, path_effects=halo)
            ax.text(x0 + 125, y0 + 25, "250 m", ha="center", va="bottom", fontsize=7,
                    path_effects=halo)
        ax.set(xlim=ext[:2], ylim=ext[2:], xticks=[], yticks=[], aspect="equal")
        for s in ax.spines.values():
            s.set(visible=True, color=diagram.LINE, linewidth=0.6)
        ax.set_title(name, fontsize=8, loc="left", style="italic")

    ax = fig.add_subplot(grid[1, :])
    ax.axvspan(-w_corr, w_corr, color="#eef1f4", linewidth=0)
    ax.fill_between(dist, after, before, where=before > after, step="mid", color="#e8b9a0",
                    linewidth=0)
    ax.step(dist, before, where="mid", color="#59636c", linewidth=1.1)
    ax.step(dist, after, where="mid", color="#1c5cab", linewidth=1.6)
    ax.set(xlim=(-PROFILE, PROFILE), ylim=LIMITS)
    ax.tick_params(labelsize=7, length=2)
    ax.set_xlabel("Distance from the dike line in m", fontsize=7.5)
    ax.set_ylabel("m NHN", fontsize=7.5)
    ax.text(-PROFILE + 3, LIMITS[1] - 0.4, "A", fontsize=7.5, va="top")
    ax.text(PROFILE - 3, LIMITS[1] - 0.4, "B", fontsize=7.5, va="top", ha="right")
    ax.set_title("(c) Cross-section A\u2013B", fontsize=8, loc="left", style="italic")
    handles = [
        Line2D([], [], color="#59636c", linewidth=1.1, label="with the dike"),
        Line2D([], [], color="#1c5cab", linewidth=1.6, label="dike removed"),
        Patch(facecolor="#e8b9a0", label="removed"),
        Patch(facecolor="#eef1f4", label=f"corridor \u00b1{w_corr:.0f} m"),
    ]
    ax.legend(handles=handles, loc="upper right", bbox_to_anchor=(0.92, 1.0), frameon=False,
              fontsize=6.8, handlelength=1.6)
    return diagram.write(fig, "fig_dike_removal", out_dir)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="write a preview here instead of outputs/figures/")
    build(parser.parse_args().out)
