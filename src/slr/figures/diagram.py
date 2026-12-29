"""Draws boxes and arrows for the diagrams of the thesis.

All positions are in millimetres, and the drawing is as wide as the text of the thesis. So the
font size here is the font size in print.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch, Polygon

from slr.figures import style

WIDTH_MM = 150.0  # width of the text in the thesis
INK, MUTED, LINE = "#1f2429", "#59636c", "#6b757e"
FILL = {
    "data": "#eceae5",  # input data and saved results
    "step": "#dce8f4",  # a step of the code
    "key": "#b9d3ec",  # the most important step
    "out": "#ffffff",
}


@dataclass
class Box:
    """A box: centre (x, y), width and height in mm."""
    x: float
    y: float
    w: float
    h: float

    def side(self, where: str, shift: float = 0.0) -> tuple[float, float]:
        """Middle of one side (l, r, t, b), where an arrow can start or end."""
        return {
            "l": (self.x - self.w / 2, self.y + shift),
            "r": (self.x + self.w / 2, self.y + shift),
            "t": (self.x + shift, self.y + self.h / 2),
            "b": (self.x + shift, self.y - self.h / 2),
        }[where]


class Canvas:
    """The drawing. The methods add boxes, diamonds, arrows, frames and text."""
    def __init__(self, height_mm: float, line: str = LINE):
        """An empty drawing with the width of the thesis text and the given height in mm.

        ``line`` is the colour of the outlines and arrows.
        """
        self.line = line
        style.apply()
        plt.rcParams.update({"figure.constrained_layout.use": False, "savefig.bbox": "standard"})
        self.fig = plt.figure(figsize=(WIDTH_MM / 25.4, height_mm / 25.4))
        self.ax = self.fig.add_axes((0, 0, 1, 1))
        self.ax.set(xlim=(0, WIDTH_MM), ylim=(0, height_mm))
        self.ax.axis("off")

    def box(self, x, y, w, h, title, text="", kind="step", size=8.0, fill=None) -> Box:
        """A rounded box with a bold title and an optional text below it.

        The colour comes from ``kind``, or from ``fill`` if it is given.
        """
        self.ax.add_patch(
            FancyBboxPatch(
                (x - w / 2, y - h / 2),
                w,
                h,
                boxstyle="round,pad=0,rounding_size=1.2",
                facecolor=fill or FILL[kind],
                edgecolor=self.line,
                linewidth=0.7,
                zorder=2,
            )
        )
        lines = text.count("\n") + 1 if text else 0
        up = lines * 1.55 if text else 0
        self.ax.text(
            x,
            y + up,
            title,
            ha="center",
            va="center",
            fontsize=size,
            fontweight="bold",
            color=INK,
            zorder=3,
            linespacing=1.15,
        )
        if text:
            below = y + up - 2.0 - 1.45 * title.count("\n")
            self.ax.text(
                x,
                below,
                text,
                ha="center",
                va="top",
                fontsize=size - 1.2,
                color=INK,
                zorder=3,
                linespacing=1.2,
            )
        return Box(x, y, w, h)

    def diamond(self, x, y, w, h, text, size=8.0) -> Box:
        """A diamond for a question."""
        self.ax.add_patch(
            Polygon(
                [(x - w / 2, y), (x, y + h / 2), (x + w / 2, y), (x, y - h / 2)],
                facecolor=FILL["step"],
                edgecolor=self.line,
                linewidth=0.7,
                zorder=2,
            )
        )
        self.ax.text(
            x,
            y,
            text,
            ha="center",
            va="center",
            fontsize=size,
            color=INK,
            zorder=3,
            linespacing=1.15,
        )
        return Box(x, y, w, h)

    def arrow(self, *points, label="", at=None, dashed=False, ha="center") -> None:
        """An arrow through the given points. The head is at the last point."""
        ls = (0, (3, 2)) if dashed else "-"
        for a, b in zip(points[:-2], points[1:-1], strict=True):
            self.ax.plot(
                [a[0], b[0]],
                [a[1], b[1]],
                color=self.line,
                linewidth=0.9,
                linestyle=ls,
                zorder=1,
                solid_capstyle="round",
            )
        self.ax.add_patch(
            FancyArrowPatch(
                points[-2],
                points[-1],
                arrowstyle="-|>",
                mutation_scale=7,
                color=self.line,
                linewidth=0.9,
                linestyle=ls,
                zorder=1,
                shrinkA=0,
                shrinkB=0,
            )
        )
        if label:
            x, y = at or ((points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2)
            self.text(x, y, label, ha=ha)

    def frame(self, x0, y0, x1, y1, label="") -> None:
        """A dashed frame around several boxes."""
        self.ax.add_patch(
            FancyBboxPatch(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                boxstyle="round,pad=0,rounding_size=1.8",
                facecolor="#f7f8f9",
                edgecolor=self.line,
                linewidth=0.7,
                linestyle=(0, (4, 2.5)),
                zorder=0,
            )
        )
        if label:
            self.text(x0 + 2.2, y1 - 2.8, label, ha="left")

    def number(self, x, y, n, color="#1c5cab") -> None:
        """A filled circle with a white number, to count the steps."""
        self.ax.add_patch(Circle((x, y), 2.4, facecolor=color, edgecolor="none", zorder=5))
        self.ax.text(x, y, str(n), ha="center", va="center", fontsize=7, color="white",
                     fontweight="bold", zorder=6)

    def text(self, x, y, s, ha="center", size=6.8, **kw) -> None:
        """Small grey text."""
        self.ax.text(
            x, y, s, ha=ha, va="center", fontsize=size, color=MUTED, zorder=4, linespacing=1.2, **kw
        )


def write(fig, name: str, out_dir: Path | None) -> Path:
    """Save the figure in outputs/figures/, or as a preview (PDF and PNG) in ``out_dir``."""
    if out_dir is None:
        return style.save(fig, name)
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_dir / f"{name}.png", dpi=220)
    fig.savefig(out_dir / f"{name}.pdf")
    print(f"preview {out_dir / name}.pdf")
    return out_dir / f"{name}.pdf"


def main(build) -> None:
    """Run a figure script from the command line."""
    p = argparse.ArgumentParser(description=build.__doc__)
    p.add_argument("--out", type=Path, help="Preview folder instead of outputs/figures/")
    build(p.parse_args().out)
