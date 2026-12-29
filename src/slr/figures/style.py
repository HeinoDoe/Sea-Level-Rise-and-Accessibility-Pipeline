"""Font, sizes and colours that all figures share, so the thesis looks consistent."""

from __future__ import annotations

from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt

from slr.config import ROOT, load

FIGDIR = ROOT / load("paths")["outputs"]["figures"]

# Width of the text in the thesis, in inches. Figures have exactly this width.
TEXTWIDTH_IN = 6.1


def apply() -> None:
    """Set the font and the line style for the next figure."""
    mpl.rcParams.update(
        {
            "font.family": "serif",
            # Times, the font of the thesis.
            "font.serif": ["Times New Roman", "TeX Gyre Termes", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            # Keeps the text in the PDF sharp and searchable.
            "pdf.fonttype": 42,
            "font.size": 9,
            "axes.labelsize": 9,
            "axes.titlesize": 9,
            "legend.fontsize": 8,
            "xtick.labelsize": 8,
            "ytick.labelsize": 8,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "figure.constrained_layout.use": True,
            "savefig.dpi": 300,
            "savefig.bbox": "tight",
        }
    )


def figure(width_frac: float = 1.0, aspect: float = 0.62):
    """An empty figure with the width of the thesis text."""
    apply()
    w = TEXTWIDTH_IN * width_frac
    return plt.subplots(figsize=(w, w * aspect))


def save(fig, name: str) -> Path:
    """Save a figure as PDF in outputs/figures/."""
    FIGDIR.mkdir(parents=True, exist_ok=True)
    out = FIGDIR / f"{name}.pdf"
    fig.savefig(out)
    print(f"wrote {out.relative_to(ROOT)}")
    return out
