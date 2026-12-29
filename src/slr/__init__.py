"""Flood model and accessibility analysis for sea-level rise in Northern Germany.

What the files do, in the order in which they are used:

- cli.py        the commands (``python -m slr.cli ...``)
- config.py     reads the settings from config/
- acquire.py    downloads all input data
- dem.py        terrain: converts the tiles and builds the 10 m grid
- sealevel.py   today's water level at the gauges, plus the sea-level rise
- flood.py      which land is below the water level, and how deep the water is
- connect.py    which of this land the sea can reach, plus locks, dikes and barriers
- prototype.py  runs the flood model for all compartments, scenarios and variants
- exposure.py   inhabitants and critical facilities in the flooded area
- network.py    road access to hospitals, fire and ambulance stations
- atlas.py      map tiles, results page and web map
- figures/      figures and tables of the thesis
- portal/       files of the web map (viewer, sources page)
"""

__version__ = "0.1.0"
