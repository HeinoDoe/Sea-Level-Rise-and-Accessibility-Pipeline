"""Where can the water flow? Everything about connection, dikes, locks and barriers.

The main rule of the model: a cell only floods if water can reach it from the sea. Being
below the water level is not enough. Low land behind a closed dike therefore stays dry.

This file also prepares what the water can or cannot pass: gaps in dikes, locks and sluices,
storm-surge barriers, rivers, lakes and the sea itself.
"""

from __future__ import annotations


def hydrologically_connected(mask, seeds, connectivity: int = 8):
    """Keep only the low land that the water can reach.

    All low cells that touch each other form a group. A group is kept if at least one of its
    cells is a starting cell of the sea.

    ``mask`` are the cells below the water level, ``seeds`` today's sea and tidal rivers.
    With ``connectivity`` 8, cells also touch at their corners (used in the model), with 4
    only along their sides. Returns the connected part of ``mask``.
    """
    import numpy as np
    from scipy import ndimage

    if connectivity not in (4, 8):
        raise ValueError("connectivity must be 4 or 8")
    structure = ndimage.generate_binary_structure(2, 1 if connectivity == 4 else 2)
    labels, n = ndimage.label(mask, structure=structure)
    keep = np.zeros(n + 1, dtype=bool)
    keep[labels[seeds & mask]] = True
    keep[0] = False
    return keep[labels]


def seeds_from_points(xy, transform, candidate, dem, search_m: float):
    """Starting cells for the water at the tide gauges.

    A gauge stands on a quay or a pier, not in the water. So the lowest suitable cell within
    ``search_m`` metres is used, which is the river next to it. Only one cell is taken: using
    all low cells around the gauge could also start water behind a dike.

    Returns the starting cells and a list of the gauges where no cell was found.
    """
    import numpy as np

    shape = candidate.shape
    nrows, ncols = shape
    res = transform.a
    rad = max(1, int(round(search_m / res)))
    seeds = np.zeros(shape, dtype=bool)
    unmatched = []
    for i, (x, y) in enumerate(xy):
        c = int((x - transform.c) // res)
        r = int((transform.f - y) // res)
        r0, r1 = max(0, r - rad), min(nrows, r + rad + 1)
        c0, c1 = max(0, c - rad), min(ncols, c + rad + 1)
        if r0 >= r1 or c0 >= c1:
            unmatched.append(i)
            continue
        win = candidate[r0:r1, c0:c1]
        if not win.any():
            unmatched.append(i)
            continue
        z = np.where(win & np.isfinite(dem[r0:r1, c0:c1]), dem[r0:r1, c0:c1], np.inf)
        if not np.isfinite(z).any():  # only cells without a height (water): take the first one
            rr, cc = np.nonzero(win)
            seeds[r0 + rr[0], c0 + cc[0]] = True
            continue
        k = int(np.argmin(z))
        seeds[r0 + k // z.shape[1], c0 + k % z.shape[1]] = True
    return seeds, unmatched


def _shift(b, sy: int, sx: int, fill):
    """Move a grid by ``sy`` rows and ``sx`` columns. Empty places get the value ``fill``."""
    import numpy as np

    h, w = b.shape
    out = np.full_like(b, fill)
    ys, ye, xs, xe = max(0, -sy), min(h, h - sy), max(0, -sx), min(w, w - sx)
    if ys < ye and xs < xe:
        out[ys:ye, xs:xe] = b[ys + sy:ye + sy, xs + sx:xe + sx]
    return out


def _line_extreme(a, dy: int, dx: int, n: int, op, fill):
    """Highest (or lowest) value along a short line of ``n`` cells, for every cell of the grid.

    Fast version: the result for 2 cells gives the one for 4, then 8 and so on. A line of 70
    cells needs about seven steps instead of seventy.
    """
    m, length = a, 1
    while 2 * length <= n:
        m = op(m, _shift(m, length * dy, length * dx, fill))
        length *= 2
    if length < n:
        m = op(m, _shift(m, (n - length) * dy, (n - length) * dx, fill))
    half = (n - 1) // 2
    return _shift(m, -half * dy, -half * dx, fill)


def close_gaps(crest, width_cells: int):
    """Close narrow gaps in dikes and other high lines.

    The terrain model shows a lock, a sluice or a road gap as an opening in the dike, although
    no water passes there. This function closes every opening up to ``width_cells`` wide and
    fills it to the height of the dike around it. Wide low areas such as rivers and marshes
    stay as they are.

    How it works: a straight line is laid over every cell in four directions (west-east,
    north-south and both diagonals). First the highest value along the line is taken, then the
    lowest value of these results. This fills narrow gaps only. A line is used and not a
    square, because a square would also fill corners where a dike meets a road.

    The result is only used to decide where water can flow, never for the water depth.

    ``crest`` is the highest terrain point of each cell (m NHN, NaN = no data).
    ``width_cells`` is the widest gap that is closed, in cells; the diagonals use the same
    length on the ground. Returns the heights with closed gaps. No cell is lower than
    before.
    """
    import numpy as np

    valid = np.isfinite(crest)
    low = np.float32(np.nanmin(crest)) - 1
    z = np.where(valid, crest, low).astype("float32")
    n_axis = max(1, int(width_cells))
    n_diag = max(1, int(round(width_cells / np.sqrt(2))))
    closed = np.full(z.shape, -np.inf, dtype="float32")
    for dy, dx, n in ((0, 1, n_axis), (1, 0, n_axis), (1, 1, n_diag), (1, -1, n_diag)):
        dil = _line_extreme(z, dy, dx, n, np.maximum, np.float32(-np.inf))
        np.maximum(closed, _line_extreme(dil, dy, dx, n, np.minimum, np.float32(np.inf)),
                   out=closed)
        del dil
    return np.where(valid, np.maximum(closed, z), np.nan).astype("float32")


def remove_dikes(lines, mean, crest, land, transform, cfg: dict, block: int = 1024) -> tuple:
    """Take the official dikes out of the terrain, for the variant "Dikes removed".

    Along every dike line, a strip on both sides is lowered to the height of the land next to
    it. The dike is cut into sections. For each section, a low value of the land heights just
    outside the strip is used (``ring_percentile``). Cells are only lowered, never raised.
    The grid is worked through in blocks to save memory.

    ``lines`` are the official dike lines, ``mean`` and ``crest`` the mean and highest
    height of each cell (m NHN). Only ``land`` cells give the heights next to the dike. The
    settings are ``dikes.removal`` in config/prototype.yml. Returns both height grids with
    the dikes lowered, and the strip itself.
    """
    import numpy as np
    import pandas as pd
    from rasterio import features
    from scipy import ndimage

    res = transform.a
    shape = mean.shape
    geoms = [g for g in getattr(lines, "geometry", lines) if g is not None and not g.is_empty]
    line = features.rasterize(((g, 1) for g in geoms), out_shape=shape, transform=transform,
                              fill=0, all_touched=True, dtype="uint8").astype(bool) \
        if geoms else np.zeros(shape, dtype=bool)
    mean2, crest2 = mean.astype("float32", copy=True), crest.astype("float32", copy=True)
    corridor = np.zeros(shape, dtype=bool)
    if not line.any():
        return mean2, crest2, corridor
    # All lengths from metres to cells.
    w = float(cfg["corridor_half_width_m"]) / res
    outer = w + float(cfg["ring_m"]) / res
    sec = max(1, int(round(float(cfg["section_m"]) / res)))
    pct = float(cfg["ring_percentile"]) / 100
    halo = int(np.ceil(outer)) + sec + 1
    nsec_cols = shape[1] // sec + 1

    # A filled circle with radius r, used to widen the dike line to a strip.
    def disk(r):
        k = int(np.floor(r))
        yy, xx = np.mgrid[-k:k + 1, -k:k + 1]
        return yy * yy + xx * xx <= r * r

    d_corr, d_outer = disk(w), disk(outer)
    for r0 in range(0, shape[0], block):
        for c0 in range(0, shape[1], block):
            r1, c1 = min(shape[0], r0 + block), min(shape[1], c0 + block)
            wr0, wc0 = max(0, r0 - halo), max(0, c0 - halo)
            wr1, wc1 = min(shape[0], r1 + halo), min(shape[1], c1 + halo)
            ln = line[wr0:wr1, wc0:wc1]
            if not ln.any():
                continue
            corr = ndimage.binary_dilation(ln, structure=d_corr)
            ring = ndimage.binary_dilation(ln, structure=d_outer) & ~corr
            z = mean[wr0:wr1, wc0:wc1]
            ring &= land[wr0:wr1, wc0:wc1] & np.isfinite(z)
            # Each cell belongs to the section of the dike cell that is closest to it.
            _d, (ir, ic) = ndimage.distance_transform_edt(~ln, return_indices=True)
            sid = ((ir + wr0) // sec) * nsec_cols + (ic + wc0) // sec
            if ring.any():
                low = pd.Series(z[ring]).groupby(sid[ring]).quantile(pct)
            else:
                low = pd.Series(dtype="float64")
            # Write only the block itself. The margin around it was only needed for the heights.
            core = (slice(r0 - wr0, r1 - wr0), slice(c0 - wc0, c1 - wc0))
            cc = corr[core]
            corridor[r0:r1, c0:c1] = cc
            v = low.reindex(sid[core][cc].ravel()).to_numpy(dtype="float32")
            for arr in (mean2, crest2):
                blk = arr[r0:r1, c0:c1]
                cur = blk[cc]
                ok = np.isfinite(v) & np.isfinite(cur)
                cur[ok] = np.minimum(cur[ok], v[ok])
                blk[cc] = cur
    return mean2, crest2, corridor


def structure_masks(snapshot, transform, shape, cfg: dict):
    """Locks, sluices, harbour docks and river channels from OpenStreetMap as grids.

    The terrain model leaves out locks, sluices and barriers, because they are not ground. The
    dike line then has holes exactly at the gates. Here the gates are drawn back in as closed.
    Harbour docks behind locks and river channels are returned separately, because they are
    water and must never count as flooded land.

    ``snapshot`` is the OpenStreetMap download of ``acquire.acquire_structures``, ``cfg``
    the settings ``structures``. Returns three grids (closed gates, docks, river channels)
    and how many objects of each kind were found.
    """
    import json
    from pathlib import Path

    import geopandas as gpd
    from rasterio.features import rasterize
    from shapely.geometry import LineString, Point, Polygon

    from slr.config import analysis_crs

    doc = json.loads(Path(snapshot).read_text(encoding="utf-8"))
    gates, docks, rivers = [], [], []
    counts = {"point": 0, "line": 0, "dock": 0, "open": 0, "river": 0}
    closed_tags, open_tags = set(cfg["closed_tags"]), set(cfg["open_tags"])
    keep_tags = set(cfg["channel_tags"])
    for el in doc.get("elements", []):
        tags = el.get("tags", {})
        is_dock = tags.get("waterway") == cfg["dock_tag"]
        if tags.get("waterway") in open_tags:
            counts["open"] += 1
            continue
        if tags.get("waterway") in keep_tags:
            if el["type"] == "way" and len(el.get("geometry", [])) >= 2:
                rivers.append(LineString([(p["lon"], p["lat"]) for p in el["geometry"]]))
                counts["river"] += 1
            continue
        if not is_dock and tags.get("waterway") not in closed_tags:
            continue
        if el["type"] == "node":
            geom = Point(el["lon"], el["lat"])
            kind = "point"
        elif el["type"] == "way" and len(el.get("geometry", [])) >= 2:
            pts = [(p["lon"], p["lat"]) for p in el["geometry"]]
            closed_ring = len(pts) >= 4 and pts[0] == pts[-1]
            # A structure drawn as an area only uses its outline. A filled area across a river
            # would block the whole river.
            geom = Polygon(pts) if closed_ring and is_dock else LineString(pts)
            kind = "line"
        else:
            continue  # relations: their parts are downloaded separately
        if is_dock:
            if isinstance(geom, Polygon):
                docks.append(geom)
                counts["dock"] += 1
            continue
        gates.append((geom, kind))
        counts[kind] += 1

    # Draw shapes into the grid: every cell that a shape touches becomes True.
    def to_mask(geoms):
        if not geoms:
            return rasterize([], out_shape=shape, transform=transform, dtype="uint8").astype(bool)
        return rasterize(
            [(g, 1) for g in geoms], out_shape=shape, transform=transform, fill=0,
            all_touched=True, dtype="uint8",
        ).astype(bool)

    # Make the gates a little wider, so that they reach from bank to bank.
    buffered = []
    if gates:
        gs = gpd.GeoSeries([g for g, _ in gates], crs="EPSG:4326").to_crs(analysis_crs())
        for g, (_, kind) in zip(gs, gates, strict=True):
            r = cfg["buffer_point_m"] if kind == "point" else cfg["buffer_line_m"]
            buffered.append(g.buffer(r))
    dock_geoms = (
        list(gpd.GeoSeries(docks, crs="EPSG:4326").to_crs(analysis_crs())) if docks else []
    )
    river_geoms = (
        list(gpd.GeoSeries(rivers, crs="EPSG:4326").to_crs(analysis_crs())
             .buffer(cfg["channel_buffer_m"]))
        if rivers else []
    )
    return to_mask(buffered), to_mask(dock_geoms), to_mask(river_geoms), counts


def barrier_sites(snapshot, transform, shape, cfg: dict):
    """Storm-surge barriers as closed walls in the grid, one number per barrier.

    Only used in the variant "Barriers shut".

    Returns a grid (0 = no barrier, 1, 2, 3, ... = number of the barrier) and the centre of
    each barrier (EPSG:25832).
    """
    import numpy as np
    from rasterio.features import rasterize

    walls = [w for w, _name in barrier_walls(snapshot, cfg)]
    if not walls:
        return np.zeros(shape, dtype="int32"), []
    sites = rasterize([(w, k + 1) for k, w in enumerate(walls)], out_shape=shape,
                      transform=transform, fill=0, all_touched=True, dtype="int32")
    return sites, [(w.centroid.x, w.centroid.y) for w in walls]


def barrier_walls(snapshot, cfg: dict) -> list:
    """The outline and the name of each storm-surge barrier.

    OpenStreetMap shows a barrier as several short gates with gaps between them. Gates close
    to each other (``barrier_group_m``) are joined to one barrier and closed by one wall
    around all of them, made ``barrier_buffer_m`` wider.
    """
    import json
    from pathlib import Path

    import geopandas as gpd
    from shapely.geometry import MultiPoint
    from shapely.ops import unary_union

    from slr.config import analysis_crs

    doc = json.loads(Path(snapshot).read_text(encoding="utf-8"))
    open_tags = set(cfg["open_tags"])
    parts, names = [], []
    for el in doc.get("elements", []):
        tags = el.get("tags", {})
        if tags.get("waterway") not in open_tags:
            continue
        pts = ([(el["lon"], el["lat"])] if el["type"] == "node" else
               [(p["lon"], p["lat"]) for p in el.get("geometry", []) if p])
        if pts:
            parts.append(pts)
            names.append(tags.get("name", ""))
    if not parts:
        return []
    leaves = list(gpd.GeoSeries([MultiPoint(p) for p in parts], crs="EPSG:4326")
                  .to_crs(analysis_crs()))
    near = unary_union([g.buffer(float(cfg["barrier_group_m"]) / 2) for g in leaves])
    out = []
    for grp in getattr(near, "geoms", [near]):
        members = [k for k, g in enumerate(leaves) if g.intersects(grp)]
        wall = unary_union([leaves[k] for k in members]).convex_hull.buffer(
            float(cfg["barrier_buffer_m"]))
        out.append((wall, next((names[k] for k in members if names[k]), "")))
    return out


def water_areas(snapshot):
    """Lakes, lagoons, inlets and river surfaces from OpenStreetMap as areas (EPSG:25832).

    Large waters such as the Schlei are split into many lines. These lines are put together
    first. Islands inside a lake are cut out.

    Returns the water areas and how many there are.
    """
    import json
    from pathlib import Path

    import geopandas as gpd
    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize, unary_union

    from slr.config import analysis_crs

    doc = json.loads(Path(snapshot).read_text(encoding="utf-8"))
    polys, n_rel = [], 0
    for el in doc.get("elements", []):
        if el["type"] == "way":
            pts = [(p["lon"], p["lat"]) for p in el.get("geometry", []) if p]
            if len(pts) >= 4 and pts[0] == pts[-1]:
                polys.append(Polygon(pts))
        elif el["type"] == "relation" and el.get("tags", {}).get("type") == "multipolygon":
            rings = {"outer": [], "inner": []}
            for m in el.get("members", []):
                pts = [(p["lon"], p["lat"]) for p in (m.get("geometry") or []) if p]
                if m.get("type") == "way" and len(pts) >= 2:
                    rings["inner" if m.get("role") == "inner" else "outer"].append(LineString(pts))
            outer = unary_union(list(polygonize(rings["outer"])))
            if outer.is_empty:
                continue
            inner = list(polygonize(rings["inner"]))
            polys.append(outer.difference(unary_union(inner)) if inner else outer)
            n_rel += 1
    polys = [p if p.is_valid else p.buffer(0) for p in polys]
    polys = [p for p in polys if not p.is_empty]
    areas = gpd.GeoSeries(polys, crs="EPSG:4326").to_crs(analysis_crs())
    return areas, {"areas": len(polys), "relations": n_rel}


def water_area_mask(areas, transform, shape):
    """Cells whose centre lies in one of the water areas (True/False)."""
    import numpy as np
    from rasterio.features import rasterize
    from shapely.geometry import box

    h, w = shape
    frame = box(transform.c, transform.f + h * transform.e, transform.c + w * transform.a,
                transform.f)
    hit = areas[areas.intersects(frame)] if len(areas) else areas
    if not len(hit):
        return np.zeros(shape, dtype=bool)
    return rasterize(((g, 1) for g in hit), out_shape=shape, transform=transform, fill=0,
                     all_touched=False, dtype="uint8").astype(bool)


def sea_mask(coastline, transform, shape, vote_ratio: float = 3.0):
    """Which cells are sea? (True/False)

    In OpenStreetMap the coastline has a direction: land is always on its left, sea on its
    right. The coastline is drawn into the grid as a wall, which splits the grid into regions.
    Then every piece of coastline votes: the region on its right gets a vote for sea, the
    region on its left a vote for land. A region is sea if it has ``vote_ratio`` times more
    sea votes than land votes. Everything else is land.

    Returns the sea cells and how many regions were found (for the log).
    """
    import numpy as np
    from rasterio import features
    from scipy import ndimage

    lines = [ln for ln in coastline if not ln.is_empty and ln.length > 0]
    if not lines:
        return np.zeros(shape, dtype=bool), {"regions": 0, "sea": 0, "ambiguous": 0}
    wall = features.rasterize(
        ((ln, 1) for ln in lines), out_shape=shape, transform=transform,
        all_touched=True, dtype="uint8",
    ).astype(bool)
    labels, n = ndimage.label(~wall)  # regions touch along their sides only, so no wall leaks
    res = transform.a
    off = 2.0 * res  # look two cells to the side, so that the point is not on the wall itself
    sea_v = np.zeros(n + 1, dtype=np.int64)
    land_v = np.zeros(n + 1, dtype=np.int64)

    # The number of the region in which each of the points q lies.
    def probe(q):
        col = np.floor((q[:, 0] - transform.c) / res).astype(np.int64)
        row = np.floor((transform.f - q[:, 1]) / res).astype(np.int64)
        inside = (row >= 0) & (row < shape[0]) & (col >= 0) & (col < shape[1])
        lab = np.zeros(len(q), dtype=labels.dtype)
        lab[inside] = labels[row[inside], col[inside]]
        return lab

    for ln in lines:
        c = np.asarray(ln.coords)[:, :2]
        d = c[1:] - c[:-1]
        length = np.hypot(d[:, 0], d[:, 1])
        ok = length > 0
        mid = (c[:-1] + d / 2)[ok]
        right = np.column_stack([d[ok, 1], -d[ok, 0]]) / length[ok, None]
        sea_lab, land_lab = probe(mid + off * right), probe(mid - off * right)
        # The same region on both sides means a narrow object such as a harbour wall, not a
        # border between land and sea. Its votes do not count.
        valid = (sea_lab > 0) & (land_lab > 0) & (sea_lab != land_lab)
        np.add.at(sea_v, sea_lab[valid], 1)
        np.add.at(land_v, land_lab[valid], 1)
    sea_v[0] = land_v[0] = 0
    is_sea = (sea_v > 0) & (sea_v >= vote_ratio * land_v)
    ambiguous = int(((sea_v > 0) & (land_v > 0) & ~is_sea & (land_v < vote_ratio * sea_v)).sum())
    return is_sea[labels], {"regions": int(n), "sea": int(is_sea.sum()), "ambiguous": ambiguous}
