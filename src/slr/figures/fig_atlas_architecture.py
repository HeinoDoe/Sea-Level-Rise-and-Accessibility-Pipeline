"""Figure in Chapter 6: how the atlas is built (diagram, left to right).

    python -m slr.figures.fig_atlas_architecture [--out DIR]
"""

from __future__ import annotations

from pathlib import Path

from slr.figures import diagram


def build(out_dir: Path | None = None) -> Path:
    """Draw the results of the model, the server, the browser and the readers."""
    c = diagram.Canvas(62)
    c.text(14, 59, "PIPELINE OUTPUT")
    c.text(140, 59, "READER")
    ras = c.box(14, 44, 26, 14, "Model rasters", "flood depth, land\nbehind defences", "data",
                size=7.2)
    vec = c.box(14, 13, 26, 14, "Vector data", "dike lines, barriers,\nfacilities", "data",
                size=7.2)
    c.frame(35, 3, 87, 60)
    c.text(37.5, 57, "SERVER", ha="left")
    til = c.box(61, 47, 44, 12, "Image tiles", "zoom 7 to 12, cut in advance", size=7.2)
    srv = c.box(61, 30, 44, 12, "Map server", "zoom 13 to 18, on request", size=7.2)
    sta = c.box(61, 13, 44, 12, "Static files", "page, dike lines, background map", size=7.2)
    bro = c.box(110, 30, 30, 22, "Browser",
                "Leaflet: colours the\ntiles, depth filter,\nGerman and English", "key", size=7.2)

    c.arrow(ras.side("r", 3), til.side("l"))
    c.arrow(ras.side("r", -3), (32, 41), (32, 30), srv.side("l"))
    c.arrow(vec.side("r"), sta.side("l"))
    c.arrow(til.side("r"), (91, 47), (91, 36), (95, 36))
    c.arrow(srv.side("r"), bro.side("l"))
    c.arrow(sta.side("r"), (91, 13), (91, 24), (95, 24))
    for y, reader in [(46, "Academic\nreaders"), (30, "Planners,\nauthorities"),
                      (14, "Interested\npublic")]:
        b = c.box(140, y, 18, 10, reader, "", "out", size=6.8)
        if y == 30:
            c.arrow(bro.side("r"), b.side("l"))
        else:
            c.arrow(bro.side("r"), (128, 30), (128, y), b.side("l"))
    return diagram.write(c.fig, "fig_atlas_architecture", out_dir)


if __name__ == "__main__":
    diagram.main(build)
