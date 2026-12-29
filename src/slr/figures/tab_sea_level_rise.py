"""Table in Chapter 7: sea-level rise at the tide gauges for each scenario and year.

Reads the rise of every gauge from the results of the compartments. Each cell of the table shows
the range over all gauges for the median, and in brackets the range from the lowest 17th to the
highest 83rd percentile.

    python -m slr.figures.tab_sea_level_rise [--out DIR]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from slr.config import ROOT, load

GROUP = "northern_germany"
NAME = "sea_level_rise.tex"


def rises(cfg: dict) -> dict[str, list[float]]:
    """Rise in metres for each layer. Only gauges inside the compartments."""
    out: dict[str, list[float]] = {}
    for region in cfg["groups"][GROUP]["regions"]:
        path = ROOT / cfg["web"]["out_dir"].format(region=region) / "web" / "manifest.json"
        man = json.loads(path.read_text(encoding="utf-8"))
        inside = [g["inside"] for g in man["gauges"]]
        for lay in man["layers"]:
            if lay["variant"] != "closed" or "rise_m" not in lay.get("stats", {}):
                continue
            vals = [r for r, k in zip(lay["stats"]["rise_m"], inside, strict=True) if k]
            out.setdefault(lay["base_id"], []).extend(vals)
    return out


def table(cfg: dict) -> str:
    """The table as LaTeX code."""
    r = rises(cfg)
    years = cfg["years"]
    q_lo, q_hi = (f"q{round(q * 100)}" for q in (min(cfg["quantiles"]), max(cfg["quantiles"])))

    def cell(sid: str, y: int) -> str:
        mid, lo, hi = (r.get(f"{sid}_{y}_{q}") for q in ("q50", q_lo, q_hi))
        if not mid:
            return "--"
        text = f"{min(mid):.2f}--{max(mid):.2f}"
        return f"{text} ({min(lo):.2f}--{max(hi):.2f})" if lo and hi else text

    rows = [f"    {s['label']} & " + " & ".join(cell(s["id"], y) for y in years) + r" \\"
            for s in cfg["scenarios"] if s["id"] != "present"]
    return "\n".join([
        "% Written by src/slr/figures/tab_sea_level_rise.py - do not edit by hand.",
        r"\begin{table}[htbp]",
        r"  \centering",
        r"  \caption{Sea-level rise at the tide gauges in m, AR6 without background vertical land "
        r"movement, relative to the reference period of each gauge. Range over the gauges inside "
        r"the compartments: median, likely range (17th to 83rd percentile) in brackets.}",
        r"  \label{tab:results-sea-level}",
        r"  \small",
        r"  \begin{tabular}{@{}l" + "r" * len(years) + "@{}}",
        r"    \toprule",
        "    Scenario & " + " & ".join(str(y) for y in years) + r" \\",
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
