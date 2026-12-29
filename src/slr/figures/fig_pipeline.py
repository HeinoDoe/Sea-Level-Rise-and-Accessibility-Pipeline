"""Figure in Chapter 4: the steps of the flood model, numbered, with their input data (diagram).

    python -m slr.figures.fig_pipeline [--out DIR]
"""

from __future__ import annotations

from pathlib import Path

from slr.figures import diagram

LINE = "#3d6fa8"  # outlines and arrows
FILL = {"step": "#ffffff", "key": "#dce8f4", "data": "#f3f1ec"}
STEPS = [  # title, text, section of Chapter 4, colour, input data
    ("Terrain preparation", "10 m blocks: highest point and mean", "4.2", "step", "Terrain (DGM1)"),
    ("Water surface", "gauge level + AR6 rise, interpolated", "4.3", "key", "Gauges, AR6"),
    ("Sea and today's water", "what is wet already today", "4.4", "step", "OSM water"),
    ("Defence line rebuilt", "structures closed, gaps sealed", "4.5", "step", "OSM structures"),
    ("Connectivity and depth", "can the sea reach the cell, how deep?", "4.6", "step", ""),
    ("Variants, 1 m, uncertainty", "four defence cases, 1 m tiles, probability", "4.7\u20134.9",
     "step", "Dike lines"),
]


def build(out_dir: Path | None = None) -> Path:
    """Draw the six steps from top to bottom, with the input data and the sections."""
    c = diagram.Canvas(104, line=LINE)
    c.text(14, 102, "INPUT", size=6.6)
    y, prev = 96, None
    for k, (title, text, section, kind, data) in enumerate(STEPS, 1):
        b = c.box(75, y, 74, 11, title, text, size=7.6, fill=FILL[kind])
        c.number(33, y, k)
        word = "Sections" if "\u2013" in section else "Section"
        c.text(118, y, f"{word} {section}", ha="left")
        if data:
            c.box(14, y, 24, 7, data, size=6.4, fill=FILL["data"])
            c.arrow((26, y), (30.6, y))
        if prev:
            c.arrow(prev.side("b"), b.side("t"))
        prev, y = b, y - 15
    out = c.box(75, 4.5, 74, 7, "Flood layers  \u2192  Chapter 5 exposure, Chapter 6 atlas",
                size=7.4, fill=FILL["data"])
    c.arrow(prev.side("b"), out.side("t"))
    return diagram.write(c.fig, "fig_pipeline", out_dir)


if __name__ == "__main__":
    diagram.main(build)
