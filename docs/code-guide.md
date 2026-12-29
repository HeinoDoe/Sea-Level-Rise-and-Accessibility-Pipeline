# How the code works

The README explains how to install and run everything. This page explains what happens in between.
Function names are in brackets, so they can be found in the code. Every function also has a short
description at its top.

## Starting with or without the data package

The data package (about 11.5 GB) is unpacked into `data/`. With it, nothing has to be downloaded or
converted, and the first command to run is `prototype`. This works because the terrain of all 14
compartments is already saved in 10 m cells in `data/interim/prototype/`.

The original 1 m terrain is not in the package, because it is about 150 GB. It is only needed for the
1 m model, for a new area, for another cell size or when the states publish newer heights. Then
`acquire-dem` and `convert-dem` have to be run first.

If the folder `outputs/` is there as well, nothing has to be calculated. `atlas` opens the map.

## From the terrain to the flood

The coast is too large for the memory of a normal PC, so it is split into 14 compartments. `run_group`
in `prototype.py` goes through them, and `run` calculates one.

First the terrain is loaded (`_cached_mosaic`). Each 10 m cell stands for 100 heights of the original
data and keeps two of them: the highest point and the mean. The highest point decides if water can
cross the cell. With the mean alone, a narrow dike would disappear.

Then the model has to know what is sea. OpenStreetMap draws the coastline so that land is always on
its left, and `sea_mask` uses this. Rivers, lakes and harbour docks are added as water, so they are
not counted as flooded land later.

The terrain data has holes where locks and sluices are, because these are not ground. `close_gaps`
closes openings up to 70 m wide, and `structure_masks` adds the locks, sluices and weirs from
OpenStreetMap.

The water level comes from the tide gauges (`gauge_base_levels`). On the North Sea this is the mean
high water, on the Baltic Sea the mean water. `rise_at_gauges` adds the sea-level rise of the IPCC. A
part of this rise is already in the gauge values, because they were measured after 1995-2014. This part
is subtracted. `idw_grid` calculates the level between the gauges.

`flood_layer` puts all of this together. The water starts at the sea and moves from cell to cell as
long as the highest point of the next cell is below the water level. Cells that it reaches are flooded,
and the depth is the water level minus the mean height. Low cells that it does not reach are saved
separately as land behind defences. Today's water is calculated first and left out of all results.

This is done for every scenario, year and percentile and for four states of the defences:

- `closed`: locks and sluices closed, storm-surge barriers open
- `barriers_closed`: storm-surge barriers closed too
- `raw`: the terrain as it was delivered
- `no_dikes`: all dikes removed

At the end, `run_group` checks if water could flow from one compartment into the next. If so, that
compartment is calculated again with this water.

## People, facilities and roads

The census gives the inhabitants per 100 m cell. `population_on_grid` spreads them evenly over the 10 m
cells, so they can be counted where it floods.

`facility_status` reads the water depth at every hospital, fire station, substation and so on. A
facility counts as out of service as soon as there is water.

`network.py` builds the road network and reads the water depth every 10 m along each road. From 0.30 m
on, the road is cut. Bridges and tunnels stay open. `accessibility` then looks for the fastest way from
every home to the next hospital and to the next fire or ambulance station. If no way is left, the home
is cut off. If the trip takes over 10 minutes longer than today, it is delayed.

## Checks

`gap_sensitivity` repeats the model with other widths than 70 m. `uncertainty` calculates how likely
each cell is to flood if the terrain, the gauges and the projection are slightly wrong. `run_coast` is
the model with 1 m cells for a few scenarios. It takes many hours and needs the 1 m terrain.

## The map

`build` in `atlas.py` cuts the results into small square pictures (tiles) for the zoom levels 7 to 12.
For the closer zoom levels there would be too many, so `DynamicTiles` draws them when someone opens
them.

A tile has no colours. It contains the water depth as a number, and `viewer.js` colours it in the
browser. That is why the depth filter and the dark mode work without loading new tiles. All texts of
the page are in `viewer.js` too, in English and German. The page with the sources is `sources.html`.

The folder `deploy/` contains what is needed to run the map on a server, see `deploy/README.md`.

## Where to change things

| Change | File |
|---|---|
| Scenarios, years, compartments, limits | `config/prototype.yml` |
| Depth classes, depth from which roads are cut | `config/scenarios.yml` |
| Texts and buttons of the map | `src/slr/portal/viewer.js` |
| Sources, licences and author | `src/slr/portal/sources.html` |

After a change in `portal/`, `python -m slr.cli atlas-build --only none` copies the files into the
map.
