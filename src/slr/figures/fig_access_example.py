"""Figure in Chapter 7: homes that stay dry but lose the road to every hospital.

Shows a screenshot of the atlas (Fischland-Darß-Zingst, SSP5-8.5 in 2150, median). The flooded
roads and the hospitals are drawn on top of it, with a legend and a scale bar.

How the screenshot was made: layer ``ssp585_2150_q50__closed``, address
``#acc=hospital&map=11/54.34/12.55``, browser window 900 x 720 pixels at scale 2.5, light mode,
all panels hidden, saved as ``outputs/figure_shots/fig_access_example.png``.

The script also prints how many of the people who are cut off live inside the picture.

    python -m slr.figures.fig_access_example [--shot FILE] [--out DIR]
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from slr.config import ROOT
from slr.figures import diagram, style

# The layer and the view of the screenshot.
LAYER = "ssp585_2150_q50__closed"
LAT, LON, ZOOM, CSS_W, CSS_H = 54.34, 12.55, 11, 900, 720
GROUP = "northern_germany"
SHOT = ROOT / "outputs" / "figure_shots" / "fig_access_example.png"
ROAD_CUT = "#d81b60"


def _css(name: str) -> str:
    """Read a colour from the style file of the atlas, so both use the same colours."""
    import re

    css = (ROOT / "src" / "slr" / "portal" / "viewer.css").read_text(encoding="utf-8")
    # Search the definition and not a comment.
    return re.search(rf"^[ \t]*--{name}:\s*([^;]+);", css, re.M).group(1).replace(" ", "")


def _pixel(lat, lon, zoom: int):
    """Position on the web map in pixels."""
    n = 256 * 2**zoom
    y = np.arcsinh(np.tan(np.radians(lat)))
    return (np.asarray(lon) + 180) / 360 * n, (1 - y / math.pi) / 2 * n


def _to_axes(lat, lon):
    """Position in the figure (x from 0 to 1)."""
    cx, cy = _pixel(LAT, LON, ZOOM)
    px, py = _pixel(lat, lon, ZOOM)
    ratio = CSS_H / CSS_W
    return 0.5 + (px - cx) / CSS_W, ratio / 2 - (py - cy) / CSS_W


def cut_off_in_frame() -> tuple[int, int]:
    """People who are cut off from every hospital: inside the picture, and in total."""
    from pyproj import Transformer

    z = np.load(ROOT / "outputs" / "network" / GROUP / "cells.npz")
    idx = z[f"{LAYER}|hold|hospital|off"]
    lon, lat = Transformer.from_crs(25832, 4326, always_xy=True).transform(z["x"][idx], z["y"][idx])
    x, y = _to_axes(np.asarray(lat), np.asarray(lon))
    inside = (x >= 0) & (x <= 1) & (y >= 0) & (y <= CSS_H / CSS_W)
    people = z["people"][idx]
    return int(people[inside].sum()), int(people.sum())


def compose(shot: Path = SHOT, out_dir: Path | None = None) -> Path:
    """Put the figure together."""
    import geopandas as gpd
    from pyproj import Transformer

    style.apply()
    plt.rcParams.update({"figure.constrained_layout.use": False, "savefig.bbox": "standard"})
    im = plt.imread(shot)
    ratio = CSS_H / CSS_W
    w = diagram.WIDTH_MM
    foot = 16.0
    ph = w * ratio
    h = ph + foot
    fig = plt.figure(figsize=(w / 25.4, h / 25.4))
    ax = fig.add_axes((0, foot / h, 1, ph / h))
    ax.imshow(im, extent=(0, 1, 0, ratio), interpolation="lanczos")
    ax.set(xticks=[], yticks=[], xlim=(0, 1), ylim=(0, ratio))
    for s in ax.spines.values():
        s.set(visible=True, color=diagram.LINE, linewidth=0.6)
    halo = [pe.withStroke(linewidth=2.2, foreground="white")]
    to_wgs = Transformer.from_crs(25832, 4326, always_xy=True)

    # Flooded roads (0.30 m of water or more)
    g = np.load(ROOT / "outputs" / "network" / GROUP / "graph.npz")
    cut = np.load(ROOT / "outputs" / "network" / GROUP / "blocked.npz")[f"{LAYER}|hold"]
    nodes = g["nodes"]
    a, b = nodes[g["u"][cut]], nodes[g["v"][cut]]
    alon, alat = to_wgs.transform(a[:, 0], a[:, 1])
    blon, blat = to_wgs.transform(b[:, 0], b[:, 1])
    ax0, ay0 = _to_axes(np.array(alat), np.array(alon))
    bx0, by0 = _to_axes(np.array(blat), np.array(blon))
    segs = np.stack([np.column_stack([ax0, ay0]), np.column_stack([bx0, by0])], axis=1)
    inside = ((segs[..., 0] > -0.05) & (segs[..., 0] < 1.05)).all(axis=1)
    ax.add_collection(LineCollection(segs[inside], colors="white", linewidths=3.0, zorder=3))
    ax.add_collection(LineCollection(segs[inside], colors=ROAD_CUT, linewidths=1.6, zorder=4))

    # Hospitals
    f = gpd.read_file(ROOT / "outputs" / "infrastructure" / GROUP / "facilities.gpkg").to_crs(4326)
    hosp = f[f["cls"] == "hospital"]
    hx, hy = _to_axes(hosp.geometry.y.to_numpy(), hosp.geometry.x.to_numpy())
    keep = (hx > 0.02) & (hx < 0.98) & (hy > 0.02) & (hy < ratio - 0.02)
    ax.plot(hx[keep], hy[keep], marker="P", markersize=9, color="black", markeredgecolor="white",
            markeredgewidth=1.0, linestyle="", zorder=5)
    for x, y, name in zip(hx[keep], hy[keep], hosp["name"].to_numpy()[keep], strict=True):
        label = "Hospital\nRibnitz-Damgarten" if "Ribnitz" in str(name) else str(name)
        ax.text(x + 0.018, y, label, fontsize=7, va="center", ha="left", path_effects=halo,
                zorder=6)

    # Scale bar
    m_per_css = 2 * math.pi * 6378137 * math.cos(math.radians(LAT)) / 2**ZOOM / 256
    km5 = 5000 / (m_per_css * CSS_W)
    ax.plot([0.03, 0.03 + km5], [0.03, 0.03], color="black", linewidth=1.6, path_effects=halo)
    ax.text(0.03 + km5 / 2, 0.042, "5 km", ha="center", va="bottom", fontsize=7, path_effects=halo)

    # Legend
    handles = [
        Patch(facecolor=_css("acc-off"), label="Home dry, cut off from every hospital"),
        Patch(facecolor=_css("acc-late"), label="Home dry, hospital more than 10 min later"),
        Line2D([], [], color=ROAD_CUT, linewidth=1.8, label="Road cut (0.30 m of water or more)"),
        Line2D([], [], marker="P", markersize=7, color="black", linestyle="", label="Hospital"),
        Patch(facecolor=_css("flood-ramp").split(",")[2], label="New flooding"),
        Patch(facecolor="#dccfae", edgecolor="#8a6d2a", hatch="//////", linewidth=0.4,
              label="Land behind defences"),
        Line2D([], [], color="black", linewidth=1.1, label="Dike line"),
    ]
    plt.rcParams["hatch.linewidth"] = 0.4
    fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(0.0, 0.0), ncols=2,
               frameon=False, fontsize=7.2, handlelength=1.9, columnspacing=1.6, borderaxespad=0.3)
    return diagram.write(fig, "fig_access_example", out_dir)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--shot", type=Path, default=SHOT)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    print(compose(a.shot, a.out))
    inside, total = cut_off_in_frame()
    print(f"cut off from every hospital, {LAYER}: {inside:,} of {total:,} inhabitants in the frame "
          f"({inside / total:.0%})")
