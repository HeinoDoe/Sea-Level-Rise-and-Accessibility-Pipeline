"""The flood model: calculates one compartment for all scenarios.

    python -m slr.cli prototype --region weser_bremen      one compartment
    python -m slr.cli prototype --group northern_germany   all 14 compartments

This file connects the other modules: terrain (dem), water levels (sealevel) and flow paths
(flood, connect). The settings are in config/prototype.yml.

What happens for one compartment:

1. Terrain: load the heights in 10 m cells and find the water areas.
2. Tide gauges: load today's water level of the gauges close by.
3. Structures: add locks, sluices, weirs and barriers from OpenStreetMap.
4. Scenarios: calculate the flooding for every water level and every defence variant.
5. Save the results as GeoTIFF files and as pictures for the map.

The file also contains the model with 1 m cells (``run_detail``), the test of the gap width
(``gap_sensitivity``), the probability of flooding (``uncertainty``) and the comparison of 1 m
and 10 m (``resolution_comparison``).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from slr.config import ROOT, analysis_crs, load

WEB_HALF = 20037508.342789244  # half the width of the world map in EPSG:3857, in metres


def _layers(cfg: dict) -> list[dict]:
    """List of all water levels: today, and every scenario with every year and percentile."""
    out = []
    for sc in cfg["scenarios"]:
        if "ar6" not in sc:
            out.append({"id": sc["id"], "scenario": sc["id"], "year": None, "quantile": None})
            continue
        for year in cfg["years"]:
            for q in cfg["quantiles"]:
                out.append(
                    {
                        "id": f"{sc['id']}_{year}_q{int(round(q * 100)):02d}",
                        "scenario": sc["id"],
                        "year": year,
                        "quantile": q,
                    }
                )
    return out


def _cached_mosaic(region: str, bounds, sources, res: float) -> dict:
    """Load the terrain of a compartment in 10 m cells (highest point, mean, share of gaps).

    Reading thousands of terrain tiles is slow, so the result is saved in data/interim/ and
    used again. It is built again when the compartment or one of its tiles has changed.
    """
    import numpy as np
    import rasterio

    from slr import dem

    cache = (
        ROOT / "data" / "interim" / "prototype"
        / f"{region}_{'-'.join(sources)}_{int(res)}m_mosaic.tif"
    )
    if cache.exists():
        with rasterio.open(cache) as ds:
            same_box = all(abs(a - b) < 1e-6 for a, b in zip(ds.bounds, bounds, strict=True))
        newest = max((p.stat().st_mtime for p, _st in dem.region_tiles(bounds, sources)),
                     default=0.0)
        if not same_box or newest > cache.stat().st_mtime:
            why = "bounds changed" if not same_box else "newer terrain tiles"
            print(f"    mosaic cache out of date ({why}), rebuilding", flush=True)
            cache.unlink()
    if cache.exists():
        with rasterio.open(cache) as ds:
            vmax, vmean, vfrac = ds.read(1), ds.read(2), ds.read(3)
            transform, crs = ds.transform, ds.crs.to_string()
        print(f"    mosaic from cache: {cache.name}", flush=True)
        return {"max": vmax, "mean": vmean, "void": vfrac, "covered": ~np.isnan(vfrac),
                "transform": transform, "crs": crs}
    m = dem.block_mosaic(bounds, sources, res)
    cache.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        cache, "w", driver="GTiff", height=m["max"].shape[0], width=m["max"].shape[1],
        count=3, dtype="float32", crs=m["crs"], transform=m["transform"], nodata=np.nan,
        compress="deflate", predictor=3, tiled=True,
    ) as ds:
        ds.write(m["max"], 1)
        ds.write(m["mean"], 2)
        ds.write(m["void"], 3)
        ds.descriptions = ("block max, m NHN", "block mean, m NHN", "void fraction")
    return m


def _gauges(bounds, margin: float, sea: str = "north_sea"):
    """The tide gauges in and around a compartment.

    Only gauges of the same sea are used: mean high water (MThw) at the North Sea, mean water
    (MW) at the Baltic Sea. So water levels of the two seas are never mixed.
    """
    import geopandas as gpd

    regime = {"north_sea": "tidal", "baltic": "non_tidal"}[sea]
    g = gpd.read_file(ROOT / load("paths")["inputs"]["tide_gauges"])
    g = g[g["regime"] == regime]
    left, bottom, right, top = bounds
    x, y = g.geometry.x, g.geometry.y
    keep = (x > left - margin) & (x < right + margin) & (y > bottom - margin) & (y < top + margin)
    return g[keep].reset_index(drop=True)


def _flow(t: dict, surface, variant: str) -> dict:
    """Where is land below the water level, and where can water flow? For one water level.

    Returns four maps with True/False per cell:

    - ``below_all``: land below the water level
    - ``below``: the same without rivers and water surfaces, so only real land
    - ``passable``: water can flow through this cell
    - ``barrier``: closed structures such as locks
    """
    import numpy as np

    from slr import flood

    # "no_dikes" follows the same rules as "closed". Only its terrain is different.
    if variant in ("closed", "barriers_closed", "no_dikes"):
        v_land, barrier = t["land"] & ~t["docks"], t["gates"] | t["docks"]
        if variant == "barriers_closed":
            barrier = barrier | (t["barrier_sites"] > 0)
        crest = t["crest_closed"]
    else:
        v_land, barrier = t["land"], np.zeros(t["land"].shape, dtype=bool)
        crest = t["crest"]
    below_all = v_land & flood.raw_extent(t["mean"], surface)
    # Rivers and water surfaces are water and never count as flooded land.
    below = below_all & ~t["channels"] & ~t["flat_fill"]
    # Water can flow over a land cell only if even its highest point is below the water level.
    # This is why dikes and ridges stop the water. Cells in which part of the heights are
    # missing (often trees on a dike) follow the same rule.
    open_cell = ((v_land | t["partly_void"]) & flood.raw_extent(crest, surface) & ~barrier)
    return {"below_all": below_all, "below": below,
            "passable": (t["water"] & ~t["partly_void"] & ~barrier) | open_cell,
            "barrier": barrier}


def _today_seed(t: dict, below_all, barrier):
    """Where the flood starts today: the open sea and low land on the sea side of the coastline.

    Small ridges on the tidal flats enclose areas that are under water at every high tide. They
    must count as water, although no water could "flow" into them in the model.
    """
    return (t["open_sea"] | (below_all & t["sea_side"])) & ~barrier


def _sea_side_low(t: dict, f: dict, variant: str):
    """Low land in front of the coastline, which the high tide reaches at every water level.

    Salt marsh in front of the dikes is open to the sea through tidal creeks. Many creeks are
    narrower than one cell, or are closed by the gap repair, so the marsh could look closed in.
    Land on the sea side of the coastline that lies below the water level therefore always
    counts as reached, as for today's water in ``_today_seed``. With shut
    storm-surge barriers, only the land that is not cut off by a barrier counts.
    """
    from slr import connect

    low = f["below_all"] & t["sea_side"] & ~f["barrier"]
    sites = t.get("barrier_sites")
    if variant == "barriers_closed" and sites is not None and (sites > 0).any():
        sea = t["sea_side"] & ~(sites > 0)
        low &= connect.hydrologically_connected(sea, t["open_sea"] & sea)
    return low


def _classify(below, connected, tidal_water, mean, surface) -> tuple:
    """Decide for each cell: newly flooded, dry behind defences, or neither. Plus the depth."""
    import numpy as np
    from scipy import ndimage

    from slr import flood

    flooded = below & connected & ~tidal_water
    # A dike cell next to the water can have a mean height below the water level. It is the
    # dike itself and not protected land, so it is not counted.
    front = ndimage.binary_dilation(connected, structure=np.ones((3, 3), dtype=bool))
    isolated = below & ~connected & ~tidal_water & ~front
    return flooded, isolated, flood.depth(mean, surface, flooded)


def _seaward(water, sites):
    """The water that is still connected to the sea when the storm-surge barriers are shut.

    A shut barrier cuts a river into two parts. The larger part is the sea side and stays. The
    smaller part behind the barrier is taken away.
    """
    import numpy as np
    from scipy import ndimage

    lab, n = ndimage.label(water, structure=np.ones((3, 3), dtype=bool))
    if not n or not sites.any():
        return water
    size = np.bincount(lab.ravel())
    drop = np.zeros(n + 1, dtype=bool)
    for k, sl in enumerate(ndimage.find_objects(sites), start=1):
        if sl is None:
            continue
        sl = tuple(slice(max(0, s.start - 2), s.stop + 2) for s in sl)
        ring = ndimage.binary_dilation(sites[sl] == k, iterations=2)
        ids = np.unique(lab[sl][ring])
        ids = ids[ids > 0]
        if ids.size > 1:
            drop[ids[ids != ids[np.argmax(size[ids])]]] = True
    return water & ~drop[lab]


def _overlaps(region: str, transform, shape) -> list[dict]:
    """Find the neighbouring compartments at the same sea that overlap this one.

    For each neighbour: its name, the overlapping area (``box``), the cells of this grid in it
    (``cells``) and which of them belong to the neighbour (``theirs``). A cell belongs to the
    compartment in which it lies farthest away from the edge.
    """
    from rasterio.transform import from_origin

    from slr import atlas

    cfg = load("prototype")
    group = next((g["regions"] for g in cfg["groups"].values() if region in g["regions"]), [])
    comps = [{"region": k, "manifest": {"bounds_utm": cfg["regions"][k]["bounds"]}}
             for k in group]
    res = transform.a
    left, top = transform.c, transform.f
    right, bottom = left + shape[1] * res, top - shape[0] * res
    sea = cfg["regions"][region].get("sea", "north_sea")
    out = []
    for j, c in enumerate(comps):
        x0, y0, x1, y1 = c["manifest"]["bounds_utm"]
        x0, y0, x1, y1 = max(x0, left), max(y0, bottom), min(x1, right), min(y1, top)
        if (c["region"] == region or x0 >= x1 or y0 >= y1
                or cfg["regions"][c["region"]].get("sea", "north_sea") != sea):
            continue
        rows = slice(round((top - y1) / res), round((top - y0) / res))
        cols = slice(round((x0 - left) / res), round((x1 - left) / res))
        theirs = atlas._owned(comps, j, from_origin(x0, y1, res, res),
                              (rows.stop - rows.start, cols.stop - cols.start))
        out.append({"region": c["region"], "box": (x0, y0, x1, y1), "cells": (rows, cols),
                    "theirs": theirs})
    return out


def _read_box(path: Path, box, band: int = 1):
    """Read the part of a result file that lies inside ``box`` (EPSG:25832)."""
    import rasterio

    with rasterio.open(path) as ds:
        return ds.read(band, window=ds.window(*box).round_offsets().round_lengths())


def _inflow(overlaps: list[dict], path, shape):
    """Water that arrives from the neighbouring compartments.

    Every compartment is calculated alone. If the sea enters through an opening in one of them,
    the water must still be able to flow on into the next one.
    """
    import numpy as np

    out = np.zeros(shape, dtype=bool)
    for o in overlaps:
        out[o["cells"]] |= o["theirs"] & (_read_box(path(o["region"]), o["box"]) > 0)
    return out


def _inflow_open(region: str, overlaps: list[dict], paths) -> bool:
    """Could water from a neighbour still flow into this compartment? Then it is calculated
    again. ``paths`` are the result files of all water levels and variants."""
    import rasterio

    for path in paths if overlaps else ():
        with rasterio.open(path(region)) as ds:
            if ds.count < 2:
                return True
        for o in overlaps:
            dry = _read_box(path(region), o["box"]) == 0
            passable = _read_box(path(region), o["box"], 2) > 0
            if (o["theirs"] & dry & passable
                    & (_read_box(path(o["region"]), o["box"]) > 0)).any():
                return True
    return False


def flood_layer(t: dict, surface, variant: str, tidal_water, gauge_xy, cfg: dict,
                inflow=None, own_water=None) -> dict:
    """Calculate the flooding for one water level. This is the core of the model.

    The water starts at the sea and spreads from cell to cell, as long as the way is open. Land
    that is low but not reached stays dry: it lies behind defences.

    ``t`` is the terrain (heights in m NHN and True/False maps, see ``_terrain``),
    ``surface`` the water level in every cell (m NHN). ``tidal_water`` is today's water,
    None if today itself is calculated. The flood also starts at the tide gauges
    (``gauge_xy``). ``inflow`` is the water from neighbouring compartments, ``own_water``
    today's water without the neighbours (only needed for shut barriers).

    ``variant``:
        "closed"           locks and sluices closed, storm-surge barriers open
        "barriers_closed"  the storm-surge barriers are shut as well
        "raw"              terrain as delivered, with all openings
        "no_dikes"         like "closed", but all dikes are removed from the terrain

    Returns maps with True/False: ``connected`` (reached by the sea), ``passable``,
    ``flooded`` (new flooding), ``isolated`` (dry behind defences) and ``tidal_water``
    (water today). Also ``depth`` in metres and ``unmatched`` (gauges without a cell to
    start from).
    """
    from slr import connect

    f = _flow(t, surface, variant)
    if tidal_water is None:
        sea_seed = _today_seed(t, f["below_all"], f["barrier"])
    else:
        # What is water today is also water in the future.
        sea_seed = tidal_water & ~f["barrier"]
    passable = f["passable"] | sea_seed
    if variant == "barriers_closed" and tidal_water is not None:
        # Barriers are shut: water behind them keeps its level. The flood starts only in the
        # part of today's water that is still connected to the sea. Whether
        # water from a neighbour lies behind a barrier is decided there.
        if own_water is not None:
            sea_seed = own_water & ~f["barrier"]
        sea_seed = _seaward(sea_seed, t["barrier_sites"])
        passable = f["passable"] | sea_seed
        seeds, unmatched = sea_seed, []
    else:
        # The flood also starts at the tide gauges, but only on the sea side of the coastline.
        # Otherwise it could start in a ditch behind the dike.
        seeds, unmatched = connect.seeds_from_points(
            gauge_xy, t["transform"], passable & t["sea_side"], t["mean"],
            cfg["connectivity"]["seed_search_m"],
        )
        seeds |= sea_seed
    if tidal_water is not None:
        # Low land in front of the coastline is reached at every water level, as today.
        low = _sea_side_low(t, f, variant)
        passable = passable | low
        seeds = seeds | low
    if inflow is not None:
        seeds = seeds | (inflow & passable)
    connected = connect.hydrologically_connected(
        passable, seeds, cfg["connectivity"]["connectivity"]
    )
    if tidal_water is None:
        # Water of today: only what the sea really reaches at high water. Without this step,
        # the rivers themselves would count as flooded. Lakes without a connection to the sea
        # stay water, but no flood starts there.
        tidal_water = (t["water"] | f["below_all"]) & connected
    flooded, isolated, depth = _classify(f["below"], connected, tidal_water, t["mean"], surface)
    return {"connected": connected, "passable": passable, "flooded": flooded, "isolated": isolated,
            "depth": depth, "tidal_water": tidal_water, "unmatched": unmatched}


def _write_masks(path: Path, transform, masks: dict) -> None:
    """Save several True/False maps in one GeoTIFF file (1 = True), one band each."""
    import rasterio

    first = next(iter(masks.values()))
    with rasterio.open(
        path, "w", driver="GTiff", height=first.shape[0], width=first.shape[1],
        count=len(masks), dtype="uint8", crs=analysis_crs(), transform=transform, nodata=None,
        compress="deflate", tiled=True,
    ) as ds:
        for band, m in enumerate(masks.values(), 1):
            ds.write(m.astype("uint8"), band)
        ds.descriptions = tuple(masks)


def _prepare(region: str, sources: list[str] | None = None) -> dict:
    """Steps 1-3 for a compartment: terrain, sea side, tide gauges and structures.

    Returns everything that is needed before a water level can be calculated.
    """
    import numpy as np

    from slr import acquire, connect, sealevel

    cfg = load("prototype")
    reg = cfg["regions"][region]
    bounds = tuple(reg["bounds"])
    res = float(cfg["grid"]["compute_res_m"])
    # The state data to use is set for the whole group of compartments.
    sources = sources or reg.get("sources") or next(
        g["sources"] for g in cfg["groups"].values() if region in g["regions"]
    )
    sea = reg.get("sea", "north_sea")

    # 1. Terrain
    print("1/5 terrain", flush=True)
    m = _cached_mosaic(region, bounds, sources, res)
    # Where most 1 m heights of a cell are missing, there is water.
    water = m["covered"] & (m["void"] >= cfg["grid"]["void_water_fraction"])
    dem_max, dem_mean, transform = m["max"], m["mean"], m["transform"]
    shape = dem_mean.shape
    # Water surfaces that were filled with one constant height, for example canals: all heights
    # in the cell are the same, over a large area. They never count as flooded land. Water may
    # only flow through them if the height allows it, otherwise a canal would lead the sea
    # through the dike.
    from scipy import ndimage

    flat = m["covered"] & (m["void"] == 0) & (dem_max == dem_mean)
    flat_lab, _n = ndimage.label(flat)
    flat_size = np.bincount(flat_lab.ravel())
    flat_size[0] = 0
    flat_fill = (flat_size >= cfg["grid"]["flat_fill_min_area_m2"] / (res * res))[flat_lab]
    del flat, flat_lab, flat_size
    print(
        f"    covered {m['covered'].mean():.1%} of the region, water blocks {water.mean():.1%} "
        f"(constant-height fills {flat_fill.sum() * res * res / 1e6:.1f} km2)",
        flush=True,
    )
    # Which side of the coastline is the sea? Sea without terrain data is open water.
    c_cfg = cfg["coastline"]
    sea_side, votes = connect.sea_mask(
        acquire.coastline_lines(acquire.acquire_coastline(region)), transform, shape,
        c_cfg["vote_ratio"],
    )
    open_sea = sea_side & ~m["covered"]
    if sea == "baltic":
        # The Baltic Sea has no tide. Everything on the sea side of the coastline is water, even
        # if the terrain has heights there.
        open_sea |= sea_side & m["covered"]
    water = water | open_sea
    land = m["covered"] & ~water
    # Check: high ground on the sea side would mean that the coastline was read wrongly.
    sea_land = sea_side & land
    high = float((sea_land & (dem_mean > 5)).sum()) / max(1, int(sea_land.sum()))
    print(
        f"    sea side: {votes['sea']} of {votes['regions']} regions "
        f"({votes['ambiguous']} ambiguous, kept land), {open_sea.sum() * res * res / 1e6:.0f} km2 "
        f"open sea beyond DGM1, {sea_land.sum() * res * res / 1e6:.0f} km2 DGM1 on the sea side "
        f"({high:.1%} above 5 m)",
        flush=True,
    )
    if high > c_cfg["high_sea_warn_fraction"]:
        print("    WARNING: much high ground on the sea side -- check the coastline mask",
              flush=True)

    # 2. Tide gauges
    print("2/5 gauges", flush=True)
    sc_cfg = cfg["sea_surface"]
    gauges = _gauges(bounds, sc_cfg["gauge_margin_m"], sea)
    xy = np.column_stack([gauges.geometry.x, gauges.geometry.y])
    base = gauges["base_level_m"].to_numpy()
    left, bottom, right, top = bounds
    in_region = (xy[:, 0] > left) & (xy[:, 0] < right) & (xy[:, 1] > bottom) & (xy[:, 1] < top)
    rmse = sealevel.loo_rmse(xy, base, sc_cfg["idw_power"])
    print(f"    {len(gauges)} {sea} gauges ({in_region.sum()} inside), IDW LOO RMSE {rmse:.3f} m")
    if in_region.sum() == 0:
        raise SystemExit(f"{region}: no {sea} gauge inside the compartment to seed the flood")

    # 3. Structures from OpenStreetMap
    print("3/5 hydraulic structures", flush=True)
    snap = acquire.acquire_structures(region)
    closed_gates, docks, channels, counts = connect.structure_masks(
        snap, transform, shape, cfg["structures"]
    )
    print(
        f"    OSM: {counts['point']} point + {counts['line']} line structures closed, "
        f"{counts['open']} storm-surge barriers open, "
        f"{counts['dock']} harbour basins -> {closed_gates.sum() * res * res / 1e6:.2f} km2 "
        f"barrier, {docks.sum() * res * res / 1e6:.2f} km2 docks, "
        f"{counts['river']} river ways ({channels.sum() * res * res / 1e6:.1f} km2 channel)",
        flush=True,
    )
    # Lakes and other mapped water areas count as water too, like the rivers.
    # From here on, ``channels`` contains both.
    areas, wcounts = connect.water_areas(acquire.acquire_water_areas(region))
    lakes = connect.water_area_mask(areas, transform, shape)
    del areas
    print(f"    OSM water areas: {wcounts['areas']} ({wcounts['relations']} multipolygons) -> "
          f"{(lakes & ~channels).sum() * res * res / 1e6:.1f} km2 more water", flush=True)
    channels |= lakes
    del lakes
    # Cells with missing heights that no map shows as water: usually trees on a dike. Water can
    # only pass if it is higher than the ground there.
    partly_void = (water & np.isfinite(m["max"]) & ~open_sea & ~channels)
    print(f"    partly void, held by their crest: {partly_void.sum() * res * res / 1e6:.2f} km2",
          flush=True)
    sites, centres = connect.barrier_sites(snap, transform, shape, cfg["structures"])
    print(f"    storm-surge barriers: {len(centres)} (walls of "
          f"{(sites > 0).sum() * res * res / 1e4:.1f} ha when shut)", flush=True)
    return {"cfg": cfg, "reg": reg, "bounds": bounds, "res": res, "sources": sources,
            "sea": sea, "m": m, "water": water, "partly_void": partly_void,
            "flat_fill": flat_fill, "sea_side": sea_side,
            "open_sea": open_sea, "land": land, "gauges": gauges, "xy": xy, "base": base,
            "in_region": in_region, "rmse": rmse, "gates": closed_gates, "docks": docks,
            "channels": channels, "counts": counts, "barrier_sites": sites}


def _terrain(p: dict, crest_closed) -> dict:
    """Collect everything about the terrain that ``flood_layer`` needs."""
    m = p["m"]
    return {"mean": m["mean"], "crest": m["max"], "crest_closed": crest_closed,
            "land": p["land"], "water": p["water"], "partly_void": p["partly_void"],
            "open_sea": p["open_sea"], "sea_side": p["sea_side"], "channels": p["channels"],
            "flat_fill": p["flat_fill"],
            "gates": p["gates"], "docks": p["docks"], "barrier_sites": p["barrier_sites"],
            "transform": m["transform"]}


# Dike lines of all states, loaded only once.
_DIKES = None


def _without_dikes(p: dict, t: dict, gap_cells: int) -> dict:
    """The terrain without dikes, for the variant "Dikes removed".

    Every dike is lowered to the height of the ground beside it. Locks and sluices in the dike
    disappear with it. The openings are not closed again. ``corridor`` marks the changed cells.
    """
    import numpy as np

    from slr import acquire, connect

    global _DIKES
    if _DIKES is None:
        # The official data does not contain all smaller dikes, so OpenStreetMap is added.
        _DIKES = (acquire.dike_lines().geometry, acquire.osm_dike_lines().geometry)
    left, bottom, right, top = p["bounds"]
    official, osm = (g.cx[left:right, bottom:top] for g in _DIKES)
    lines = list(official) + list(osm)
    m, res = p["m"], p["res"]
    mean, crest, corridor = connect.remove_dikes(lines, m["mean"], m["max"], p["land"],
                                                 m["transform"], p["cfg"]["dikes"]["removal"])
    crest_closed = connect.close_gaps(crest, gap_cells)
    crest_closed[corridor] = crest[corridor]
    drop = m["max"] - crest
    lowered = corridor & (drop > 0.5)
    med = float(np.nanmedian(drop[lowered])) if lowered.any() else 0.0
    km2 = res * res / 1e6
    print(f"    no dikes: {len(official)} official lines + {len(osm)} OSM dikes, "
          f"corridor {corridor.sum() * km2:.1f} km2, "
          f"crest lowered by >0.5 m on {lowered.sum() * km2:.1f} km2 (median {med:.2f} m)",
          flush=True)
    del drop
    return {**t, "mean": mean, "crest": crest, "crest_closed": crest_closed,
            "gates": t["gates"] & ~corridor, "docks": t["docks"] & ~corridor,
            "corridor": corridor}


def _connected_path(cfg: dict, lid: str):
    """The result file of a layer that shows which cells the sea reaches, for any region."""
    return lambda region: (ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
                           / f"{lid}_connected.tif")


def _limits(region: str, cfg: dict, m: dict, sea_side):
    """Cells at the end of the modelled area, to check whether a flood is cut off there.

    ``edge_open``: cells at the edge of the compartment without a neighbour behind it.
    ``coverage_end``: cells at the inland end of the downloaded terrain.
    """
    import numpy as np
    from scipy import ndimage

    tr, shape = m["transform"], m["max"].shape
    others = [cfg["regions"][r]["bounds"] for g in cfg["groups"].values()
              if region in g["regions"] for r in g["regions"] if r != region]
    edge = np.zeros(shape, bool)
    edge[0] = edge[-1] = True
    edge[:, 0] = edge[:, -1] = True
    rows, cols = np.nonzero(edge)
    xs, ys = tr * (cols + 0.5, rows + 0.5)
    inside = np.zeros(rows.size, bool)
    for x0, y0, x1, y1 in others:
        inside |= (xs > x0) & (xs < x1) & (ys > y0) & (ys < y1)
    edge_open = np.zeros(shape, bool)
    edge_open[rows[~inside], cols[~inside]] = True
    # Only missing land that continues to the edge of the grid. Holes inside the terrain are
    # lakes or single missing tiles.
    beyond = ~m["covered"] & ~sea_side
    lab, _n = ndimage.label(beyond)
    outer = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    beyond = np.isin(lab, outer[outer > 0])
    coverage_end = m["covered"] & ndimage.binary_dilation(beyond, np.ones((3, 3), bool))
    return edge_open, coverage_end


def run(region: str, sources: list[str] | None = None, inflow: bool = False) -> Path:
    """Calculate one compartment for all water levels and all defence variants.

    ``inflow``: also use the water that arrives from the neighbouring compartments. They must
    be calculated before. ``run_group`` decides when this is needed.
    """
    import numpy as np
    import rasterio

    from slr import connect, sealevel

    t0 = time.time()
    p = _prepare(region, sources)
    cfg, reg, bounds, res, sources, sea = (p[k] for k in
                                           ("cfg", "reg", "bounds", "res", "sources", "sea"))
    out_dir = ROOT / cfg["web"]["out_dir"].format(region=region)
    (out_dir / "geotiff").mkdir(parents=True, exist_ok=True)
    m, water, flat_fill, sea_side = p["m"], p["water"], p["flat_fill"], p["sea_side"]
    dem_max, transform = m["max"], m["transform"]
    shape = dem_max.shape
    gauges, xy, base, in_region, rmse = (p[k] for k in
                                         ("gauges", "xy", "base", "in_region", "rmse"))
    docks, channels, counts = p["docks"], p["channels"], p["counts"]
    sc_cfg = cfg["sea_surface"]

    # 4. Scenarios, for four variants of the defences:
    #    closed           locks and sluices closed, storm-surge barriers open
    #    barriers_closed  storm-surge barriers shut as well
    #    raw              terrain as delivered, nothing closed
    #    no_dikes         all dikes removed
    print("4/5 scenarios", flush=True)
    scen = {s["id"]: s for s in cfg["scenarios"]}
    highlight = float(cfg["web"]["highlight_depth_m"])
    compare_q = set(cfg["structures"]["compare_raw_quantiles"])
    cell_km2 = (res * res) / 1e6
    layers, results = [], {}
    tidal_waters, land_water_today, own_water = {}, {}, None
    # Today comes first, because all later water levels are compared with it.
    ordered = sorted(_layers(cfg), key=lambda lay: "ar6" in scen[lay["scenario"]])
    # Close openings in dikes up to 70 m width.
    gap_cells = int(round(cfg["structures"]["gap_repair_m"] / res))
    crest_repaired = connect.close_gaps(dem_max, gap_cells)
    print(
        f"    gap repair <= {cfg['structures']['gap_repair_m']} m raised "
        f"{((crest_repaired - dem_max) > 0.5).sum() * res * res / 1e6:.2f} km2 of crest by >0.5 m",
        flush=True,
    )
    terrain = _terrain(p, crest_repaired)
    # These maps are needed again by the 1 m model.
    _write_masks(out_dir / "geotiff" / "_masks.tif", transform,
                 {"sea side of the OSM coastline": sea_side,
                  "constant-height water fill": flat_fill,
                  "partly void, held by its crest": p["partly_void"]})
    edge_open, coverage_end = _limits(region, cfg, m, sea_side)
    overlaps = _overlaps(region, transform, shape) if inflow else []
    no_dikes = cfg["dikes"].get("removal", {}).get("variant", False)
    variants = (["closed"] + (["barriers_closed"] if cfg["structures"].get("barrier_variant")
                              else []) + ["raw"] + (["no_dikes"] if no_dikes else []))
    for variant in variants:
        if variant == "no_dikes":
            # The old terrain is no longer needed, so free the memory first.
            terrain["crest_closed"] = crest_repaired = None
            terrain = _without_dikes(p, terrain, gap_cells)
        # Shut barriers and removed dikes only change the future. Today's water is the same as in
        # the variant "closed".
        tidal_water = (tidal_waters.get("closed") if variant in ("barriers_closed", "no_dikes")
                       else None)
        for lay in ordered:
            sc = scen[lay["scenario"]]
            q = lay["quantile"]
            if variant == "raw" and q is not None and q not in compare_q:
                continue
            # Rise at every gauge for this scenario, year and percentile. Today: no rise.
            if "ar6" in sc:
                try:
                    rise = sealevel.rise_at_gauges(
                        gauges,
                        sc["ar6"]["scenario"],
                        lay["year"],
                        quantile=lay["quantile"],
                        confidence=sc["ar6"]["confidence"],
                    )["rise_m"].to_numpy()
                except FileNotFoundError:
                    print(f"    skip {lay['id']}: AR6 file not acquired yet", flush=True)
                    continue
            else:
                rise = np.zeros(len(gauges))

            # Water level in every cell, calculated from the gauges around it.
            surface = sealevel.idw_grid(
                xy, base + rise, transform, shape, sc_cfg["idw_power"], sc_cfg["coarse_res_m"]
            )
            lid = f"{lay['id']}__{variant}"
            r = flood_layer(terrain, surface, variant, tidal_water, xy[in_region], cfg,
                            _inflow(overlaps, _connected_path(cfg, lid), shape)
                            if overlaps else None, own_water)
            if overlaps and lid == "present__closed":
                own_water = flood_layer(terrain, surface, variant, None, xy[in_region],
                                        cfg)["tidal_water"]
            flooded, isolated, d = r["flooded"], r["isolated"], r["depth"]
            if tidal_water is None:
                tidal_water = r["tidal_water"]
                tidal_waters[variant] = tidal_water
                # Check: water behind the coastline today, away from rivers and canals. A large
                # area would mean that water leaks through an opening.
                land_water_today[variant] = round(float(
                    (tidal_water & ~water & ~sea_side & ~channels).sum()) * cell_km2, 2)

            # Save the results as GeoTIFF files.
            _write_masks(out_dir / "geotiff" / f"{lid}_connected.tif", transform,
                         {"connected to the sea": r["connected"],
                          "water can pass": r["passable"]})
            with rasterio.open(
                out_dir / "geotiff" / f"{lid}_depth.tif", "w", driver="GTiff",
                height=shape[0], width=shape[1], count=1, dtype="float32",
                crs=analysis_crs(), transform=transform, nodata=np.nan,
                compress="deflate", predictor=3, tiled=True,
            ) as ds:
                ds.write(d, 1)
            with rasterio.open(
                out_dir / "geotiff" / f"{lid}_isolated.tif", "w", driver="GTiff",
                height=shape[0], width=shape[1], count=1, dtype="uint8",
                crs=analysis_crs(), transform=transform, nodata=None,
                compress="deflate", tiled=True,
            ) as ds:
                ds.write(isolated.astype("uint8"), 1)

            # Summary numbers of this layer.
            dv = d[flooded]
            stats = {
                "flooded_km2": round(float(flooded.sum()) * cell_km2, 2),
                "isolated_km2": round(float(isolated.sum()) * cell_km2, 2),
                "over_highlight_km2": round(float((dv >= highlight).sum()) * cell_km2, 2),
                "mean_depth_m": round(float(dv.mean()), 2) if dv.size else 0.0,
                "p95_depth_m": round(float(np.percentile(dv, 95)), 2) if dv.size else 0.0,
                "rise_m": [round(float(r), 3) for r in rise],
                "seeds_unmatched": len(r["unmatched"]),
                # Length of the compartment edge that is newly flooded, in km. The flood may
                # continue behind it.
                "edge_contact_km": round(float(
                    flooded[0].sum() + flooded[-1].sum()
                    + flooded[:, 0].sum() + flooded[:, -1].sum()
                ) * res / 1000, 2),
                # The same, but only where no neighbouring compartment covers the edge.
                "edge_open_km": round(float((flooded & edge_open).sum()) * res / 1000, 2),
                # Flooding at the inland end of the terrain. The real area could be larger.
                "coverage_end_km": {
                    "flooded": round(float((flooded & coverage_end).sum()) * res / 1000, 2),
                    "behind": round(float((isolated & coverage_end).sum()) * res / 1000, 2)},
            }
            if variant == "no_dikes":  # flooded area where the dikes stood
                stats["corridor_flooded_km2"] = round(
                    float((flooded & terrain["corridor"]).sum()) * cell_km2, 2)
            layers.append({**lay, "id": lid, "base_id": lay["id"], "variant": variant,
                           "stats": stats})
            results[lid] = _web_layer(
                {"flooded": flooded, "isolated": isolated, "depth": d}, transform, cfg
            )
            print(
                f"    {lid:<30} new flood {stats['flooded_km2']:8.2f} km2  "
                f"behind barriers {stats['isolated_km2']:8.2f} km2  "
                f"mean depth {stats['mean_depth_m']:.2f} m",
                flush=True,
            )

    # 5. Files for the web map
    print("5/5 web export", flush=True)
    bundle = _export_web(
        out_dir, region, reg, cfg, m, (tidal_waters["closed"] | docks) & m["covered"],
        gauges, in_region,
        layers, results, rmse, bounds, counts, sea=sea, dem_sources=sources,
        land_water_today=land_water_today,
    )
    print(f"done in {(time.time() - t0) / 60:.1f} min -> {bundle}", flush=True)
    return bundle


# ------------------------------------------------------------ test: width of the closed openings


def gap_sensitivity(group: str = "northern_germany", regions: list[str] | None = None) -> Path:
    """Test: how much do the results change with another width for closing openings?

        python -m slr.cli gap-sensitivity --group northern_germany

    The model closes openings in dikes up to 70 m width. Here it is calculated
    again with other widths (``widths_m`` in the settings, 0 = nothing is closed). The areas
    and inhabitants are counted in the same way as on the results page.

    ``regions``: calculate only these compartments and keep the other results. Writes a table
    (gap_sensitivity.csv) and a page in docs/. The normal results are not changed.
    """
    import csv

    import rasterio

    from slr import atlas, connect, exposure, sealevel

    cfg = load("prototype")
    g_cfg = cfg["structures"]["gap_sensitivity"]
    widths = [float(w) for w in g_cfg["widths_m"]]
    by_id = {lay["id"]: lay for lay in _layers(cfg)}
    lays = [by_id[i] for i in g_cfg["layers"]]
    present = next(lay for lay in lays if lay["year"] is None)
    scen = {s["id"]: s for s in cfg["scenarios"]}
    s_cfg = cfg["sea_surface"]
    _c, comps, _z = atlas._compartments(group)
    out = ROOT / cfg["atlas"]["out_dir"].format(group=group)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "gap_sensitivity.csv"
    fields = ["region", "width_m", "layer", "flooded_km2", "isolated_km2", "people_flooded",
              "people_behind", "land_water_today_km2"]
    kept = [] if not (regions and path.exists()) else [
        r for r in csv.DictReader(open(path, encoding="utf-8")) if r["region"] not in regions]
    work = ROOT / "data" / "interim" / "gap-sensitivity"
    work.mkdir(parents=True, exist_ok=True)

    # File name for the intermediate result of one width and one layer.
    def masks(w, lay):
        return lambda region: work / f"{region}__{w:g}m__{lay['id']}_connected.tif"

    # All widths and layers for one compartment.
    def compute(i: int, region: str, inflow: bool) -> list[dict]:
        t0 = time.time()
        p = _prepare(region)
        m = p["m"]
        tr, shape, res = m["transform"], m["max"].shape, p["res"]
        owned = atlas._owned(comps, i, tr, shape)
        people = exposure.population_on_grid(tr, shape)
        people[~owned] = 0
        overlaps = _overlaps(region, tr, shape)
        cell = res * res / 1e6
        xy, inside = p["xy"], p["in_region"]

        # Water level of a layer in every cell.
        def surface(lay, p=p, tr=tr, shape=shape):
            sc = scen[lay["scenario"]]
            rise = 0.0
            if "ar6" in sc:
                rise = sealevel.rise_at_gauges(
                    p["gauges"], sc["ar6"]["scenario"], lay["year"], quantile=lay["quantile"],
                    confidence=sc["ar6"]["confidence"])["rise_m"].to_numpy()
            return sealevel.idw_grid(p["xy"], p["base"] + rise, tr, shape, s_cfg["idw_power"],
                                     s_cfg["coarse_res_m"])

        rows = []
        for w in widths:
            crest = connect.close_gaps(m["max"], int(round(w / res))) if w > 0 else m["max"]
            t = _terrain(p, crest)
            water_in = {lay["id"]: _inflow(overlaps, masks(w, lay), shape) if inflow else None
                        for lay in lays}
            today = flood_layer(t, surface(present), "closed", None, xy[inside], cfg,
                                water_in[present["id"]])
            tidal = today["tidal_water"]
            leak = float((tidal & ~p["water"] & ~p["sea_side"] & ~p["channels"] & owned).sum())
            for lay in lays:
                r = today if lay is present else flood_layer(t, surface(lay), "closed", tidal,
                                                             xy[inside], cfg,
                                                             water_in[lay["id"]])
                _write_masks(masks(w, lay)(region), tr, {"connected to the sea": r["connected"],
                                                         "water can pass": r["passable"]})
                fl, iso = r["flooded"] & owned, r["isolated"] & owned
                rows.append({"region": region, "width_m": w, "layer": lay["id"],
                             "flooded_km2": round(float(fl.sum()) * cell, 3),
                             "isolated_km2": round(float(iso.sum()) * cell, 3),
                             "people_flooded": round(float(people[fl].sum()), 1),
                             "people_behind": round(float(people[iso].sum()), 1),
                             "land_water_today_km2": round(leak * cell, 3)})
            del t, crest, today, tidal
        print(f"    {region}: {len(widths)} widths{', with inflow' if inflow else ''} in "
              f"{(time.time() - t0) / 60:.1f} min", flush=True)
        return rows

    chosen = [(i, c["region"]) for i, c in enumerate(comps)
              if not regions or c["region"] in regions]
    results = {region: compute(i, region, False) for i, region in chosen}
    # Calculate again until no more water crosses the borders. This needs all compartments.
    again = not regions
    while again:
        again = False
        for i, region in chosen:
            paths = [masks(w, lay) for w in widths for lay in lays]
            with rasterio.open(paths[0](region)) as ds:
                overlaps = _overlaps(region, ds.transform, ds.shape)
            if _inflow_open(region, overlaps, paths):
                results[region] = compute(i, region, True)
                again = True
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(kept + [r for rows in results.values() for r in rows])
    return _gap_doc(group, path, widths, lays, cfg)


def _gap_doc(group: str, path: Path, widths, lays, cfg) -> Path:
    """Write the page docs/gap-sensitivity-<group>.md from the table."""
    import pandas as pd

    d = pd.read_csv(path)
    names = {s["id"]: s["label"] for s in cfg["scenarios"]}
    n_reg = d["region"].nunique()
    tot = d.groupby(["layer", "width_m"]).sum(numeric_only=True)
    leak = d.groupby(["width_m", "region"])["land_water_today_km2"].first().groupby(
        "width_m").sum()
    ref = float(cfg["structures"]["gap_repair_m"])

    def label(lay):
        if lay["year"] is None:
            return "Today"
        return f"{names[lay['scenario']]} {lay['year']}"

    def w(x):
        return "no repair" if x == 0 else f"{x:.0f} m" + (" (model)" if x == ref else "")

    def table(col, fmt, layers):
        head = "| Layer | " + " | ".join(w(x) for x in widths) + " |"
        lines = [head, "|---|" + "---:|" * len(widths)]
        for lay in layers:
            vals = [fmt(tot.loc[(lay["id"], x), col]) if (lay["id"], x) in tot.index else "–"
                    for x in widths]
            lines.append(f"| {label(lay)} | " + " | ".join(vals) + " |")
        return lines

    def km(v):
        return f"{v:,.0f}" if v >= 100 else f"{v:,.1f}"

    def ppl(v):
        return f"{round(v, -1 if v < 1000 else -2):,.0f}"

    future = [lay for lay in lays if lay["year"] is not None]
    lines = [
        f"# Gap-repair width — {cfg['groups'][group]['label']}",
        "",
        f"*Generated by `python -m slr.cli gap-sensitivity --group {group}` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. Do not edit by hand; re-run instead.*",
        "",
        "The model seals openings through dikes and other ridges up to a width (`structures."
        f"gap_repair_m`, now {ref:.0f} m) along straight lines. Here "
        "the same 10 m model is recomputed with other widths; *no repair* keeps only the OSM "
        "locks, sluices and weirs. Structures closed, storm-surge barriers open, medians, "
        f"counted on the cells each compartment owns ({n_reg} compartments).",
        "",
        "## New flooding (km²)",
        "",
    ]
    lines += table("flooded_km2", km, future)
    lines += ["", "## Land below the water level behind defences (km²)", ""]
    lines += table("isolated_km2", km, lays)
    lines += ["", "## Inhabitants in new flooding", ""]
    lines += table("people_flooded", ppl, future)
    lines += ["", "## Inhabitants behind defences", ""]
    lines += table("people_behind", ppl, lays)
    lines += ["", "## Land-side water today (km²)", "",
              "Water connected to the sea today on the land side of the coastline, away from "
              "rivers and canals: a leak through an opening the repair did not seal.", "",
              "| " + " | ".join(w(x) for x in widths) + " |", "|" + "---:|" * len(widths),
              "| " + " | ".join(km(float(leak.get(x, float("nan")))) for x in widths) + " |"]
    key = next((lay for lay in future if lay["id"] == "ssp585_2100_q50"), future[0])
    reg = d[d["layer"] == key["id"]].pivot_table(index="region", columns="width_m",
                                                 values="flooded_km2", aggfunc="sum")
    lines += ["", f"## Per compartment: new flooding, {label(key)} (km²)", "",
              "| Compartment | " + " | ".join(w(x) for x in widths) + " |",
              "|---|" + "---:|" * len(widths)]
    labels = {r: v.get("label", r) for r, v in cfg["regions"].items()}
    for region, row in reg.iterrows():
        lines.append(f"| {labels.get(region, region)} | "
                     + " | ".join(km(row[x]) if x in row else "–" for x in widths) + " |")
    doc = ROOT / "docs" / f"gap-sensitivity-{group}.md"
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc


# ------------------------------------------------------------------------ probability of flooding


def _threshold(region: str, inflow: bool) -> dict:
    """How much must the sea level rise until a cell is flooded? For one compartment.

    The result is saved as ``_threshold__closed.tif`` (metres above today's water level). With
    ``inflow``, the results of the neighbours are used as further starting points.
    Returns for each neighbour whether it must be calculated again, because a value in
    the overlap has become lower by more than 1 cm.
    """
    import numpy as np
    import rasterio

    from slr import connect, flood, sealevel

    p = _prepare(region)
    cfg, m, res = p["cfg"], p["m"], p["res"]
    tr, shape = m["transform"], m["max"].shape
    crest = connect.close_gaps(m["max"], int(round(cfg["structures"]["gap_repair_m"] / res)))
    t = _terrain(p, crest)
    overlaps = _overlaps(region, tr, shape)

    # The threshold file of a compartment.
    def path(k: str) -> Path:
        return ROOT / cfg["web"]["out_dir"].format(region=k) / "geotiff" / "_threshold__closed.tif"

    s_cfg = cfg["sea_surface"]
    surface0 = sealevel.idw_grid(p["xy"], p["base"], tr, shape, s_cfg["idw_power"],
                                 s_cfg["coarse_res_m"])
    tidal = flood_layer(t, surface0, "closed", None, p["xy"][p["in_region"]], cfg,
                        _inflow(overlaps, _connected_path(cfg, "present__closed"), shape)
                        )["tidal_water"]
    # cost = the rise that is needed until water can flow through this cell.
    barrier = p["gates"] | p["docks"]
    cost = np.full(shape, np.inf, dtype="float32")
    ok = p["land"] & ~barrier
    flow = (ok | p["partly_void"]) & ~barrier  # the same rule as in _flow
    cost[flow] = crest[flow] - surface0[flow]
    # Land in front of the coastline is reached as soon as the water is above its ground, as in
    # flood_layer.
    sea_land = p["sea_side"] & ok
    cost[sea_land] = m["mean"][sea_land] - surface0[sea_land]
    cost[((p["water"] & ~p["partly_void"]) | tidal) & ~barrier] = -np.inf
    theirs, before = None, None
    if inflow:
        theirs = np.full(shape, np.nan, dtype="float32")
        for o in overlaps:
            near = _read_box(path(o["region"]), o["box"])
            theirs[o["cells"]] = np.where(o["theirs"], near, theirs[o["cells"]])
        with rasterio.open(path(region)) as ds:
            before = ds.read(1)
    thr = flood.flood_threshold(cost, (tidal & ~barrier) | sea_land, m["mean"] - surface0, theirs)
    del cost, crest, theirs
    # Only land counts, no rivers and no water of today.
    thr[~(ok & ~p["channels"] & ~p["flat_fill"] & ~tidal)] = np.nan
    with rasterio.open(path(region), "w", driver="GTiff", height=shape[0], width=shape[1],
                       count=1, dtype="float32", crs=analysis_crs(), transform=tr,
                       nodata=np.nan, compress="deflate", predictor=3, tiled=True) as ds:
        ds.write(thr, 1)
        ds.descriptions = ("rise above today's water level at which the cell floods, m",)
    if before is None:
        return {o["region"]: True for o in overlaps}
    fell = np.nan_to_num(thr, nan=np.inf) < np.nan_to_num(before, nan=np.inf) - 0.01
    return {o["region"]: bool((fell[o["cells"]] & ~o["theirs"]).any()) for o in overlaps}


def uncertainty(group: str = "northern_germany", regions: list[str] | None = None) -> Path:
    """How likely is new flooding in each cell?

        python -m slr.cli uncertainty --group northern_germany

    First, the rise at which each cell floods is calculated once (see ``_threshold``). A cell is
    flooded in a scenario if the rise is larger than this value. But the input data have errors:

    - terrain: ``uncertainty.dem_sigma_m``
    - water level between the gauges: error from leaving out one gauge at a time (RMSE)
    - projection: the range between the 17th and the 83rd percentile

    With these errors (normal distribution), the probability of flooding follows for each cell.
    Written per compartment and layer: the area that floods almost certainly, probably and
    possibly, and the inhabitants. Once with the data errors only and once with the projection.

    ``regions``: calculate only these compartments and keep the other results. Writes
    uncertainty.csv and a page in docs/.
    """
    import csv

    import numpy as np
    import rasterio
    from scipy.special import ndtr

    from slr import atlas, exposure, sealevel

    cfg = load("prototype")
    u_cfg = cfg["uncertainty"]
    s_dem = float(u_cfg["dem_sigma_m"])
    hi, lo = float(u_cfg["likely"]), float(u_cfg["possible"])
    s_cfg = cfg["sea_surface"]
    _c, comps, _z = atlas._compartments(group)
    out = ROOT / cfg["atlas"]["out_dir"].format(group=group)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "uncertainty.csv"
    fields = ["region", "layer", "sigma_data_m", "sigma_slr_m", "model_km2", "threshold_km2",
              "agree_km2", "exp_data_km2", "high_data_km2", "poss_data_km2", "exp_total_km2",
              "high_total_km2", "poss_total_km2", "people_model", "people_exp_data",
              "people_high_data", "people_poss_data", "people_exp_total", "people_poss_total"]
    kept = [] if not (regions and path.exists()) else [
        r for r in csv.DictReader(open(path, encoding="utf-8")) if r["region"] not in regions]
    chosen = [c["region"] for c in comps if not regions or c["region"] in regions]
    for region in chosen:
        _threshold(region, inflow=False)
        print(f"    {region}: threshold", flush=True)
    # Compare with the neighbours until nothing changes. This needs all compartments.
    todo = [] if regions else list(chosen)
    while todo:
        region = todo.pop(0)
        fell = _threshold(region, inflow=True)
        todo += [k for k, yes in fell.items() if yes and k not in todo]
        print(f"    {region}: threshold with inflow, {len(todo)} to go", flush=True)
    rows = []
    for i, c in enumerate(comps):
        region = c["region"]
        if region not in chosen:
            continue
        t0 = time.time()
        reg = cfg["regions"][region]
        gauges = _gauges(tuple(reg["bounds"]), s_cfg["gauge_margin_m"],
                         reg.get("sea", "north_sea"))
        xy = np.column_stack([gauges.geometry.x, gauges.geometry.y])
        gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
        with rasterio.open(gdir / "_threshold__closed.tif") as ds:
            thr, tr, shape, res = ds.read(1), ds.transform, ds.shape, ds.transform.a

        # Values at the gauges, spread over all cells.
        def field(values, tr=tr, shape=shape, xy=xy):
            return sealevel.idw_grid(xy, values, tr, shape, s_cfg["idw_power"],
                                     s_cfg["coarse_res_m"])

        owned = atlas._owned(comps, i, tr, shape)
        people = exposure.population_on_grid(tr, shape)
        # Cells that flood only above 8 m are out of reach for all scenarios.
        cand = owned & np.isfinite(thr) & (thr < 8.0)
        idx = np.flatnonzero(cand)
        th, pp = thr.ravel()[idx], people.ravel()[idx]
        cell = res * res / 1e6
        rmse = float(c["manifest"]["idw_loo_rmse_m"])
        # Both data errors together.
        s_data = float(np.hypot(s_dem, rmse))
        for sc in cfg["scenarios"]:
            years = [None] if "ar6" not in sc else cfg["years"]
            for year in years:
                if "ar6" in sc:
                    r = {q: sealevel.rise_at_gauges(
                        gauges, sc["ar6"]["scenario"], year, quantile=q,
                        confidence=sc["ar6"]["confidence"])["rise_m"].to_numpy()
                        for q in (0.17, 0.5, 0.83)}
                    # 1.908 standard deviations lie between the 17th and the 83rd percentile.
                    rise = field(r[0.5]).ravel()[idx]
                    s_slr = field((r[0.83] - r[0.17]) / 1.908).ravel()[idx]
                    lid = f"{sc['id']}_{year}_q50"
                else:
                    rise, s_slr, lid = np.zeros(idx.size), np.zeros(idx.size), sc["id"]
                with rasterio.open(gdir / f"{lid}__closed_depth.tif") as ds:
                    model = np.isfinite(ds.read(1)) & owned
                det = th < rise
                # Probability: data errors only (p_data), and with the projection (p_tot).
                p_data = ndtr((rise - th) / s_data)
                p_tot = ndtr((rise - th) / np.hypot(s_data, s_slr))
                mdl = model.ravel()[idx]
                rows.append({
                    "region": region, "layer": lid, "sigma_data_m": round(s_data, 3),
                    "sigma_slr_m": round(float(s_slr.mean()) if s_slr.size else 0.0, 3),
                    "model_km2": round(float(model.sum()) * cell, 3),
                    "threshold_km2": round(float(det.sum()) * cell, 3),
                    "agree_km2": round(float((det & mdl).sum()) * cell, 3),
                    "exp_data_km2": round(float(p_data.sum()) * cell, 3),
                    "high_data_km2": round(float((p_data >= hi).sum()) * cell, 3),
                    "poss_data_km2": round(float((p_data >= lo).sum()) * cell, 3),
                    "exp_total_km2": round(float(p_tot.sum()) * cell, 3),
                    "high_total_km2": round(float((p_tot >= hi).sum()) * cell, 3),
                    "poss_total_km2": round(float((p_tot >= lo).sum()) * cell, 3),
                    "people_model": round(float(people[model].sum()), 1),
                    "people_exp_data": round(float((pp * p_data).sum()), 1),
                    "people_high_data": round(float(pp[p_data >= hi].sum()), 1),
                    "people_poss_data": round(float(pp[p_data >= lo].sum()), 1),
                    "people_exp_total": round(float((pp * p_tot).sum()), 1),
                    "people_poss_total": round(float(pp[p_tot >= lo].sum()), 1)})
                del model
        print(f"    [{i + 1}/{len(comps)}] {region}: sigma {s_data:.3f} m, "
              f"{(time.time() - t0) / 60:.1f} min", flush=True)
        del thr, owned, people
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(kept + rows)
    return _uncertainty_doc(group, path, cfg)


def _uncertainty_doc(group: str, path: Path, cfg) -> Path:
    """Write the page docs/uncertainty-<group>.md from the table."""
    import pandas as pd

    d = pd.read_csv(path)
    u = cfg["uncertainty"]
    names = {s["id"]: s["label"] for s in cfg["scenarios"]}
    labels = {r: v.get("label", r) for r, v in cfg["regions"].items()}
    tot = d.groupby("layer").sum(numeric_only=True)

    def km(v):
        return f"{v:,.0f}" if v >= 100 else f"{v:,.1f}"

    def ppl(v):
        return f"{round(v, -1 if v < 1000 else -2):,.0f}"

    def label(lid):
        if lid == "present":
            return "Today"
        sc, year = lid.rsplit("_", 2)[0], lid.rsplit("_", 2)[1]
        return f"{names.get(sc, sc)} {year}"

    order = [lid for lid in ["present"] + [
        f"{s['id']}_{y}_q50" for s in cfg["scenarios"] if "ar6" in s for y in cfg["years"]]
        if lid in tot.index]
    agree = tot["agree_km2"] / tot[["model_km2", "threshold_km2"]].max(axis=1).clip(lower=1e-9)
    lines = [
        f"# Uncertainty — {cfg['groups'][group]['label']}",
        "",
        f"*Generated by `python -m slr.cli uncertainty --group {group}` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. Do not edit by hand; re-run instead.*",
        "",
        "How certain is the new flooding of each scenario, given the errors of the inputs? "
        "For every land cell the model gives the rise above today's water "
        "level at which it floods, connectivity included. A cell floods with probability "
        "Φ((rise − threshold) / σ), the errors taken as normal and as one shift common to an "
        "area:",
        "",
        f"- **Terrain:** σ = {u['dem_sigma_m']:.2f} m, the stated vertical accuracy of DGM1.",
        "- **Water level between the gauges:** σ = the compartment's leave-one-out RMSE.",
        "- **Projection:** σ = half the AR6 likely range (17th to 83rd percentile) / 0.954.",
        "",
        f"*High confidence*: probability at least {u['likely']:.0%}. *Possible*: at least "
        f"{u['possible']:.0%}. *Expected*: the probability-weighted area. Structures closed, "
        "barriers open, median rise, counted on the cells each compartment owns.",
        "",
        "## New flooding, data errors (terrain and water level)",
        "",
        "| Layer | Model (km²) | High confidence | Expected | Possible |",
        "|---|---:|---:|---:|---:|",
    ]
    for lid in order:
        r = tot.loc[lid]
        lines.append(f"| {label(lid)} | {km(r['model_km2'])} | {km(r['high_data_km2'])} | "
                     f"{km(r['exp_data_km2'])} | {km(r['poss_data_km2'])} |")
    lines += ["", "## New flooding, data errors and projection spread", "",
              "| Layer | Model (km²) | High confidence | Expected | Possible |",
              "|---|---:|---:|---:|---:|"]
    for lid in order[1:]:
        r = tot.loc[lid]
        lines.append(f"| {label(lid)} | {km(r['model_km2'])} | {km(r['high_total_km2'])} | "
                     f"{km(r['exp_total_km2'])} | {km(r['poss_total_km2'])} |")
    lines += ["", "## Inhabitants in new flooding, data errors", "",
              "| Layer | Model | High confidence | Expected | Possible |",
              "|---|---:|---:|---:|---:|"]
    for lid in order:
        r = tot.loc[lid]
        lines.append(f"| {label(lid)} | {ppl(r['people_model'])} | "
                     f"{ppl(r['people_high_data'])} | {ppl(r['people_exp_data'])} | "
                     f"{ppl(r['people_poss_data'])} |")
    sig = d.groupby("region")[["sigma_data_m", "sigma_slr_m"]].first()
    slr_2100 = d[d["layer"] == "ssp245_2100_q50"].set_index("region")["sigma_slr_m"]
    lines += ["", "## σ per compartment", "",
              "Data σ = √(terrain² + water level²). The 95 % interval of a depth or of the level "
              "at which a cell floods is ±1.96 σ: depth classes narrower than its width imply a "
              "precision the data does not have.", "",
              "| Compartment | Data σ (m) | ±1.96 σ (m) | Projection σ, SSP2-4.5 2100 (m) |",
              "|---|---:|---:|---:|"]
    for region, r in sig.iterrows():
        lines.append(f"| {labels.get(region, region)} | {r['sigma_data_m']:.3f} | "
                     f"{1.96 * r['sigma_data_m']:.2f} | {slr_2100.get(region, float('nan')):.3f} |")
    lines += ["", "## Check: thresholds against the model", "",
              "Cells whose threshold lies below the scenario's rise, against the model's own new "
              "flooding: the shared area over the larger of the two. Below 100 % where the rise "
              "varies along a path, which the threshold (one rise per cell) does not see.", "",
              "| Layer | Model (km²) | Threshold (km²) | Shared |", "|---|---:|---:|---:|"]
    for lid in order[1:]:
        r = tot.loc[lid]
        lines.append(f"| {label(lid)} | {km(r['model_km2'])} | {km(r['threshold_km2'])} | "
                     f"{agree[lid]:.1%} |")
    doc = ROOT / "docs" / f"uncertainty-{group}.md"
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc


# --------------------------------------------------------------------------- model with 1 m cells


def _upsample(arr, transform, bounds, factor: int):
    """Cut out an area of a coarse grid and split each cell into ``factor`` x ``factor`` cells."""
    import numpy as np

    left, bottom, right, top = bounds
    res = transform.a
    c0, c1 = (int(round((v - transform.c) / res)) for v in (left, right))
    r0, r1 = (int(round((transform.f - v) / res)) for v in (top, bottom))
    return np.repeat(np.repeat(arr[r0:r1, c0:c1], factor, axis=0), factor, axis=1)


def _box_slices(outer, inner, res: float) -> tuple:
    """Rows and columns of a small box inside the grid of a larger box."""
    r0, r1 = (int(round((outer[3] - v) / res)) for v in (inner[3], inner[1]))
    c0, c1 = (int(round((v - outer[0]) / res)) for v in (inner[0], inner[2]))
    return slice(r0, r1), slice(c0, c1)


def _detail_terrain(ext, sources, res: float, sea: str, cfg: dict, coarse: dict, snap,
                    areas) -> dict:
    """The terrain with 1 m cells for one tile, prepared in the same way as for 10 m cells.

    The sea side and the filled water surfaces are taken from the 10 m result (``coarse``).
    """
    from slr import connect, dem

    m = dem.block_mosaic(ext, sources, res)
    heights, covered, transform = m["mean"], m["covered"], m["transform"]
    water = covered & (m["void"] >= cfg["grid"]["void_water_fraction"])
    del m
    sea_side = _upsample(coarse["sea_side"], coarse["transform"], ext, coarse["factor"])
    open_sea = sea_side & ~covered
    if sea == "baltic":
        open_sea |= sea_side & covered  # as in _prepare: everything on the sea side is water
    # A cell without height is only water if its whole 10 m cell has no ground.
    partly_void = water & _upsample(coarse["partly_void"], coarse["transform"], ext,
                                    coarse["factor"]) & ~open_sea
    water |= open_sea
    gates, docks, channels, _counts = connect.structure_masks(
        snap, transform, heights.shape, cfg["structures"])
    channels |= connect.water_area_mask(areas, transform, heights.shape)  # lakes as well
    return {
        "mean": heights, "crest": heights,
        "crest_closed": connect.close_gaps(
            heights, int(round(cfg["structures"]["gap_repair_m"] / res))),
        "land": covered & ~water, "water": water, "partly_void": partly_void,
        "open_sea": open_sea, "sea_side": sea_side, "channels": channels,
        "flat_fill": _upsample(coarse["flat_fill"], coarse["transform"], ext, coarse["factor"]),
        "gates": gates, "docks": docks, "transform": transform, "covered": covered,
    }


def _skip_tile(core, region: str, coarse: dict, gdir: Path, level_m: float, bounds,
               others) -> bool:
    """Can this tile be left out of the 1 m model? The map then shows the 10 m result there.

    Yes, if it contains no terrain, if all its land is higher than ``level_m``, or if it belongs
    completely to a neighbouring compartment.
    """
    import glob

    import numpy as np
    import rasterio

    left, bottom, right, top = core
    xs = np.linspace(left, right, 9)
    ys = np.linspace(bottom, top, 9)
    gx, gy = np.meshgrid(xs, ys)

    # Distance to the closest edge of a box.
    def depth(b):
        return np.minimum.reduce([gx - b[0], b[2] - gx, gy - b[1], b[3] - gy])

    mine = depth(bounds)
    if others and not (mine >= np.max([depth(o) for o in others], axis=0)).any():
        return True
    cache = glob.glob(str(ROOT / "data" / "interim" / "prototype" / f"{region}_*_10m_mosaic.tif"))
    if not cache:
        return False
    with rasterio.open(cache[0]) as ds:
        w = ds.window(*core)
        mean, void = ds.read(2, window=w), ds.read(3, window=w)
    ground = np.isfinite(void) & (void < 0.5)
    if not np.isfinite(void).any():
        return True
    if (np.isfinite(void) & (void >= 0.5)).any():
        return False
    return bool(ground.any() and np.nanmin(np.where(ground, mean, np.inf)) > level_m)


def run_detail(window: str | None = None, bounds=None, tile_m: float | None = None,
               out_name: str | None = None, region: str | None = None,
               inflow: bool = False) -> Path:
    """The flood model with 1 m cells, for a small window or for a whole compartment.

        python -m slr.cli detail --window kleinensiel
        python -m slr.cli detail --coast [--region weser_bremen]

    One compartment with 1 m cells is too large for the memory, so it is split into tiles. The
    water must still flow correctly from tile to tile. This is done in two rounds:

    1. In each tile, connected areas get a number. The numbers along the edges are saved.
    2. Areas that touch each other across the edges are joined. An area is flooded if any part
       of it is reached by the sea. Then each tile is calculated again with this knowledge.

    The flood starts at the open sea and in the cells that the 10 m model has found to be
    connected to the sea. So the 10 m model must have been calculated before.

    ``window`` is the name of a window in ``detail.windows``; ``bounds``, ``tile_m`` and
    ``out_name`` are other values for tests. With ``region`` the whole compartment is
    calculated instead of a window, and tiles that cannot flood are left out (see
    ``_skip_tile``). With ``inflow`` the 1 m results of the neighbours are also used as
    starting points.

    Writes for each layer a GeoTIFF (band 1: water depth as a code, 0 = not newly flooded;
    band 2: 1 = dry behind defences), one GeoTIFF with the terrain for the map, and a table that
    compares 1 m and 10 m.
    """
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.windows import Window
    from scipy import ndimage, sparse
    from scipy.sparse import csgraph

    from slr import acquire, connect, dem, sealevel

    cfg = load("prototype")
    d_cfg = cfg["detail"]
    coast = region is not None
    if coast:
        c_cfg = d_cfg["coast"]
        win = {"label": cfg["regions"][region]["label"], "bounds": cfg["regions"][region]["bounds"]}
        window = region
    else:
        win = d_cfg["windows"][window]
        region = win["region"]
    reg = cfg["regions"][region]
    sources = reg.get("sources") or next(
        g["sources"] for g in cfg["groups"].values() if region in g["regions"]
    )
    sea = reg.get("sea", "north_sea")
    comp = ROOT / cfg["web"]["out_dir"].format(region=region)
    gdir = comp / "geotiff"
    manifest = json.loads((comp / "web" / "manifest.json").read_text(encoding="utf-8"))
    # Two variants exist only with 10 m cells: "Dikes removed" and "Barriers shut". For them the
    # map shows the 10 m result.
    layers = [lay for lay in manifest["layers"]
              if lay["variant"] not in ("no_dikes", "barriers_closed")]
    if coast:  # only the chosen layers, starting with today
        layers = [lay for lay in layers if lay["id"] in set(c_cfg["layers"])]
    if not all((gdir / f"{lay['id']}_connected.tif").exists() for lay in layers):
        raise SystemExit(f"{region}: no 10 m connectivity on disk to seed the 1 m tiles. "
                         f"Run first: python -m slr.cli prototype --region {region}")
    res = float(d_cfg["res_m"])
    coarse_res = float(cfg["grid"]["compute_res_m"])
    factor = int(round(coarse_res / res))
    left, bottom, right, top = (float(v) for v in (bounds or win["bounds"]))
    cl, cb, cr, ct = (float(v) for v in reg["bounds"])
    if not (cl <= left < right <= cr and cb <= bottom < top <= ct):
        raise SystemExit(f"{window}: bounds must lie inside compartment {region} {reg['bounds']}")
    if any(v % coarse_res for v in (left, bottom, right, top)):
        raise SystemExit(f"{window}: bounds must be multiples of {coarse_res:g} m")
    tile, halo = float(tile_m or d_cfg["tile_m"]), float(d_cfg["halo_m"])
    out = (ROOT / c_cfg["out_dir"].format(region=region) if coast
           else ROOT / d_cfg["out_dir"].format(window=out_name or window))
    (out / "geotiff").mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # Tide gauges and water levels, the same as in the 10 m model.
    sc_cfg = cfg["sea_surface"]
    gauges = _gauges((cl, cb, cr, ct), sc_cfg["gauge_margin_m"], sea)
    xy = np.column_stack([gauges.geometry.x, gauges.geometry.y])
    base = gauges["base_level_m"].to_numpy()
    scen = {s["id"]: s for s in cfg["scenarios"]}
    levels = {}
    for lay in layers:
        sc = scen[lay["scenario"]]
        if lay["base_id"] in levels:
            continue
        rise = np.zeros(len(gauges)) if "ar6" not in sc else sealevel.rise_at_gauges(
            gauges, sc["ar6"]["scenario"], lay["year"], quantile=lay["quantile"],
            confidence=sc["ar6"]["confidence"],
        )["rise_m"].to_numpy()
        if rise.min() < 0:
            raise ValueError(f"{lay['base_id']}: a fall in sea level breaks the reuse of today's "
                             "seeds for later levels (run_detail docstring)")
        levels[lay["base_id"]] = base + rise
    if any(lay["scenario"] != "present" for lay in layers[:1]):
        raise ValueError(f"{region}: the manifest must list today's level first")

    # Per neighbour: folder of its 1 m result, overlapping area, and the cells that belong to it.
    theirs = []
    with rasterio.open(gdir / "_masks.tif") as ds:
        if coast and inflow:
            for o in _overlaps(region, ds.transform, ds.shape):
                own = np.zeros(ds.shape, dtype=bool)
                own[o["cells"]] = o["theirs"]
                theirs.append((_coast_dir(cfg, o["region"]), o["box"], own))
        coarse = {"sea_side": ds.read(1).astype(bool), "flat_fill": ds.read(2).astype(bool),
                  "partly_void": ds.read(3).astype(bool),
                  "transform": ds.transform, "factor": factor}
    snap = acquire.acquire_structures(region)
    areas, _wcounts = connect.water_areas(acquire.acquire_water_areas(region))
    step = float(cfg["web"]["depth_step_m"])
    lo, hi = cfg["web"]["elev_stretch_m"]
    structure = ndimage.generate_binary_structure(
        2, 2 if cfg["connectivity"]["connectivity"] == 8 else 1)

    # Output files. Every tile writes complete blocks of the file, so no block is written twice.
    width, height = int(round((right - left) / res)), int(round((top - bottom) / res))
    tile_px = int(round(tile / res))
    block = next((b for b in range(512, 15, -16) if tile_px % b == 0), 256)
    profile = {"driver": "GTiff", "width": width, "height": height, "dtype": "uint8",
               "crs": analysis_crs(), "transform": from_origin(left, top, res, res),
               "nodata": None, "compress": "deflate", "tiled": True,
               "blockxsize": block, "blockysize": block, "BIGTIFF": "IF_SAFER"}
    paths = {lay["id"]: out / "geotiff" / f"{lay['id']}.tif" for lay in layers}
    for p in paths.values():
        with rasterio.open(p, "w", count=2, **profile) as ds:
            ds.descriptions = (f"new flooding, depth / {step} m",
                               "below the level, behind defences")
    terrain_path = out / "geotiff" / "_terrain.tif"
    with rasterio.open(terrain_path, "w", count=3, **profile) as ds:
        ds.descriptions = ("hillshade", f"elevation code {lo} to {hi} m NHN", "water today")

    # Split the area into tiles. Each tile is calculated with a margin (``halo_m``) around it.
    tiles = []
    for y1 in np.arange(top, bottom, -tile):
        for x0 in np.arange(left, right, tile):
            core = (x0, max(bottom, y1 - tile), min(right, x0 + tile), y1)
            tiles.append({
                "core": core,
                "ext": (max(cl, core[0] - halo), max(cb, core[1] - halo),
                        min(cr, core[2] + halo), min(ct, core[3] + halo)),
                # The area for the numbering: the tile and one more cell on each side.
                "lab": (max(left, core[0] - res), max(bottom, core[1] - res),
                        min(right, core[2] + res), min(top, core[3] + res)),
            })
    # Find the tiles that can be left out.
    if coast:
        top_level = max(float(v.max()) for k, v in levels.items()
                        if any(lay["base_id"] == k for lay in layers))
        others = [cfg["regions"][r]["bounds"] for g in cfg["groups"].values()
                  if region in g["regions"] for r in g["regions"] if r != region]
        for tl in tiles:
            tl["skip"] = _skip_tile(tl["core"], region, coarse, gdir, top_level
                                    + float(c_cfg["skip_above_level_m"]), reg["bounds"], others)
    n_run = sum(not tl.get("skip") for tl in tiles)
    print(f"{window}: {width} x {height} cells at {res:g} m, {n_run} of {len(tiles)} tiles of "
          f"{tile / 1000:g} km + {halo:g} m overlap, {len(layers)} layers, 2 passes", flush=True)

    def level(t, lay, today):
        """Water level, flow paths and starting cells of one layer in one tile."""
        variant = lay["variant"]
        surface = sealevel.idw_grid(xy, levels[lay["base_id"]], t["transform"],
                                    t["mean"].shape, sc_cfg["idw_power"], sc_cfg["coarse_res_m"])
        f = _flow(t, surface, variant)
        if lay["scenario"] == "present":
            today[variant] = _today_seed(t, f["below_all"], f["barrier"])
        # Low land in front of the coastline is reached at every water level.
        low = _sea_side_low(t, f, variant)
        passable = f["passable"] | today[variant] | low
        with rasterio.open(gdir / f"{lay['id']}_connected.tif") as ds:
            w10 = ds.window(*t["ext"])
            c10 = ds.read(1, window=w10).astype(bool)
            t10 = ds.window_transform(w10)
        seeds = today[variant] | low | (_upsample(c10, t10, t["ext"], factor) & passable)
        for d1, box, own in theirs:
            b = (max(box[0], t["ext"][0]), max(box[1], t["ext"][1]),
                 min(box[2], t["ext"][2]), min(box[3], t["ext"][3]))
            if b[0] < b[2] and b[1] < b[3]:
                wet = _read_box(d1 / "geotiff" / f"{lay['id']}.tif", b) > 0
                cells = _box_slices(t["ext"], b, res)
                seeds[cells] |= (wet & _upsample(own, coarse["transform"], b, factor)
                                 & passable[cells])
        return surface, f, passable, seeds

    # Round 1: number the connected areas and save the numbers along the edges.
    frames, found = [], {lay["id"]: [] for lay in layers}
    for i, tl in enumerate(tiles, 1):
        t1 = time.time()
        if tl.get("skip"):
            frames.append(np.zeros(0, dtype=np.int64))
            for lay in layers:
                found[lay["id"]].append(
                    (0, np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.int32)))
            continue
        t = _detail_terrain(tl["ext"], sources, res, sea, cfg, coarse, snap, areas)
        t["ext"] = tl["ext"]
        rs, cs = _box_slices(tl["ext"], tl["lab"], res)
        hh, ww = rs.stop - rs.start, cs.stop - cs.start
        band = np.zeros((hh, ww), dtype=bool)
        band[:2] = band[-2:] = True
        band[:, :2] = band[:, -2:] = True
        br, bc = np.nonzero(band)
        wr0 = int(round((top - tl["lab"][3]) / res))
        wc0 = int(round((tl["lab"][0] - left) / res))
        frames.append((br + wr0).astype(np.int64) * width + (bc + wc0))
        today = {}
        for lay in layers:
            _surface, _f, passable, seeds = level(t, lay, today)
            lab, n = ndimage.label(passable[rs, cs], structure=structure)
            held = np.unique(lab[seeds[rs, cs]])
            found[lay["id"]].append((n, held[held > 0], lab[band]))
        del t, today
        print(f"  pass 1 [{i}/{len(tiles)}] {(time.time() - t1) / 60:.1f} min", flush=True)

    # Join the tiles: numbers that share a cell belong to the same area.
    cells = np.concatenate(frames)
    joined = {}
    for lid, per_tile in found.items():
        offs = np.cumsum([0] + [n for n, _h, _f in per_tile])
        gid = np.concatenate([np.where(fl > 0, fl + offs[k], 0)
                              for k, (_n, _h, fl) in enumerate(per_tile)])
        keep = gid > 0
        order = np.argsort(cells[keep], kind="stable")
        c, g = cells[keep][order], gid[keep][order]
        same = c[1:] == c[:-1]
        graph = sparse.coo_matrix((np.ones(int(same.sum()), dtype=bool),
                                   (g[:-1][same], g[1:][same])),
                                  shape=(offs[-1] + 1, offs[-1] + 1))
        _nc, area = csgraph.connected_components(graph, directed=False)
        held = np.concatenate([h + offs[k] for k, (_n, h, _f) in enumerate(per_tile)])
        hit = np.zeros(area.max() + 1, dtype=bool)
        hit[area[held]] = True
        conn = hit[area]
        joined[lid] = [(n, np.flatnonzero(conn[offs[k] + 1:offs[k] + n + 1]) + 1)
                       for k, (n, _h, _f) in enumerate(per_tile)]
    del found, frames, cells

    # Round 2: the same tiles again. Now it is known which areas the sea reaches.
    cell_km2 = res * res / 1e6
    highlight = float(cfg["web"]["highlight_depth_m"])
    stats = {lay["id"]: {"flooded": 0, "isolated": 0, "deep": 0} for lay in layers}
    for i, tl in enumerate(tiles):
        t1 = time.time()
        if tl.get("skip"):
            continue
        t = _detail_terrain(tl["ext"], sources, res, sea, cfg, coarse, snap, areas)
        t["ext"] = tl["ext"]
        rs, cs = _box_slices(tl["ext"], tl["lab"], res)
        core = tl["core"]
        core_ext = _box_slices(tl["ext"], core, res)
        csl = _box_slices(tl["lab"], core, res)
        out_win = Window(int(round((core[0] - left) / res)), int(round((top - core[3]) / res)),
                         int(round((core[2] - core[0]) / res)),
                         int(round((core[3] - core[1]) / res)))
        today, tidal = {}, {}
        for lay in layers:
            lid, variant = lay["id"], lay["variant"]
            surface, f, passable, _seeds = level(t, lay, today)
            lab, n = ndimage.label(passable[rs, cs], structure=structure)
            n1, conn_labels = joined[lid][i]
            if n != n1:
                raise RuntimeError(f"{lid}: tile {i} labelled {n} areas, {n1} in pass 1")
            lut = np.zeros(n + 1, dtype=bool)
            lut[conn_labels] = True
            connected = lut[lab]
            if lay["scenario"] == "present":
                tidal[variant] = t["water"][rs, cs] | (f["below_all"][rs, cs] & connected)
            fl, iso, dep = _classify(f["below"][rs, cs], connected, tidal[variant],
                                     t["mean"][rs, cs], surface[rs, cs])
            fl, iso, dep = fl[csl], iso[csl], dep[csl]
            code = np.where(fl, np.clip(np.round(np.nan_to_num(dep) / step), 1, 255), 0)
            with rasterio.open(paths[lid], "r+") as ds:
                ds.write(code.astype("uint8"), 1, window=out_win)
                ds.write(iso.astype("uint8"), 2, window=out_win)
            s = stats[lid]
            s["flooded"] += int(fl.sum())
            s["isolated"] += int(iso.sum())
            s["deep"] += int((fl & (np.nan_to_num(dep) >= highlight)).sum())
            del surface, f, passable, lab, lut, connected, fl, iso, dep, code
        # Hillshade, height colours and water for the map.
        shade = dem.hillshade(t["mean"], res)[core_ext]
        elev = t["mean"][core_ext]
        wet = ((tidal["closed"] | t["docks"][rs, cs]) & t["covered"][rs, cs])[csl]
        with rasterio.open(terrain_path, "r+") as ds:
            ds.write(np.where(np.isfinite(shade), np.round(shade * 254) + 1, 0)
                     .astype("uint8"), 1, window=out_win)
            ds.write(np.where(np.isfinite(elev),
                              np.clip(np.round((elev - lo) / (hi - lo) * 254) + 1, 1, 255), 0)
                     .astype("uint8"), 2, window=out_win)
            ds.write((wet * 255).astype("uint8"), 3, window=out_win)
        del t, today, tidal, shade, elev, wet
        print(f"  pass 2 [{i + 1}/{len(tiles)}] tile E{core[0] / 1000:.0f} "
              f"N{core[1] / 1000:.0f} {(time.time() - t1) / 60:.1f} min", flush=True)

    # Add smaller versions of the pictures, so the map can zoom out quickly.
    from rasterio.enums import Resampling

    for p in [*paths.values(), terrain_path]:
        with rasterio.open(p, "r+") as ds:
            ds.build_overviews([2, 4, 8, 16], Resampling.nearest)

    # Compare the 1 m result with the 10 m result in the same area.
    rows = []
    for lay in layers:
        lid = lay["id"]
        with rasterio.open(gdir / f"{lid}_depth.tif") as ds:
            w10 = ds.window(left, bottom, right, top)
            d10 = ds.read(1, window=w10)
            km2_10 = ds.transform.a * ds.transform.a / 1e6
        with rasterio.open(gdir / f"{lid}_isolated.tif") as ds:
            i10 = ds.read(1, window=ds.window(left, bottom, right, top))
        s = stats[lid]
        rows.append({
            "layer": lid, "scenario": lay["scenario"], "year": lay["year"],
            "quantile": lay["quantile"], "variant": lay["variant"],
            "flooded_10m_km2": round(float(np.isfinite(d10).sum()) * km2_10, 3),
            "flooded_1m_km2": round(s["flooded"] * cell_km2, 3),
            "deep_10m_km2": round(float((np.nan_to_num(d10) >= highlight).sum()) * km2_10, 3),
            "deep_1m_km2": round(s["deep"] * cell_km2, 3),
            "isolated_10m_km2": round(float(i10.sum()) * km2_10, 3),
            "isolated_1m_km2": round(s["isolated"] * cell_km2, 3),
        })
    import csv

    # This table is written last. If it exists, the run is complete.
    with open(out / "summary.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if out_name is None and not coast:  # the page is only written for windows
        _detail_doc(window, win, cfg, manifest, rows, (left, bottom, right, top), highlight)
    print(f"done in {(time.time() - t0) / 60:.1f} min -> {out}", flush=True)
    return out


def _coast_dir(cfg: dict, region: str) -> Path:
    """Folder of the 1 m results of a compartment."""
    return ROOT / cfg["detail"]["coast"]["out_dir"].format(region=region)


def _coast_border_km2(region: str, step: int = 10) -> float:
    """How much land is dry here but flooded in the 1 m result of a neighbour? In km2.

    Only every ``step``-th cell is read, which is much faster. The largest value of all layers
    and neighbours is returned.
    """
    import rasterio
    from rasterio.transform import from_origin

    cfg = load("prototype")
    b = cfg["regions"][region]["bounds"]
    shape = (round((b[3] - b[1]) / step), round((b[2] - b[0]) / step))

    def sample(r: str, lid: str, box, band: int):
        shp = (round((box[3] - box[1]) / step), round((box[2] - box[0]) / step))
        with rasterio.open(_coast_dir(cfg, r) / "geotiff" / f"{lid}.tif") as ds:
            return ds.read(band, window=ds.window(*box), out_shape=shp) > 0

    worst = 0.0
    for o in _overlaps(region, from_origin(b[0], b[3], step, step), shape):
        for lid in cfg["detail"]["coast"]["layers"]:
            lost = (o["theirs"] & sample(o["region"], lid, o["box"], 1)
                    & sample(region, lid, o["box"], 2))
            worst = max(worst, float(lost.sum()) * step * step / 1e6)
    return worst


def run_coast(group: str = "northern_germany", region: str | None = None) -> None:
    """Calculate whole compartments with 1 m cells, one after the other.

    Finished compartments are skipped. To calculate one again, delete its summary.csv. At the
    end, water may cross the borders between the compartments (``coast_borders``).
    """
    cfg = load("prototype")
    regions = [region] if region else cfg["groups"][group]["regions"]
    for i, r in enumerate(regions, 1):
        done = _coast_dir(cfg, r) / "summary.csv"
        if done.exists():
            print(f"[{i}/{len(regions)}] {r}: done, skipping", flush=True)
            continue
        print(f"[{i}/{len(regions)}] {r}: {cfg['regions'][r]['label']}", flush=True)
        run_detail(region=r)
    if region is None:
        coast_borders(group)


def coast_borders(group: str = "northern_germany") -> None:
    """Let the water of the 1 m model flow across the compartment borders.

    A compartment is calculated again if more than ``border_min_km2`` are dry here but flooded
    in the result of a neighbour. This is repeated until nothing changes.
    """
    cfg = load("prototype")
    least = float(cfg["detail"]["coast"]["border_min_km2"])
    order = cfg["groups"][group]["regions"][::-1]
    while True:
        again = 0
        for r in order:
            # A run that was interrupted has no summary.csv and is done again.
            broken = not (_coast_dir(cfg, r) / "summary.csv").exists()
            km2 = 0.0 if broken else _coast_border_km2(r)
            print(f"{r}: {'unfinished' if broken else f'{km2:.2f} km2 dry only here'}", flush=True)
            if broken or km2 > least:
                (_coast_dir(cfg, r) / "summary.csv").unlink(missing_ok=True)
                run_detail(region=r, inflow=True)
                again += 1
        if not again:
            return
        order = order[::-1]


def resolution_comparison(group: str = "northern_germany", regions: list[str] | None = None,
                          rows_10m: int = 100) -> Path:
    """Compare the results of the 1 m model and the 10 m model for each compartment.

    One 10 m cell contains exactly 100 cells of 1 m. For each 10 m cell, the share of its 1 m
    cells that flood is calculated. Areas and inhabitants are counted in the same way as on the
    results page, so the 10 m numbers are the same as there. Nothing is modelled again.

    The files are read in strips to save memory. Writes outputs/detail/coast/resolution.csv and
    a page in docs/.
    """
    import csv

    import numpy as np
    import rasterio
    from rasterio.windows import Window

    from slr import atlas, exposure

    cfg = load("prototype")
    _c, comps, _z = atlas._compartments(group)
    lays = cfg["detail"]["coast"]["layers"]
    rows = []
    for i, c in enumerate(comps):
        region = c["region"]
        d1 = ROOT / cfg["detail"]["coast"]["out_dir"].format(region=region)
        if regions and region not in regions:
            continue
        if not (d1 / "summary.csv").exists():
            print(f"  {region}: no finished 1 m run, skipped", flush=True)
            continue
        t0 = time.time()
        g10 = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
        with rasterio.open(g10 / "_masks.tif") as ds:
            tr, shape = ds.transform, (ds.height, ds.width)
        owned = atlas._owned(comps, i, tr, shape)
        people = exposure.population_on_grid(tr, shape)
        people[~owned] = 0
        cell10 = tr.a * tr.a / 1e6
        for lid in lays:
            p1 = d1 / "geotiff" / f"{lid}.tif"
            s = dict.fromkeys(("fl10", "fl1", "both", "iso10", "iso1", "iso_both",
                               "pfl10", "pfl1", "piso10", "piso1"), 0.0)
            with (rasterio.open(g10 / f"{lid}_depth.tif") as dd,
                  rasterio.open(g10 / f"{lid}_isolated.tif") as di,
                  rasterio.open(p1) as d1m):
                f = int(round(tr.a / d1m.transform.a))
                if (d1m.height, d1m.width) != (shape[0] * f, shape[1] * f) or \
                        abs(d1m.transform.c - tr.c) > 1e-6 or abs(d1m.transform.f - tr.f) > 1e-6:
                    raise RuntimeError(f"{region} {lid}: 1 m grid is not the 10 m grid x {f}")
                cell1 = d1m.transform.a ** 2 / 1e6
                for r0 in range(0, shape[0], rows_10m):
                    h = min(rows_10m, shape[0] - r0)
                    w10 = Window(0, r0, shape[1], h)
                    w1 = Window(0, r0 * f, shape[1] * f, h * f)
                    own = owned[r0:r0 + h]
                    ppl = people[r0:r0 + h]
                    fl10 = np.isfinite(dd.read(1, window=w10)) & own
                    iso10 = (di.read(1, window=w10) > 0) & own
                    # Share of the 1 m cells that flood (fl) or lie behind defences (iso).
                    share = {}
                    for band, key in ((1, "fl"), (2, "iso")):
                        b = d1m.read(band, window=w1) > 0
                        share[key] = (b.reshape(h, f, shape[1], f).sum(axis=(1, 3))
                                      / (f * f)) * own
                        del b
                    s["fl10"] += fl10.sum() * cell10
                    s["iso10"] += iso10.sum() * cell10
                    s["fl1"] += share["fl"].sum() * f * f * cell1
                    s["iso1"] += share["iso"].sum() * f * f * cell1
                    s["both"] += share["fl"][fl10].sum() * f * f * cell1
                    s["iso_both"] += share["iso"][iso10].sum() * f * f * cell1
                    s["pfl10"] += ppl[fl10].sum()
                    s["piso10"] += ppl[iso10].sum()
                    s["pfl1"] += (ppl * share["fl"]).sum()
                    s["piso1"] += (ppl * share["iso"]).sum()
            rows.append({"region": region, "layer": lid,
                         **{k: round(float(v), 3 if not k.startswith("p") else 1)
                            for k, v in s.items()}})
            print(f"    {region} {lid}: new flooding {s['fl10']:.1f} -> {s['fl1']:.1f} km2, "
                  f"behind {s['iso10']:.0f} -> {s['iso1']:.0f} km2", flush=True)
        print(f"  [{i + 1}/{len(comps)}] {region}: {(time.time() - t0) / 60:.1f} min", flush=True)
        del owned, people
    path = ROOT / "outputs" / "detail" / "coast" / "resolution.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return _resolution_doc(group, path, cfg, comps)


def _resolution_doc(group: str, path: Path, cfg: dict, comps) -> Path:
    """Write the page docs/resolution-<group>.md from the table."""
    import pandas as pd

    df = pd.read_csv(path)
    labels = {s["id"]: s["label"] for s in cfg["scenarios"]}
    names = {c["region"]: c["manifest"]["label"] for c in comps}

    def lname(lid: str) -> str:
        parts = lid.split("__")[0].split("_")
        if parts[0] == "present":
            return "Today"
        year = next(p for p in parts if p.isdigit())
        sid = "_".join(parts[:parts.index(year)])
        return f"{labels.get(sid, sid)} {year}"

    def pct(a: float, b: float) -> str:
        return f"{(b - a) / a * 100:+.0f} %" if a > 0 else "–"

    def km(v: float) -> str:
        return f"{v:,.1f}" if v < 100 else f"{v:,.0f}"

    def ppl(v: float) -> str:
        return f"{round(v, -1):,.0f}"

    tot = df.groupby("layer", sort=False).sum(numeric_only=True)
    lines = [
        f"# Effect of resolution: 1 m against 10 m — {group}",
        "",
        "*Generated by `python -m slr.cli detail-resolution` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. "
        "Do not edit by hand; re-run instead.*",
        "",
        "The same model rules at 1 m (DGM1 cells, the whole-compartment 1 m run) and at 10 m (the "
        "compartment runs behind every result), counted on the same cells: the 10 m cells each "
        "compartment owns, so the 10 m column equals the results page. Variant "
        "closed, median. *Both*: area that floods at both resolutions (of the 1 m cells inside a "
        "10 m cell that floods). Inhabitants: Zensus 2022, each 10 m cell's people times the "
        "share of it flooded at 1 m.",
        "",
        "## Whole coast",
        "",
        "| Layer | New flooding 10 m (km²) | 1 m | Change | Both | Behind defences 10 m (km²) "
        "| 1 m | Change | People new flooding 10 m | 1 m | People behind 10 m | 1 m |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for lid, r in tot.iterrows():
        lines.append(
            f"| {lname(lid)} | {km(r.fl10)} | {km(r.fl1)} | {pct(r.fl10, r.fl1)} | "
            f"{km(r.both)} | {km(r.iso10)} | {km(r.iso1)} | {pct(r.iso10, r.iso1)} | "
            f"{ppl(r.pfl10)} | {ppl(r.pfl1)} | {ppl(r.piso10)} | {ppl(r.piso1)} |")
    for lid in df["layer"].unique():
        if lid.startswith("present"):
            continue
        lines += [
            "",
            f"## Per compartment: {lname(lid)}",
            "",
            "| Compartment | New flooding 10 m (km²) | 1 m | Change | Behind defences 10 m "
            "(km²) | 1 m | Change | People new flooding 10 m | 1 m |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for _, r in df[df["layer"] == lid].iterrows():
            lines.append(
                f"| {names.get(r.region, r.region)} | {km(r.fl10)} | {km(r.fl1)} | "
                f"{pct(r.fl10, r.fl1)} | {km(r.iso10)} | {km(r.iso1)} | "
                f"{pct(r.iso10, r.iso1)} | {ppl(r.pfl10)} | {ppl(r.pfl1)} |")
    doc = ROOT / "docs" / f"resolution-{group}.md"
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc


def _detail_doc(window, win, cfg, manifest, rows, bounds, highlight) -> Path:
    """Write the page docs/detail-<window>.md, which compares 1 m and 10 m in one window."""
    labels = {s["id"]: s["label"] for s in cfg["scenarios"]}
    left, bottom, right, top = bounds
    lines = [
        f"# 1 m detail — {win['label']}",
        "",
        f"*Generated by `python -m slr.cli detail --window {window}` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. Do not edit by hand; re-run instead.*",
        "",
        f"Window E {left / 1000:.0f}–{right / 1000:.0f} km, N {bottom / 1000:.0f}–"
        f"{top / 1000:.0f} km (EPSG:25832), {(right - left) * (top - bottom) / 1e6:.0f} km², "
        f"inside compartment *{manifest['label']}*. The same rules at {cfg['detail']['res_m']} m "
        f"(DGM1 cells) and at {cfg['grid']['compute_res_m']} m (the compartment run), counted "
        "over the same window. Water arriving from beyond the window comes from the 10 m "
        "connectivity; inside it the 1 m connectivity is exact across tile edges.",
        "",
        f"Areas in km²: new flooding, of that deeper than {highlight:.2f} m, and land below the "
        "level behind defences.",
        "",
        "| Layer | Variant | New flooding 10 m | 1 m | Deeper 10 m | 1 m "
        "| Behind defences 10 m | 1 m |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        name = labels.get(r["scenario"], r["scenario"])
        if r["year"]:
            name += f" {r['year']} q{int(round(r['quantile'] * 100))}"
        lines.append(
            f"| {name} | {r['variant']} | {r['flooded_10m_km2']:.2f} | {r['flooded_1m_km2']:.2f} "
            f"| {r['deep_10m_km2']:.2f} | {r['deep_1m_km2']:.2f} "
            f"| {r['isolated_10m_km2']:.2f} | {r['isolated_1m_km2']:.2f} |"
        )
    doc = ROOT / "docs" / f"detail-{window}.md"
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc


# ------------------------------------------------------------------------- files for the web map


def _terrain_codes(mean, res: float, water, cfg: dict, strip: int = 1024) -> tuple:
    """The terrain as numbers from 1 to 255 for the map (0 = no data).

    Three layers: hillshade, height and today's water. Heights below or above
    ``web.elev_stretch_m`` get the lowest or highest colour. The work is done in strips to save
    memory.
    """
    import numpy as np

    from slr import dem

    lo, hi = cfg["web"]["elev_stretch_m"]  # lowest and highest colour, in m NHN
    shade8 = np.zeros(mean.shape, dtype="uint8")
    for r0 in range(0, mean.shape[0], strip):
        a, b = max(0, r0 - 1), min(mean.shape[0], r0 + strip + 1)
        s = dem.hillshade(mean[a:b], res)[r0 - a:r0 - a + min(strip, mean.shape[0] - r0)]
        shade8[r0:r0 + s.shape[0]] = np.where(np.isfinite(s), np.round(s * 254) + 1, 0)
    elev8 = np.zeros(mean.shape, dtype="uint8")
    ok = np.isfinite(mean)
    elev8[ok] = np.clip(np.round((mean[ok] - lo) / (hi - lo) * 254) + 1, 1, 255)
    return shade8, elev8, (water.astype("uint8") * 255)


def _write_terrain(path: Path, transform, codes: tuple) -> None:
    """Save hillshade, height and today's water as a GeoTIFF. The map uses it when zoomed in."""
    import rasterio

    with rasterio.open(
        path, "w", driver="GTiff", height=codes[0].shape[0], width=codes[0].shape[1], count=3,
        dtype="uint8", crs=analysis_crs(), transform=transform, nodata=None,
        compress="deflate", tiled=True,
    ) as ds:
        for band, c in enumerate(codes, 1):
            ds.write(c, band)
        ds.descriptions = ("hillshade", "elevation code", "water today")


def export_terrain(region: str) -> Path:
    """Create the terrain file for the map again from existing results.

    Only needed for compartments that were calculated before this file existed.
    """
    import rasterio

    from slr import acquire, connect

    cfg = load("prototype")
    reg = cfg["regions"][region]
    sources = reg.get("sources") or next(
        g["sources"] for g in cfg["groups"].values() if region in g["regions"]
    )
    res = float(cfg["grid"]["compute_res_m"])
    gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
    m = _cached_mosaic(region, tuple(reg["bounds"]), sources, res)
    with rasterio.open(gdir / "_masks.tif") as ds:
        sea_side = ds.read(1).astype(bool)
    with rasterio.open(gdir / "present__closed_connected.tif") as ds:
        connected = ds.read(1).astype(bool)
    covered = m["covered"]
    water = covered & (m["void"] >= cfg["grid"]["void_water_fraction"])
    open_sea = sea_side & ~covered
    if reg.get("sea", "north_sea") == "baltic":
        open_sea |= sea_side & covered
    _gates, docks, _channels, _counts = connect.structure_masks(
        acquire.acquire_structures(region), m["transform"], covered.shape, cfg["structures"])
    wet = (water | open_sea | connected | docks) & covered
    dest = gdir / "_terrain.tif"
    _write_terrain(dest, m["transform"], _terrain_codes(m["mean"], res, wet, cfg))
    return dest


def web_pixel(zoom: int) -> float:
    """Size of one pixel at a zoom level of the web map, in metres (EPSG:3857)."""
    return 2 * WEB_HALF / (256 * 2**zoom)


def _web_grid(transform, shape, zoom: int):
    """The pixels of the web map that cover a compartment (EPSG:3857).

    All compartments use the same worldwide pixel grid, so they fit together exactly.
    """
    import math

    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    left, top = transform.c, transform.f
    right = left + shape[1] * transform.a
    bottom = top - shape[0] * transform.a
    x0, y0, x1, y1 = transform_bounds(
        analysis_crs(), "EPSG:3857", left, bottom, right, top, densify_pts=21
    )
    px = web_pixel(zoom)
    col0, col1 = math.floor((x0 + WEB_HALF) / px), math.ceil((x1 + WEB_HALF) / px)
    row0, row1 = math.floor((WEB_HALF - y1) / px), math.ceil((WEB_HALF - y0) / px)
    dst_t = from_origin(-WEB_HALF + col0 * px, WEB_HALF - row0 * px, px, px)
    return dst_t, col1 - col0, row1 - row0


def _warp(arr, transform, dst_t, w, h, resampling):
    """Convert a layer from EPSG:25832 to the web map (EPSG:3857)."""
    import numpy as np
    from rasterio.warp import reproject

    # Do not set a "no data" value: 0 means "nothing here" and must stay 0. Otherwise GDAL would
    # change every 0 to 1 and dry land would get a depth of 2 cm.
    dst = np.zeros((h, w), dtype=arr.dtype)
    reproject(
        arr, dst,
        src_transform=transform, src_crs=analysis_crs(),
        dst_transform=dst_t, dst_crs="EPSG:3857",
        resampling=resampling,
        src_nodata=None, dst_nodata=None, init_dest_nodata=False,
    )
    return dst


def _web_layer(layer: dict, transform, cfg: dict) -> dict:
    """Make one layer smaller for the web map: water depth as a code, and land behind defences.

    The largest value in a pixel wins, so narrow flooded areas do not disappear.
    """
    import numpy as np
    from rasterio.enums import Resampling

    step = float(cfg["web"]["depth_step_m"])
    shape = layer["depth"].shape
    dst_t, w, h = _web_grid(transform, shape, int(cfg["web"]["display_zoom"]))
    code = np.where(
        layer["flooded"], np.clip(np.round(np.nan_to_num(layer["depth"]) / step), 1, 255), 0
    ).astype("uint8")
    iso = layer["isolated"].astype("uint8")
    return {
        "code": _warp(code, transform, dst_t, w, h, Resampling.max),
        "iso": _warp(iso, transform, dst_t, w, h, Resampling.max),
    }


def _export_web(out_dir, region, reg, cfg, m, water, gauges, in_region, layers, results,
                rmse, bounds, structure_counts, sea="north_sea",
                dem_sources=("NI", "HB"), land_water_today=None):
    """Save the pictures and the file manifest.json, which describes all layers for the map."""
    import math

    import numpy as np
    from PIL import Image
    from pyproj import Transformer
    from rasterio.enums import Resampling

    web = out_dir / "web"
    (web / "layers").mkdir(parents=True, exist_ok=True)
    states = load("dem_sources")["states"]
    transform = m["transform"]
    shape = m["mean"].shape
    zoom = int(cfg["web"]["display_zoom"])
    dst_t, w, h = _web_grid(transform, shape, zoom)

    # Background: hillshade, height and water in the three colour channels of one picture.
    shade8, elev8, water8 = _terrain_codes(m["mean"], transform.a, water, cfg)
    lo, hi = cfg["web"]["elev_stretch_m"]
    _write_terrain(out_dir / "geotiff" / "_terrain.tif", transform, (shade8, elev8, water8))
    base_rgb = np.dstack(
        [
            _warp(shade8, transform, dst_t, w, h, Resampling.bilinear),
            _warp(elev8, transform, dst_t, w, h, Resampling.bilinear),
            _warp(water8, transform, dst_t, w, h, Resampling.max),
        ]
    )
    Image.fromarray(base_rgb, "RGB").save(web / "basemap.png", optimize=True)

    for lay in layers:
        r = results[lay["id"]]
        rgba = np.dstack(
            [r["code"], r["iso"] * 255, np.zeros_like(r["code"]),
             np.where((r["code"] > 0) | (r["iso"] > 0), 255, 0).astype("uint8")]
        )
        Image.fromarray(rgba, "RGBA").save(web / "layers" / f"{lay['id']}.png", optimize=True)
        lay["png"] = f"layers/{lay['id']}.png"

    to_ll = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
    x0, y0 = dst_t.c, dst_t.f
    x1, y1 = x0 + w * dst_t.a, y0 + h * dst_t.e
    lon0, lat0 = to_ll.transform(x0, y1)
    lon1, lat1 = to_ll.transform(x1, y0)

    g_ll = gauges.to_crs("EPSG:4326")
    gauge_rows = [
        {
            "name": row["station"].title(),
            "water": row["water"].title(),
            "lat": round(float(g_ll.geometry.iloc[i].y), 5),
            "lon": round(float(g_ll.geometry.iloc[i].x), 5),
            "base_level_m": float(row["base_level_m"]),
            "period": f"{str(row['period_start'])[:7]} to {str(row['period_end'])[:7]}",
            "inside": bool(in_region[i]),
        }
        for i, row in gauges.iterrows()
    ]

    manifest = {
        "region": region,
        "label": reg["label"],
        "bounds_latlon": [[lat0, lon0], [lat1, lon1]],
        "grid": {"compute_res_m": cfg["grid"]["compute_res_m"],
                 "display_res_m": round(dst_t.a * math.cos(math.radians((lat0 + lat1) / 2)), 1),
                 "display_zoom": zoom,
                 "col0": int(round((dst_t.c + WEB_HALF) / dst_t.a)),
                 "row0": int(round((WEB_HALF - dst_t.f) / dst_t.a)),
                 "width": w, "height": h},
        "basemap": {"png": "basemap.png", "elev_range_m": [lo, hi]},
        "depth_step_m": cfg["web"]["depth_step_m"],
        "highlight_depth_m": cfg["web"]["highlight_depth_m"],
        "scenarios": [{k: s[k] for k in ("id", "label", "detail")} for s in cfg["scenarios"]],
        "years": cfg["years"],
        "quantiles": cfg["quantiles"],
        "layers": layers,
        "gauges": gauge_rows,
        "idw_loo_rmse_m": round(rmse, 3),
        "coverage": round(float(m["covered"].mean()), 4),
        "structures": structure_counts,
        "gap_repair_m": cfg["structures"]["gap_repair_m"],
        "sea": sea,
        "bounds_utm": list(bounds),
        "tidal_water_km2": round(
            float(water.sum()) * (m["transform"].a ** 2) / 1e6, 2
        ),
        "land_water_today_km2": land_water_today or {},
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "sources": {
            "dem": "DGM1 1 m: "
                   + ", ".join(f"{states[s]['name']} ({states[s]['licence']})" for s in dem_sources)
                   + ". DHHN2016 / NHN.",
            "gauges": "PEGELONLINE, WSV (DL-DE/Zero-2.0). "
                      + {"north_sea": "MThw", "baltic": "MW"}[sea]
                      + ", snapshot " + time.strftime("%Y-%m-%d"),
            "rise": "IPCC AR6 regional relative sea-level projections, no background VLM "
                    "(Garner et al. 2021, CC BY 4.0), relative to 1995-2014, offset to "
                    "each gauge's reference period.",
        },
    }
    (web / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return web


# --------------------------------------------------------------------------- all compartments


def coverage_grid(cell_m: float):
    """On a coarse grid (EPSG:25832): where does terrain exist?

    Uses the list of downloaded tiles. Returns the grid and the position of its upper left
    corner.
    """
    import csv
    import re

    import numpy as np
    from pyproj import Transformer

    rows = list(csv.DictReader(open(ROOT / "data" / "raw" / "dem" / "_manifest.csv",
                                    encoding="utf-8")))
    to32 = Transformer.from_crs("EPSG:25833", analysis_crs(), always_xy=True)
    pts = []
    for r in rows:
        m = re.search(r"_(3[23])_(\d{3})_(\d{4})_(\d)", r["filename"])
        if not m:
            continue
        zone, e, n, s = (int(g) for g in m.groups())
        cx, cy = e * 1000 + s * 500, n * 1000 + s * 500
        if zone == 33:
            cx, cy = to32.transform(cx, cy)
        pts.append((cx, cy))
    zipped = [s for s, c in load("dem_sources")["states"].items() if c.get("archive") == "zip"]
    for st in zipped:  # delivered as ZIP files, so use the converted files instead
        import rasterio

        for p in sorted((ROOT / "data" / "interim" / "dem" / st).glob("*.tif")):
            with rasterio.open(p) as ds:
                b = ds.bounds
            pts.append(((b.left + b.right) / 2, (b.bottom + b.top) / 2))
    pts = np.array(pts)
    x0 = np.floor(pts[:, 0].min() / cell_m) * cell_m
    y1 = np.ceil(pts[:, 1].max() / cell_m) * cell_m
    w = int(np.ceil((pts[:, 0].max() - x0) / cell_m)) + 1
    h = int(np.ceil((y1 - pts[:, 1].min()) / cell_m)) + 1
    grid = np.zeros((h, w), dtype=bool)
    grid[((y1 - pts[:, 1]) // cell_m).astype(int), ((pts[:, 0] - x0) // cell_m).astype(int)] = True
    return grid, x0, y1


def check_group_coverage(group: str) -> list[tuple[float, float]]:
    """Places with terrain that lie in no compartment of the group (centre x, y)."""
    import numpy as np

    cfg = load("prototype")
    g = cfg["groups"][group]
    cell = float(g["coverage_check_km"]) * 1000
    grid, x0, y1 = coverage_grid(cell)
    boxes = [cfg["regions"][r]["bounds"] for r in g["regions"]]
    missing = []
    for rr, cc in zip(*np.nonzero(grid), strict=True):
        x, y = x0 + (cc + 0.5) * cell, y1 - (rr + 0.5) * cell
        if not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes):
            missing.append((x, y))
    return missing


def run_group(group: str, force: bool = False) -> None:
    """Calculate all compartments of a group. Finished ones are skipped.

    Then the water may cross the borders: a compartment is calculated again as long as water
    from a neighbour could still flow into it.
    """
    import rasterio

    cfg = load("prototype")
    g = cfg["groups"][group]
    missing = check_group_coverage(group)
    if missing:
        pts = ", ".join(f"E{x / 1000:.0f} N{y / 1000:.0f}" for x, y in missing[:10])
        # Only a warning: the terrain reaches farther inland than the compartments.
        print(f"WARNING: {len(missing)} cells of {g['coverage_check_km']} km with terrain lie in "
              f"no compartment and are not modelled: {pts} ...", flush=True)
    print(f"{group}: {len(g['regions'])} compartments", flush=True)
    for i, region in enumerate(g["regions"], 1):
        done = ROOT / cfg["web"]["out_dir"].format(region=region) / "web" / "manifest.json"
        if done.exists() and not force:
            print(f"[{i}/{len(g['regions'])}] {region}: done, skipping", flush=True)
            continue
        label = cfg["regions"][region]["label"]
        print(f"\n[{i}/{len(g['regions'])}] {region}: {label}", flush=True)
        run(region, sources=g["sources"])
    again = True
    while again:
        again = False
        for region in g["regions"]:
            web = ROOT / cfg["web"]["out_dir"].format(region=region)
            manifest = json.loads((web / "web" / "manifest.json").read_text(encoding="utf-8"))
            paths = [_connected_path(cfg, lay["id"]) for lay in manifest["layers"]]
            with rasterio.open(paths[0](region)) as ds:
                overlaps = _overlaps(region, ds.transform, ds.shape)
            if _inflow_open(region, overlaps, paths):
                print(f"\n{region}: again, with water from its neighbours", flush=True)
                run(region, sources=g["sources"], inflow=True)
                again = True
    print(f"{group}: no more water crosses a compartment border", flush=True)
