"""Figure in Chapter 5: how a home gets its access class (flow chart, left to right).

    python -m slr.figures.fig_access_classes [--out DIR]
"""

from __future__ import annotations

from pathlib import Path

from slr.config import load
from slr.figures import diagram

# Colours of the classes, as in the access maps.
CLASS = {
    "Home flooded": "#b9d3ec",
    "Not counted": "#ffffff",
    "Cut off": "#f3c9c4",
    "Delayed": "#f8dfb8",
    "Unaffected": "#ececec",
}


def build(out_dir: Path | None = None) -> Path:
    """Draw the four questions from left to right. The delay limit comes from the settings."""
    minutes = f"{load('prototype')['network']['delay_report_min']:g}"
    questions = [  # question, the answer that leads to the class below, class
        ("Home\nflooded?", "yes", "Home flooded"),
        ("Service\nreached today?", "no", "Not counted"),
        ("Service still\nreachable?", "no", "Cut off"),
        (f"More than\n{minutes} min longer?", "yes", "Delayed"),
    ]
    other = {"yes": "no", "no": "yes"}
    c = diagram.Canvas(52)
    prev = c.box(10, 38, 18, 12, "Home", "inhabited\ncensus cell", "data", size=7.2)
    x, last = 32, ""
    for q, answer, cls in questions:
        d = c.diamond(x, 38, 23.5, 19, q, size=6.3)
        mid = (prev.side("r")[0] + d.side("l")[0]) / 2
        c.arrow(prev.side("r"), d.side("l"), label=other.get(last, ""), at=(mid, 40.5))
        b = c.box(x, 10, 24, 9, cls, size=7.2, fill=CLASS[cls])
        c.arrow(d.side("b"), b.side("t"), label=answer, at=(x + 2.6, 23), ha="left")
        prev, last, x = d, answer, x + 28
    end = c.box(141, 38, 17, 10, "Unaffected", size=7.0, fill=CLASS["Unaffected"])
    mid = (prev.side("r")[0] + end.side("l")[0]) / 2
    c.arrow(prev.side("r"), end.side("l"), label=other[last], at=(mid, 40.5))
    return diagram.write(c.fig, "fig_access_classes", out_dir)


if __name__ == "__main__":
    diagram.main(build)
