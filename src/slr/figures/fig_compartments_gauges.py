"""Figure in Chapter 3: map of the 14 compartments and the tide gauges.

The compartments come from config/prototype.yml and the gauges from data/interim/tide_gauges/.
Land, borders and lakes come from Natural Earth (data/raw/basemap/) and are only background.

    python -m slr.figures.fig_compartments_gauges [--out DIR]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import geopandas as gpd
import matplotlib.patheffects as pe
import yaml
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

from slr.config import ROOT
from slr.figures import style

GROUP = "northern_germany"
CRS = "EPSG:25832"
# Area of the map in metres (EPSG:25832): left, bottom, right, top.
FRAME = (300_000, 5_838_000, 895_000, 6_135_000)

SEA_COLOUR = {"north_sea": "#1f5f8b", "baltic": "#2a8c7e"}
SEA_LABEL = {"north_sea": "North Sea (MThw)", "baltic": "Baltic (MW)"}
WATER = "#eef3f7"
LAND_DE = "#e6e4df"
LAND_OTHER = "#f3f2ef"

# Gauges with a name on the map: name in the data, name on the map, position of the text.
LABELLED_GAUGES = {
    "LIST AUF SYLT": ("List", (4, 2)),
    "WEHR GEESTHACHT UP": ("Geesthacht weir", (4, -4)),
    "HAMBURG ST. PAULI": ("Hamburg", (-4, 5)),
    "CUXHAVEN STEUBENHÖFT": ("Cuxhaven", (-4, 4)),
    "GROSSE WESERBRÜCKE": ("Bremen", (4, -4)),
    "EMDEN NEUE SEESCHLEUSE": ("Emden", (-4, -4)),
    "HELGOLAND BINNENHAFEN": ("Helgoland", (-4, 3)),
    "SCHLEIMÜNDE SP": ("Schleimünde", (4, 3)),
    "KIEL-HOLTENAU": ("Kiel", (-4, -3)),
    "WARNEMÜNDE": ("Warnemünde", (-3, 5)),
    "ANKLAM": ("Anklam", (4, -3)),
}

# Position of the number of each compartment: corner of the box and distance.
NUMBER_AT = {
    "ems_dollart": ("ll", (6, 6)),
    "ostfriesland": ("ul", (6, -6)),
    "weser_bremen": ("ll", (6, 6)),
    "elbe_mouth": ("ul", (6, -6)),
    "elbe_hamburg": ("lr", (-6, 6)),
    "dithmarschen": ("ul", (6, -6)),
    "helgoland": ("ll", (-3, -3)),
    "nordfriesland": ("ul", (6, -6)),
    "flensburg_schlei": ("ur", (-6, -6)),
    "kiel_fehmarn": ("ur", (-6, -6)),
    "luebeck_wismar": ("ll", (6, 6)),
    "rostock_darss": ("ul", (6, -6)),
    "ruegen": ("ur", (-6, -6)),
    "usedom_haff": ("lr", (-6, 6)),
}


def _compartments() -> list[tuple[str, dict]]:
    """Names and settings of the compartments, in the order of the settings file."""
    cfg = yaml.safe_load((ROOT / "config" / "prototype.yml").read_text(encoding="utf-8"))
    return [(name, cfg["regions"][name]) for name in cfg["groups"][GROUP]["regions"]]


def _basemap() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Countries, borders of the German states and lakes."""
    base = ROOT / "data" / "raw" / "basemap"
    left, bottom, right, top = FRAME
    frame = gpd.GeoSeries.from_xy([left, right], [bottom, top], crs=CRS).to_crs(4326).total_bounds
    bbox = (frame[0] - 1, frame[1] - 1, frame[2] + 1, frame[3] + 1)

    def read(name: str) -> gpd.GeoDataFrame:
        return gpd.read_file(f"zip://{base / (name + '.zip')}", bbox=bbox).to_crs(CRS)

    countries = read("ne_10m_admin_0_countries")
    states = read("ne_10m_admin_1_states_provinces_lines")
    states = states[states["ADM0_NAME"] == "Germany"] if "ADM0_NAME" in states else states
    lakes = read("ne_10m_lakes")
    return countries, states, lakes


def _corner(bounds: list[float], where: str) -> tuple[float, float]:
    """Position of one corner of a compartment, e.g. "ul" = upper left."""
    left, bottom, right, top = bounds
    return ({"l": left, "r": right}[where[1]], {"l": bottom, "u": top}[where[0]])


def build(out_dir: Path | None = None) -> Path:
    """Draw the map."""
    gauge_file = ROOT / "data" / "interim" / "tide_gauges" / "base_levels.gpkg"
    gauges = gpd.read_file(gauge_file).to_crs(CRS)
    gauges["sea"] = gauges["regime"].map({"tidal": "north_sea", "non_tidal": "baltic"})
    countries, states, lakes = _basemap()

    left, bottom, right, top = FRAME
    fig, ax = style.figure(width_frac=1.0, aspect=(top - bottom) / (right - left))
    ax.set_facecolor(WATER)
    is_de = countries["ADM0_A3"] == "DEU"
    countries[~is_de].plot(ax=ax, color=LAND_OTHER, edgecolor="#b9b6ae", linewidth=0.4)
    countries[is_de].plot(ax=ax, color=LAND_DE, edgecolor="#9a968c", linewidth=0.5)
    states.plot(ax=ax, color="#a9a59b", linewidth=0.4, linestyle=(0, (3, 2)))
    lakes.plot(ax=ax, color=WATER, linewidth=0)

    halo = [pe.withStroke(linewidth=2.2, foreground="white")]
    for number, (name, region) in enumerate(_compartments(), start=1):
        b = region["bounds"]
        colour = SEA_COLOUR[region["sea"]]
        ax.add_patch(Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fill=True,
                               facecolor=colour, alpha=0.07, edgecolor="none", zorder=3))
        ax.add_patch(Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fill=False,
                               edgecolor=colour, linewidth=0.9, zorder=4))
        where, offset = NUMBER_AT.get(name, ("ul", (6, -6)))
        ax.annotate(str(number), _corner(b, where), xytext=offset, textcoords="offset points",
                    ha="left" if offset[0] > 0 else "right",
                    va="bottom" if offset[1] > 0 else "top",
                    fontsize=7.5, fontweight="bold", color=colour, zorder=6, path_effects=halo)

    for sea, colour in SEA_COLOUR.items():
        g = gauges[gauges["sea"] == sea]
        ax.scatter(g.geometry.x, g.geometry.y, s=9, color=colour, edgecolor="white",
                   linewidth=0.4, zorder=5)

    names = set(gauges["station"])
    for station, (label, offset) in LABELLED_GAUGES.items():
        if station not in names:
            print(f"gauge not found, label skipped: {station}")
            continue
        p = gauges.loc[gauges["station"] == station].geometry.iloc[0]
        ax.annotate(label, (p.x, p.y), xytext=offset, textcoords="offset points",
                    ha="left" if offset[0] >= 0 else "right", va="center",
                    fontsize=6.5, zorder=6, path_effects=halo)

    # Scale bar of 100 km, lower left
    x0, y0 = left + 15_000, bottom + 15_000
    ax.plot([x0, x0 + 100_000], [y0, y0], color="black", linewidth=1.2, zorder=6)
    for x in (x0, x0 + 50_000, x0 + 100_000):
        ax.plot([x, x], [y0, y0 + 3_000], color="black", linewidth=0.8, zorder=6)
    for km in (0, 50, 100):
        ax.text(x0 + km * 1_000, y0 + 5_000, f"{km} km" if km == 100 else str(km),
                ha="center", va="bottom", fontsize=6.5, zorder=6)

    handles = [Patch(facecolor="none", edgecolor=SEA_COLOUR[s], linewidth=0.9,
                     label=f"Compartment, {SEA_LABEL[s].split(' (')[0]}") for s in SEA_COLOUR]
    handles += [Line2D([], [], marker="o", linestyle="none", markersize=3.5,
                       markerfacecolor=SEA_COLOUR[s], markeredgecolor="white",
                       label=f"Tide gauge, {SEA_LABEL[s]}") for s in SEA_COLOUR]
    ax.legend(handles=handles, loc="lower right", frameon=True, framealpha=0.95,
              edgecolor="#cccccc", fontsize=6.5)

    ax.set_xlim(left, right)
    ax.set_ylim(bottom, top)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_linewidth(0.5)

    name = "fig_compartments_gauges"
    if out_dir is None:
        return style.save(fig, name)
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_dir / f"{name}.pdf")
    fig.savefig(out_dir / f"{name}.png", dpi=200)
    print(f"wrote {out_dir / name}.pdf and .png")
    return out_dir / f"{name}.pdf"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="write a preview here instead of outputs/figures/")
    build(parser.parse_args().out)
