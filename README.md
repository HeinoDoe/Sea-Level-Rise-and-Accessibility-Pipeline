# Sea-Level Rise and Infrastructure Accessibility in Northern Germany

Code of the master's thesis *Sea-Level Rise and Infrastructure Accessibility in Northern
Germany: A Reproducible Modelling Pipeline* (Geoinformatics, HafenCity Universität Hamburg).

The pipeline rebuilds the HCU *Sea Level Rise in Northern Germany* flood model as an open
Python package and extends it. For each AR6 scenario up to 2150 it computes:

- which land floods newly, and how deep,
- which land lies below the water level behind dikes, locks and storm-surge barriers,
- how many people live on this land,
- which critical facilities are affected,
- how road access to hospitals and to fire and rescue services changes.

The results are shown in the web map **High Tide Atlas**: <https://sealevelrise.de>

## Contents

1. [Installation](#installation)
2. [Repository layout](#repository-layout)
3. [Running the model](#running-the-model)
4. [Input data](#input-data)
5. [Where the results are](#where-the-results-are)
6. [Code and settings](#code-and-settings)
7. [Licence](#licence)

## Installation

Needs [Miniforge](https://github.com/conda-forge/miniforge) (or any conda). No GPU.
Windows details are in `SETUP-WINDOWS.md`.

```powershell
conda env create -f environment.yml
conda activate slr
pip install -e .
```

`pip install -e .` installs the package `slr` from `src/slr/` in editable mode, so changes to
the code take effect without reinstalling.

## Repository layout

| Path | What |
|---|---|
| `src/slr/` | The pipeline package |
| `config/` | Scenario values, paths and thresholds |
| `data/` | Not in git. Inputs; sources and licences in `data/README.md` |
| `outputs/` | Not in git. Rasters, the atlas, figures and tables |
| `docs/` | Code guide; the commands also write their result pages here |
| `deploy/` | Docker and Caddy setup of the public atlas; see `deploy/README.md` |

## Running the model

Everything runs through one command-line entry point, `src/slr/cli.py`:

```powershell
conda activate slr
python -m slr.cli --help            # list all commands
python -m slr.cli atlas --help      # options of one command
```

The commands can be run from any folder; the package finds the project folder by itself
(`src/slr/config.py`). In VS Code the Run button only works for the figure scripts in
`src/slr/figures/`; all other modules only define functions that `cli.py` calls.

### Full run (10 m model)

Run the steps in this order, one at a time; each step reads what the previous one wrote.
Times are for the thesis PC (16 GB RAM), about 11 hours in total.

| # | Command | What it does | Time |
|---|---|---|---|
| 1 | `python -m slr.cli prototype --group northern_germany` | Model run: all 14 compartments through all scenarios, years, percentiles and defence variants (124 layers). Resumable; `--force` redoes everything. | ~7.5 h |
| 2 | `python -m slr.cli infrastructure --group northern_germany` | Critical facilities per scenario → `outputs/infrastructure/` | ~10 min |
| 3 | `python -m slr.cli network --group northern_germany` | Road graph and access times → `outputs/network/`, `docs/exposure-northern_germany.md` | ~45 min |
| 4 | `python -m slr.cli uncertainty --group northern_germany` | Flood probability from input errors → `docs/uncertainty-northern_germany.md` | ~1.5 h (4 and 5) |
| 5 | `python -m slr.cli gap-sensitivity --group northern_germany` | Results for other gap-repair widths → `docs/gap-sensitivity-northern_germany.md` | |
| 6 | `python -m slr.cli atlas-build --group northern_germany` | Map tiles and viewer from all compartments. Run it after steps 2–4, otherwise the map has no facilities, road access and probability. | ~1 h (6 and 7) |
| 7 | `python -m slr.cli atlas-summary --group northern_germany` | Area and inhabitant figures → `docs/results-northern_germany.md` | |
| 8 | `python -m slr.cli figures` | Thesis figures → `outputs/figures/` | minutes |
| 9 | `python -m slr.cli atlas` | Starts the map viewer on your own PC at http://127.0.0.1:8766. It only works while this command runs; Ctrl+C stops it. | — |

Notes:

- Step 1 runs every compartment once (~3.5 h) and then again where water can flow in from a
  neighbouring compartment, until no more water crosses a border (~4 h).
- The 10 m terrain is cached in `data/interim/prototype/`. With this cache, step 1 does not
  need the 1 m tiles.
- The tables are separate scripts that write to `outputs/tables/`:
  `python -m slr.figures.tab_sea_level_rise`, `python -m slr.figures.tab_gauge_interpolation`
  (straight-line interpolation against the course of the Elbe) and
  `python -m slr.figures.tab_resolution` (after the 1 m steps).
- `fig_protection_variants` and `fig_access_example` are built from atlas screenshots in
  `outputs/figure_shots/`. How each shot was taken is in the docstring of its script.

### Following the progress

Each step prints what it is doing. For step 1 it looks like this:

```
[3/14] weser_bremen: Weser and Bremen      <- first round: compartment 3 of 14
1/5 terrain ... 4/5 scenarios ... 5/5 web export
done in 16.8 min
ems_dollart: again, with water from its neighbours   <- border rounds
northern_germany: no more water crosses a compartment border   <- step 1 finished
```

During `4/5 scenarios` one line per layer is printed. For a long run, write the output to a
log file as well and follow it in a second PowerShell window:

```powershell
python -m slr.cli prototype --group northern_germany *>&1 | Tee-Object run.log
Get-Content run.log -Tail 5 -Wait      # in the second window Ctrl+C stops watching only
```

### 1 m run (optional)

Needs the full DGM1 (1 m) terrain, about 150 GB on disk.

| Command | What it does |
|---|---|
| `python -m slr.cli detail --coast` | 1 m run of the whole coast for the five key layers. Resumable; ~11 h for the compartments, then ~5.5 h for the borders. |
| `python -m slr.cli detail --window kleinensiel` | One 1 m detail window |
| `python -m slr.cli detail-resolution` | 1 m against 10 m on the same cells → `docs/resolution-northern_germany.md` |
| `python -m slr.cli atlas-detail` | Adds the 1 m layers to the atlas tiles (after `atlas-build`) |

## Input data

Most inputs are downloaded automatically the first time a step needs them (OSM coastline,
structures, facilities and roads, Zensus 2022 population). A snapshot in `data/raw/` is
reused whatever its date: delete it to download it again. These inputs are fetched with their
own commands:

| Command | What it fetches |
|---|---|
| `python -m slr.cli acquire-dem --dry-run` | Sizes the DGM1 download, fetches nothing |
| `python -m slr.cli acquire-dem` | DGM1 tiles of the five states inside the coastal area |
| `python -m slr.cli convert-dem` | Unpacks, reprojects and converts the tiles to GeoTIFF (settings per state in `config/dem_sources.yml`) |
| `python -m slr.cli acquire-gauges` | PEGELONLINE tide gauges and today's water levels |
| `python -m slr.cli acquire-ar6` | IPCC AR6 sea-level projections |
| `python -m slr.cli acquire-dikes` | Official dike lines per state (`--refresh` to fetch again) |
| `python -m slr.cli atlas-basemap` | Protomaps background map for the atlas (~0.7 GB) |

Sources, download dates and licences: `data/README.md`.

## Where the results are

| What | Where |
|---|---|
| Result pages with the figures quoted in the thesis (areas, inhabitants, facilities, access) | `docs/*-northern_germany.md`, `docs/detail-*.md` (written by the commands, not in git) |
| Rasters per compartment (flood depth, behind defences; 10 m GeoTIFF, EPSG:25832) | `outputs/prototype/<compartment>/geotiff/` |
| Atlas viewer and tiles | `outputs/atlas/northern_germany/` |
| Facilities and road access | `outputs/infrastructure/`, `outputs/network/` |
| Thesis figures and tables | `outputs/figures/`, `outputs/tables/` |

## Code and settings

How the code works, step by step, is explained in `docs/code-guide.md`.

| Module in `src/slr/` | Purpose |
|---|---|
| `cli.py` | The command line: turns each command into function calls |
| `config.py` | Reads the settings in `config/*.yml`; no numbers are hardcoded elsewhere |
| `acquire.py` | All downloads |
| `dem.py` | Terrain preparation: height system, CRS, nodata, ASCII → GeoTIFF |
| `sealevel.py` | Future water level: today's level at the gauges plus the AR6 rise |
| `connect.py` | Hydrological connectivity: a cell only floods if water can reach it from the sea |
| `flood.py` | Flood extent and depth per cell |
| `prototype.py` | The model run: every compartment through every scenario, 10 m and 1 m |
| `atlas.py` | Map tiles, viewer and the summaries in `docs/` |
| `exposure.py` | Inhabitants and facilities in the flood |
| `network.py` | Road network and access times |
| `figures/` | One script per thesis figure or table |
| `portal/` | The viewer's web files (HTML, CSS, JavaScript) |

| Settings file in `config/` | Content |
|---|---|
| `scenarios.yml` | IPCC framework and reference period, flood depth classes, road impassability depth |
| `prototype.yml` | Compartments, scenarios, model parameters, atlas and viewer settings |
| `paths.yml` | Where inputs and outputs live |
| `dem_sources.yml` | DGM1 download sources per state and the coastal area |
| `sealevel_sources.yml` | Tide gauges and AR6 files |
| `osmconf.ini` | OSM tags read by the GDAL OSM driver for the roads |

## Licence

The code is under the MIT licence (`LICENSE`). Two libraries in `src/slr/portal/` keep their
own licences: Leaflet 1.9.4 (BSD-2-Clause) and protomaps-leaflet 5.1.0 (BSD-3-Clause). The
input data have their own licences, listed in `data/README.md`.
