"""Table in Chapter 7: results with 10 m cells and with 1 m cells.

Reads outputs/detail/coast/resolution.csv, which is written by
``python -m slr.cli detail-resolution``, and adds up all compartments.

    python -m slr.figures.tab_resolution [--out DIR]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from slr.config import ROOT, load

CSV = ROOT / "outputs" / "detail" / "coast" / "resolution.csv"
NAME = "resolution.tex"


def _layer(lid: str, labels: dict[str, str]) -> str:
    """Readable name of a layer, e.g. "SSP5-8.5 2150"."""
    parts = lid.split("__")[0].split("_")
    if parts[0] == "present":
        return "Today"
    year = next(p for p in parts if p.isdigit())
    sid = "_".join(parts[: parts.index(year)])
    label = labels.get(sid, sid)
    return f"{'High-end' if 'high-end' in label.lower() else label} {year}"


def _km(v: float) -> str:
    """Area in km2 as text: one decimal below 100, none above."""
    return f"{v:,.1f}" if v < 100 else f"{v:,.0f}"


def _ppl(v: float) -> str:
    """Number of people as text, rounded to 10 below 1,000 and to 100 above."""
    return f"{round(v, -1 if v < 1000 else -2):,.0f}"


def table(cfg: dict) -> str:
    """The table as LaTeX code."""
    import pandas as pd

    tot = pd.read_csv(CSV).groupby("layer", sort=False).sum(numeric_only=True)
    labels = {s["id"]: s["label"] for s in cfg["scenarios"]}
    rows = [
        f"    {_layer(lid, labels)} & {_km(r.fl10)} & {_km(r.fl1)} & {_km(r.both)} & "
        f"{_km(r.iso10)} & {_km(r.iso1)} & {_ppl(r.pfl10)} & {_ppl(r.pfl1)} \\\\"
        for lid, r in tot.iterrows()
    ]
    return "\n".join([
        "% Written by src/slr/figures/tab_resolution.py - do not edit by hand.",
        r"\begin{table}[htbp]",
        r"  \centering",
        r"  \caption{Effect of resolution: the model at 10\,m and at 1\,m, counted on the same "
        r"cells. Median, variant \emph{Closed}. Areas in km$^2$; \emph{both}: new flooding at "
        r"both resolutions. Inhabitants in new flooding, census 2022.}",
        r"  \label{tab:results-resolution}",
        r"  \small",
        r"  \begin{tabular}{@{}lrrrrrrr@{}}",
        r"    \toprule",
        r"     & \multicolumn{3}{c}{New flooding} & \multicolumn{2}{c}{Behind defences} "
        r"& \multicolumn{2}{c}{Inhabitants} \\",
        r"    \cmidrule(lr){2-4}\cmidrule(lr){5-6}\cmidrule(l){7-8}",
        r"    Layer & 10\,m & 1\,m & both & 10\,m & 1\,m & 10\,m & 1\,m \\",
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
