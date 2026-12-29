"""Figure in Chapter 7: one area in the four defence variants.

Puts four screenshots of the atlas side by side and adds titles, place names, a scale bar and a
legend. The colours are read from the style file of the atlas.

How the screenshots were made: layers ``ssp585_low_2150_q50__<variant>``, address
``#map=11/53.885/9.40``, browser window 700 x 480 pixels at scale 2.5, light mode, all panels and
place names hidden, saved as ``<variant>.png`` in one folder.

    python -m slr.figures.fig_protection_variants --shots DIR --lat 53.885 --lon 9.40 \
        --zoom 11 --css-width 700 [--out DIR]
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from slr.figures import diagram, style

VARIANTS = [
    ("closed", "Closed"),
    ("raw", "As in DGM1"),
    ("barriers_closed", "Barriers shut"),
    ("no_dikes", "Dikes removed"),
]
# Place names on the map: latitude, longitude.
PLACES = {
    "Itzehoe": (53.925, 9.515),
    "Wilster": (53.923, 9.375),
    "Brokdorf": (53.863, 9.318),
    "Krempe": (53.836, 9.488),
}
# Water depths of the legend in metres, as in the atlas.
STOPS = [0, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5]


def _css(name: str) -> str:
    """Read a colour from the style file of the atlas."""
    css = (Path(__file__).parents[1] / "portal" / "viewer.css").read_text(encoding="utf-8")
    return css.split(f"--{name}:")[1].split(";")[0].replace(" ", "")


def _ramp() -> list[str]:
    """The colours for the water depth, from shallow to deep."""
    return _css("flood-ramp").split(",")


def _pixel(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Position on the web map in pixels."""
    n = 256 * 2**zoom
    y = math.asinh(math.tan(math.radians(lat)))
    return (lon + 180) / 360 * n, (1 - y / math.pi) / 2 * n


def compose(
    shots: Path, lat: float, lon: float, zoom: int, css_width: int, out_dir: Path | None = None
) -> Path:
    """Put the figure together."""
    style.apply()
    plt.rcParams.update({"figure.constrained_layout.use": False, "savefig.bbox": "standard"})
    ims = [plt.imread(shots / f"{v}.png") for v, _ in VARIANTS]
    ratio = ims[0].shape[0] / ims[0].shape[1]
    w = diagram.WIDTH_MM
    pw, gap, title, foot = (w - 4) / 2, 4.0, 5.5, 17.0
    ph = pw * ratio
    h = 2 * (ph + title) + gap / 2 + foot
    fig = plt.figure(figsize=(w / 25.4, h / 25.4))
    m_per_css = 2 * math.pi * 6378137 * math.cos(math.radians(lat)) / 2**zoom / 256
    km5 = 5000 / (m_per_css * css_width)  # length of 5 km in the panel
    for k, ((_, name), im) in enumerate(zip(VARIANTS, ims, strict=True)):
        x = (k % 2) * (pw + gap)
        y = h - title - ph - (k // 2) * (ph + title + gap / 2)
        ax = fig.add_axes((x / w, y / h, pw / w, ph / h))
        ax.imshow(im, extent=(0, 1, 0, ratio), interpolation="lanczos")
        ax.set(xticks=[], yticks=[])
        for s in ax.spines.values():
            s.set(visible=True, color=diagram.LINE, linewidth=0.6)
        ax.set_title(f"({'abcd'[k]}) {name}", fontsize=8.5, loc="left", pad=3, style="italic")
        halo = [pe.withStroke(linewidth=2.0, foreground="white")]
        cx, cy = _pixel(lat, lon, zoom)
        for place, at in PLACES.items():
            px, py = _pixel(*at, zoom)
            ax.text(
                0.5 + (px - cx) / css_width,
                ratio / 2 - (py - cy) / css_width,
                place,
                ha="center",
                va="center",
                fontsize=6.5,
                color="black",
                path_effects=halo,
            )
        if k == 0:
            ax.plot(
                [0.04, 0.04 + km5], [0.035, 0.035], color="black", linewidth=1.6, path_effects=halo
            )
            ax.text(
                0.04 + km5 / 2,
                0.05,
                "5 km",
                ha="center",
                va="bottom",
                fontsize=7,
                path_effects=halo,
            )
    # Legend
    cax = fig.add_axes((1.2 / w, 8.2 / h, 48 / w, 2.6 / h))
    cmap = LinearSegmentedColormap.from_list("flood", _ramp())
    cax.imshow(np.linspace(0, 1, 256)[None, :], aspect="auto", cmap=cmap, extent=(0, 1, 0, 1))
    n = len(STOPS) - 1
    pos = {0: "0", 0.5: "0.5", 1: "1", 2: "2", 2.5: "2.5+"}
    cax.set_xticks([STOPS.index(s) / n for s in pos], list(pos.values()))
    cax.set_yticks([])
    cax.tick_params(length=2, labelsize=7, colors=diagram.INK)
    cax.set_title("Depth of new flooding in m", fontsize=7.5, loc="left", pad=3)
    for s in cax.spines.values():
        s.set(visible=True, color=diagram.LINE, linewidth=0.5)
    handles = [
        Patch(
            facecolor="#dccfae",
            edgecolor="#8a6d2a",
            hatch="//////",
            linewidth=0.4,
            label="Land behind defences",
        ),
        Patch(facecolor=_css("water-today"), edgecolor=diagram.LINE, linewidth=0.4,
              label="Water today"),
        Line2D([], [], color="black", linewidth=1.1, label="Dike line"),
        Line2D(
            [], [], color="black", linewidth=1.1, linestyle=(0, (4, 2)), label="Dike line removed"
        ),
        Line2D(
            [],
            [],
            marker="o",
            linestyle="",
            markerfacecolor="white",
            markeredgecolor="black",
            markersize=5,
            label="Storm-surge barrier open",
        ),
        Line2D(
            [],
            [],
            marker="o",
            linestyle="",
            color="black",
            markersize=5,
            label="Storm-surge barrier shut",
        ),
    ]
    plt.rcParams["hatch.linewidth"] = 0.4
    fig.legend(
        handles=handles,
        loc="upper right",
        bbox_to_anchor=(1.0, (foot - 1.5) / h),
        ncols=2,
        frameon=False,
        fontsize=7.2,
        handlelength=1.9,
        columnspacing=1.4,
        borderaxespad=0,
    )
    return diagram.write(fig, "fig_protection_variants", out_dir)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--zoom", type=int, required=True)
    p.add_argument("--css-width", type=int, required=True)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    compose(a.shots, a.lat, a.lon, a.zoom, a.css_width, a.out)
