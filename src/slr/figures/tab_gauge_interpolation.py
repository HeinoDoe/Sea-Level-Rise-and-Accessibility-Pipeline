"""Table: how well does the interpolation between the gauges fit along the Elbe?

The model calculates the water level between the gauges with the straight distance. In a river,
the tide changes along the river instead. This table compares both at the point halfway between
two neighbouring gauges:

- along the river: the mean of the two gauges
- in the model: the interpolated water level of the compartment

It also shows how much of the model value comes from gauges on other waters. Today's mean high
water is used, in m NHN.

    python -m slr.figures.tab_gauge_interpolation [--out DIR]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from slr.config import ROOT, load

COMPARTMENTS = ("elbe_hamburg", "elbe_mouth")
NAME = "gauge_interpolation.tex"


def river_km() -> dict[str, float]:
    """River kilometre of each gauge, from the newest download."""
    snaps = sorted((ROOT / load("paths")["inputs"]["tide_gauges_raw"]).glob("pegelonline_*.json"))
    stations = json.loads(snaps[-1].read_text(encoding="utf-8"))
    return {s["uuid"]: s["km"] for s in stations if s.get("km") is not None}


def midpoints(region: str, cfg: dict, km: dict[str, float]) -> dict[tuple[str, str], tuple]:
    """Compare both values for every pair of neighbouring Elbe gauges in one compartment.

    Returns per pair: kilometre of both gauges, level along the river, level in the model (both
    in m NHN) and the share of other waters.
    """
    import numpy as np
    from rasterio.transform import from_origin

    from slr import sealevel
    from slr.prototype import _gauges

    reg = cfg["regions"][region]
    sc = cfg["sea_surface"]
    left, bottom, right, top = (float(v) for v in reg["bounds"])
    res = float(cfg["grid"]["compute_res_m"])
    transform = from_origin(left, top, res, res)
    shape = (int(round((top - bottom) / res)), int(round((right - left) / res)))

    g = _gauges(tuple(reg["bounds"]), sc["gauge_margin_m"], reg["sea"])
    xy = np.column_stack([g.geometry.x, g.geometry.y])
    base = g["base_level_m"].to_numpy()
    other = (g["water"].str.upper() != "ELBE").to_numpy()

    elbe = g[(g["water"].str.upper() == "ELBE") & g["uuid"].isin(km)].copy()
    elbe["km"] = elbe["uuid"].map(km)
    elbe = elbe.sort_values("km")

    out = {}
    for (_, a), (_, b) in zip(elbe.iterrows(), elbe.iloc[1:].iterrows(), strict=False):
        mx = (a.geometry.x + b.geometry.x) / 2
        my = (a.geometry.y + b.geometry.y) / 2
        if not (left < mx < right and bottom < my < top):
            continue
        row, col = int((top - my) / res), int((mx - left) / res)
        idw = float(sealevel.idw_at(xy, base, transform, shape, sc["idw_power"],
                                    sc["coarse_res_m"], np.array([row]), np.array([col]))[0])
        # Share of the gauges on other waters.
        d2 = (xy[:, 0] - mx) ** 2 + (xy[:, 1] - my) ** 2
        w = 1.0 / np.maximum(d2, 1.0) ** (sc["idw_power"] / 2.0)
        share = float(w[other].sum() / w.sum())
        along = (a["base_level_m"] + b["base_level_m"]) / 2
        out[(a["station"], b["station"])] = (a["km"], b["km"], along, idw, share)
    return out


def _name(station: str) -> str:
    """Name of a gauge as it is written in the table."""
    return station.title().replace("St. Pauli", "St.~Pauli").replace(" Up", "")


def table(cfg: dict) -> str:
    """The table as LaTeX code."""
    km = river_km()
    per = {r: midpoints(r, cfg, km) for r in COMPARTMENTS}
    pairs = sorted({p for m in per.values() for p in m}, key=lambda p: min(
        m[p][0] for m in per.values() if p in m))

    def cell(region: str, pair: tuple[str, str]) -> str:
        if pair not in per[region]:
            return "--"
        *_, along, idw, share = per[region][pair]
        diff = f"{idw - along:+.2f}"
        diff = "0.00" if diff in ("+0.00", "-0.00") else diff.replace("-", "$-$")
        return f"{diff} ({share * 100:.0f}\\,\\%)"

    rows = []
    for pair in pairs:
        ka, kb, along, *_ = next(m[pair] for m in per.values() if pair in m)
        cells = " & ".join(cell(r, pair) for r in COMPARTMENTS)
        rows.append(f"    {_name(pair[0])} -- {_name(pair[1])} & {ka:.0f}--{kb:.0f} & "
                    f"{along:.2f} & {cells}" + r" \\")
    # German names as in the thesis, with "and". Split into two lines to fit on the page.
    names = [cfg["regions"][r]["label_de"].replace(" und ", " and ").replace(" bis ", " to ")
             for r in COMPARTMENTS]
    labels = " & ".join(r"\shortstack[r]{" + s.replace(" and ", r"\\and ") + "}" for s in names)
    return "\n".join([
        "% Written by src/slr/figures/tab_gauge_interpolation.py - do not edit by hand.",
        r"\begin{table}[htbp]",
        r"  \centering",
        r"  \caption{Today's water level (MThw, m NHN) halfway between neighbouring Elbe gauges: "
        r"along the river (mean of the two gauges) and the difference of the model's "
        r"straight-line interpolation to it in m, per compartment. In brackets the share of the "
        r"weight from gauges on other waters. River kilometres from PEGELONLINE.}",
        r"  \label{tab:gauge-interpolation}",
        r"  \small",
        r"  \begin{tabular}{@{}llrrr@{}}",
        r"    \toprule",
        r"    Gauges & Elbe-km & \shortstack[r]{Along\\river} & " + labels + r" \\",
        r"    \midrule",
        *rows,
        r"    \bottomrule",
        r"  \end{tabular}",
        r"\end{table}",
        "",
    ])


def main() -> None:
    """Write the table to outputs/tables/ or to the folder given with --out."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=ROOT / load("paths")["outputs"]["tables"])
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / NAME
    path.write_text(table(load("prototype")), encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
