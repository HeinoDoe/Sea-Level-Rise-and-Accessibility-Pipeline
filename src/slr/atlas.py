"""The atlas: joins all compartments into one web map and writes the results page.

    python -m slr.cli atlas-build      create the map tiles and the viewer
    python -m slr.cli atlas            start the map on this computer
    python -m slr.cli atlas-summary    write the results page in docs/

A web map consists of small square pictures ("tiles") for every zoom level. Up to zoom 12 they
are created in advance (``build``). From zoom 13 on, they are drawn on request directly from the
model results (``DynamicTiles``), because there would be too many of them.

The colours are not in the tiles. A tile only contains codes, for example the water depth. The
browser turns them into colours (see portal/viewer.js).

Compartments overlap. A pixel is always taken from the compartment in which it lies farthest
away from the edge.
"""

from __future__ import annotations

import json
import math
import shutil
import time
from pathlib import Path

from slr.config import ROOT, analysis_crs, load

# Every map tile is 256 x 256 pixels.
TILE = 256


def _compartments(group: str, partial: bool = False):
    """Load the settings and all finished compartments of a group.

    If compartments are missing, the function stops, except with ``partial``.
    """
    cfg = load("prototype")
    g = cfg["groups"][group]
    comps, missing = [], []
    for region in g["regions"]:
        web = ROOT / cfg["web"]["out_dir"].format(region=region) / "web"
        if not (web / "manifest.json").exists():
            missing.append(region)
            continue
        m = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
        comps.append({"region": region, "web": web, "manifest": m})
    if missing and partial and comps:
        print(f"    partial atlas, not run yet: {', '.join(missing)}", flush=True)
    elif missing:
        raise SystemExit(
            f"{group}: not run yet: {', '.join(missing)}. "
            f"Run: python -m slr.cli prototype --group {group}"
        )
    zooms = {c["manifest"]["grid"].get("display_zoom") for c in comps}
    if len(zooms) != 1 or None in zooms:
        raise SystemExit(
            f"{group}: compartments were exported on different web grids ({zooms}). "
            f"Re-run with: python -m slr.cli prototype --group {group} --force"
        )
    return cfg, comps, zooms.pop()


def _ownership(comps, zoom: int):
    """Which tiles does each compartment touch, and who owns each pixel where they overlap?

    The owner is the compartment in which the pixel lies farthest away from the edge.
    """
    import numpy as np
    from pyproj import Transformer

    from slr.prototype import WEB_HALF, web_pixel

    px = web_pixel(zoom)
    to_utm = Transformer.from_crs("EPSG:3857", analysis_crs(), always_xy=True)
    per_comp, cands = [], {}
    for i, c in enumerate(comps):
        g = c["manifest"]["grid"]
        keys = [
            (tx, ty)
            for tx in range(g["col0"] // TILE, (g["col0"] + g["width"] - 1) // TILE + 1)
            for ty in range(g["row0"] // TILE, (g["row0"] + g["height"] - 1) // TILE + 1)
        ]
        per_comp.append(keys)
        for k in keys:
            cands.setdefault(k, []).append(i)

    centre = np.arange(TILE) + 0.5
    owner = {}
    for (tx, ty), idx in cands.items():
        if len(idx) == 1:
            continue
        x = -WEB_HALF + (tx * TILE + centre[None, :]) * px
        y = WEB_HALF - (ty * TILE + centre[:, None]) * px
        x, y = np.broadcast_arrays(x, y)
        e, n = to_utm.transform(x.ravel(), y.ravel())
        e, n = np.asarray(e).reshape(TILE, TILE), np.asarray(n).reshape(TILE, TILE)
        score = np.empty((len(idx), TILE, TILE), dtype="float32")
        for k, i in enumerate(idx):
            left, bottom, right, top = comps[i]["manifest"]["bounds_utm"]
            score[k] = np.minimum.reduce([e - left, right - e, n - bottom, top - n])
        owner[(tx, ty)] = np.asarray(idx, dtype="uint8")[score.argmax(axis=0)]
    return per_comp, owner


def _window(arr, grid: dict, tx: int, ty: int):
    """Cut one tile out of the picture of a compartment. Empty where there are no pixels."""
    import numpy as np

    out = np.zeros((TILE, TILE) + arr.shape[2:], dtype=arr.dtype)
    c0, r0 = tx * TILE - grid["col0"], ty * TILE - grid["row0"]
    cs, rs = max(0, c0), max(0, r0)
    ce, re = min(grid["width"], c0 + TILE), min(grid["height"], r0 + TILE)
    if cs < ce and rs < re:
        out[rs - r0:re - r0, cs - c0:ce - c0] = arr[rs:re, cs:ce]
    return out


def _mosaic(comps, per_comp, owner, read):
    """Join the pictures of all compartments and split them into tiles. Drop empty tiles."""
    import numpy as np

    tiles = {}
    for i, c in enumerate(comps):
        arr = read(c)
        g = c["manifest"]["grid"]
        if arr.shape[:2] != (g["height"], g["width"]):
            raise ValueError(f"{c['region']}: raster {arr.shape[:2]} does not match its grid")
        for key in per_comp[i]:
            t = _window(arr, g, *key)
            if key in owner:
                t[owner[key] != i] = 0
            if not t.any():
                continue
            if key in tiles:
                np.maximum(tiles[key], t, out=tiles[key])
            else:
                tiles[key] = t
    return tiles


def _reduce_flood(block):
    """Make a flood picture half as large. The deepest of four pixels wins."""
    h, w = block.shape[0] // 2, block.shape[1] // 2
    return block.reshape(h, 2, w, 2, -1).max(axis=(1, 3))


def _reduce_terrain(block):
    """Make a terrain picture half as large: mean of four pixels, water if most are water."""
    import numpy as np

    b = block.reshape(block.shape[0] // 2, 2, block.shape[1] // 2, 2, 3).astype("uint16")
    valid = b[..., 0] > 0
    cnt = valid.sum(axis=(1, 3))
    s = (b * valid[..., None]).sum(axis=(1, 3)) / np.maximum(cnt, 1)[..., None]
    out = np.rint(s).astype("uint8")
    out[..., 2] = np.where(s[..., 2] >= 127.5, 255, 0)
    out[cnt == 0] = 0
    return out


def _write_pyramid(tiles: dict, out: Path, zmax: int, zmin: int, reduce) -> dict:
    """Save the tiles of the largest zoom and of all smaller zooms. Returns the tile list."""
    import numpy as np
    from PIL import Image

    if out.exists():
        shutil.rmtree(out)
    index = {}
    level = tiles
    for z in range(zmax, zmin - 1, -1):
        index[z] = []
        for (tx, ty), t in level.items():
            d = out / str(z) / str(tx)
            d.mkdir(parents=True, exist_ok=True)
            if t.shape[2] == 2:
                t = np.dstack([t, np.zeros(t.shape[:2], dtype="uint8")])
            Image.fromarray(t, "RGB").save(d / f"{ty}.png", compress_level=6)
            index[z] += [tx, ty]
        # Four tiles together make one tile of the next smaller zoom.
        if z == zmin:
            break
        parents = {}
        for (tx, ty), t in level.items():
            parents.setdefault((tx // 2, ty // 2), []).append((tx % 2, ty % 2, t))
        nxt = {}
        for key, kids in parents.items():
            c = kids[0][2].shape[2]
            block = np.zeros((2 * TILE, 2 * TILE, c), dtype="uint8")
            for dx, dy, t in kids:
                block[dy * TILE:(dy + 1) * TILE, dx * TILE:(dx + 1) * TILE] = t
            r = reduce(block)
            if r.any():
                nxt[key] = r
        level = nxt
    (out / "index.json").write_text(
        json.dumps({str(z): v for z, v in index.items()}, separators=(",", ":")), encoding="utf-8"
    )
    return index


def _png(path: Path, channels: int):
    """Open a picture and return its first colour channels."""
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(path))
    return a[..., :channels] if a.ndim == 3 else a[..., None]


def _write_dikes(comps: list[dict], cfg: dict, dest: Path) -> dict:
    """Save the official dike lines for the map (GeoJSON, EPSG:4326).

    Lines stay sharp at every zoom. As pixels, a narrow dike would hardly be visible.
    """
    import geopandas as gpd
    from shapely.geometry import box
    from shapely.ops import unary_union

    from slr import acquire

    lines = acquire.dike_lines()
    area = unary_union([box(*c["manifest"]["bounds_utm"]) for c in comps])
    lines = lines[lines.intersects(area)].copy()
    lines["geometry"] = lines.geometry.intersection(area).simplify(
        float(cfg["dikes"]["simplify_m"]))
    lines = lines[~lines.geometry.is_empty]
    gpd.GeoDataFrame(lines, crs=analysis_crs()).to_crs("EPSG:4326").to_file(
        dest, driver="GeoJSON", COORDINATE_PRECISION=6)
    states = sorted(lines["state"].unique())
    km = lines.length.sum() / 1000
    print(f"    dikes: {len(lines)} lines, {km:.0f} km ({', '.join(states)})", flush=True)
    src = cfg["dikes"]["sources"]
    return {"file": dest.name, "states": states, "km": round(km),
            "width_m": float(cfg["dikes"].get("display_width_m", 0)),
            "attribution": " &middot; ".join(src[s]["licence"] for s in states)}


def _barrier_points(cfg: dict, comps: list[dict]) -> list[dict]:
    """Position and name of the storm-surge barriers for the map.

    A barrier that lies in two compartments is kept once.
    """
    from pyproj import Transformer

    from slr import acquire, connect

    to_ll = Transformer.from_crs(analysis_crs(), "EPSG:4326", always_xy=True)
    seen, out = set(), []
    for c in comps:
        for wall, name in connect.barrier_walls(acquire.acquire_structures(c["region"]),
                                                cfg["structures"]):
            x, y = wall.centroid.x, wall.centroid.y
            # Two barriers in the same 200 m square are the same one.
            if (round(x / 200), round(y / 200)) in seen:
                continue
            seen.add((round(x / 200), round(y / 200)))
            lon, lat = to_ll.transform(x, y)
            out.append({"lat": round(lat, 5), "lon": round(lon, 5), "name": name})
    return out


def _write_facilities(cfg: dict, group: str, dest: Path) -> dict | None:
    """Save the critical facilities for the map, with their state in every layer.

    For each layer in which a facility is affected: water depth if the defences hold, water
    depth if they fail, and 1 if it lies behind defences. Layers that are not listed are dry.
    Returns None if ``python -m slr.cli infrastructure`` has not been run.
    """
    import geopandas as gpd
    import numpy as np
    import pandas as pd

    fdir = ROOT / cfg["infrastructure"]["out_dir"].format(group=group)
    if not (fdir / "status.csv").exists():
        return None
    fac = gpd.read_file(fdir / "facilities.gpkg")
    fac = fac[fac["region"] != ""].to_crs("EPSG:4326")
    st = pd.read_csv(fdir / "status.csv")
    st = st[st["depth_hold_m"].notna() | st["depth_fail_m"].notna() | st["behind_defences"]]

    def num(v):
        return None if pd.isna(v) else round(float(v), 2)

    states: dict[str, dict] = {}
    for r in st.itertuples(index=False):
        states.setdefault(r.osm, {})[r.layer] = [num(r.depth_hold_m), num(r.depth_fail_m),
                                                 int(bool(r.behind_defences))]
    feats = [{"type": "Feature",
              "geometry": {"type": "Point", "coordinates": [round(p.x, 6), round(p.y, 6)]},
              "properties": {"c": c, "n": n, "s": states.get(o, {})}}
             for o, c, n, p in zip(fac["osm"], fac["cls"], fac["name"].fillna(""),
                                   fac.geometry, strict=True)]
    dest.write_text(json.dumps({"type": "FeatureCollection", "features": feats},
                               ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    groups = {c: v["group"] for c, v in cfg["infrastructure"]["classes"].items()}
    touched = int(np.sum([bool(f["properties"]["s"]) for f in feats]))
    print(f"    facilities: {len(feats):,} ({touched:,} flooded or behind defences in some "
          "layer)", flush=True)
    return {"file": dest.name, "groups": groups,
            "failure_depth_m": float(cfg["infrastructure"]["failure_depth_m"]),
            "attribution": "Facilities: &copy; OpenStreetMap contributors"}


def build(group: str = "northern_germany", only: list[str] | None = None,
          partial: bool = False) -> Path:
    """Create all tiles, the description file atlas.json and the files of the web page.

    ``only``: create only the tiles of these layers.
    ``partial``: use only the compartments that are finished so far.
    """
    from pyproj import Transformer

    cfg, comps, zoom = _compartments(group, partial)
    g = cfg["groups"][group]
    a_cfg = cfg["atlas"]
    zmin = int(a_cfg["min_zoom"])
    out = ROOT / a_cfg["out_dir"].format(group=group)
    t0 = time.time()

    print(f"{group}: {len(comps)} compartments on the zoom-{zoom} grid", flush=True)
    per_comp, owner = _ownership(comps, zoom)
    print(f"    ownership: {sum(map(len, per_comp))} compartment tiles, "
          f"{len(owner)} shared", flush=True)

    # Only layers that exist in all compartments.
    ids = [set(lay["id"] for lay in c["manifest"]["layers"]) for c in comps]
    common = set.intersection(*ids)
    if common != set.union(*ids):
        print(f"    layers missing in some compartments, skipped: "
              f"{sorted(set.union(*ids) - common)}", flush=True)
    layers = [lay for lay in comps[0]["manifest"]["layers"] if lay["id"] in common]

    terrain = out / "tiles" / "terrain"
    if only is None or not (terrain / "index.json").exists():
        tiles = _mosaic(comps, per_comp, owner,
                        lambda c: _png(c["web"] / c["manifest"]["basemap"]["png"], 3))
        idx = _write_pyramid(tiles, terrain, zoom, zmin, _reduce_terrain)
        del tiles
        print(f"    terrain: {sum(len(v) // 2 for v in idx.values())} tiles", flush=True)

    for n, lay in enumerate(layers, 1):
        if only is not None and lay["id"] not in only:
            continue
        tiles = _mosaic(comps, per_comp, owner,
                        lambda c, lid=lay["id"]: _png(c["web"] / "layers" / f"{lid}.png", 2))
        idx = _write_pyramid(tiles, out / "tiles" / lay["id"], zoom, zmin, _reduce_flood)
        del tiles
        print(f"    [{n}/{len(layers)}] {lay['id']:<30} "
              f"{len(idx[zoom]) // 2:5d} tiles at z{zoom}", flush=True)

    # atlas.json: everything the web page must know about the layers.
    to_ll = Transformer.from_crs(analysis_crs(), "EPSG:4326", always_xy=True)

    # The border of a compartment as a line for the map.
    def outline(bounds, steps=24):
        left, bottom, right, top = bounds
        ring = (
            [(left + (right - left) * i / steps, bottom) for i in range(steps)]
            + [(right, bottom + (top - bottom) * i / steps) for i in range(steps)]
            + [(right - (right - left) * i / steps, top) for i in range(steps)]
            + [(left, top - (top - bottom) * i / steps) for i in range(steps)]
        )
        lon, lat = to_ll.transform(*zip(*ring, strict=True))
        return [[round(la, 5), round(lo, 5)] for la, lo in zip(lat, lon, strict=True)]

    lats = [p for c in comps for p in (c["manifest"]["bounds_latlon"][0][0],
                                       c["manifest"]["bounds_latlon"][1][0])]
    lons = [p for c in comps for p in (c["manifest"]["bounds_latlon"][0][1],
                                       c["manifest"]["bounds_latlon"][1][1])]
    m0 = comps[0]["manifest"]
    states = load("dem_sources")["states"]
    atlas = {
        "group": group,
        "label": g["label"],
        "label_de": g.get("label_de", g["label"]),
        "title": a_cfg["title"],
        "institution": cfg["portal"]["institution"],
        # Above the zoom "native", tiles are drawn on request.
        "zoom": {"min": zmin, "start": int(a_cfg["start_zoom"]), "native": zoom,
                 "max": int(a_cfg["max_zoom"]), "dynamic": True},
        "bounds_latlon": [[min(lats), min(lons)], [max(lats), max(lons)]],
        "depth_step_m": m0["depth_step_m"],
        "highlight_depth_m": m0["highlight_depth_m"],
        # Depth classes for the legend.
        "depth_classes": load("scenarios")["flood_depth_classes"],
        "elev_range_m": m0["basemap"]["elev_range_m"],
        # Names and explanations come from the settings, so they can be changed without a new
        # model run. Fields with "_de" contain the German text.
        "scenarios": [{"id": s["id"], "label": s["label"], "detail": s["detail"],
                       "label_de": s.get("label_de", s["label"]),
                       "detail_de": s.get("detail_de", s["detail"])} for s in cfg["scenarios"]],
        "years": m0["years"],
        "quantiles": m0["quantiles"],
        "layers": [
            {k: lay[k] for k in ("id", "base_id", "scenario", "year", "quantile", "variant")}
            for lay in layers
        ],
        "compartments": [
            {"region": c["region"], "label": c["manifest"]["label"],
             "label_de": cfg["regions"][c["region"]].get("label_de", c["manifest"]["label"]),
             "sea": c["manifest"]["sea"],
             "outline": outline(c["manifest"]["bounds_utm"])}
            for c in comps
        ],
        # Background map: the own file if it exists (atlas-basemap), otherwise another source.
        "basemap": {k: v for k, v in a_cfg["basemap"].items()
                    if k != "pmtiles" or (out / v["file"]).exists()},
        # Sources of the data.
        "attribution": {
            "dem": "DGM1: " + ", ".join(states[s]["licence"] for s in g["sources"]),
            "gauges": "WSV PEGELONLINE",
            "slr": "IPCC AR6, Garner et al. 2021",
        },
        "generated": time.strftime("%Y-%m-%d %H:%M"),
    }
    atlas["dikes"] = _write_dikes(comps, cfg, out / "dikes.geojson")
    fac = _write_facilities(cfg, group, out / "facilities.geojson")
    if fac:
        atlas["facilities"] = fac
    if cfg["structures"].get("barrier_variant"):
        atlas["barriers"] = _barrier_points(cfg, comps)
    # Road access: only if the road network has been calculated.
    n_cfg = cfg["network"]
    if (ROOT / n_cfg["out_dir"].format(group=group) / "cells.npz").exists():
        atlas["access"] = {"services": list(n_cfg["services"]),
                           "delay_min": n_cfg["delay_report_min"]}
    # Probability of flooding: only if it has been calculated for all compartments.
    u_cfg = cfg["uncertainty"]
    thr = [ROOT / cfg["web"]["out_dir"].format(region=c["region"]) / "geotiff"
           / "_threshold__closed.tif" for c in comps]
    if all(p.exists() for p in thr):
        rmse = [float(c["manifest"]["idw_loo_rmse_m"]) for c in comps]
        sig = [math.hypot(float(u_cfg["dem_sigma_m"]), r) for r in rmse]
        atlas["uncertainty"] = {"variant": "closed",
                                "classes": [u_cfg["possible"], 0.5, u_cfg["likely"]],
                                "dem_sigma_m": u_cfg["dem_sigma_m"],
                                "idw_loo_rmse_m": [round(min(rmse), 2), round(max(rmse), 2)],
                                "sigma_data_m": [round(min(sig), 2), round(max(sig), 2)]}
    # Inhabitants: only if the census file exists.
    p_cfg = cfg.get("population")
    if p_cfg and (ROOT / p_cfg["raster"]).exists():
        atlas["population"] = {"attribution": p_cfg["credit"], "cell_m": p_cfg["cell_m"]}
    # Windows with 1 m cells that already have tiles (atlas-detail).
    if (out / "detail" / "detail.json").exists():
        atlas["detail"] = json.loads((out / "detail" / "detail.json").read_text(encoding="utf-8"))
        atlas["zoom"]["max"] = max(atlas["zoom"]["max"], atlas["detail"]["max_zoom"])
    (out / "atlas.json").write_text(json.dumps(atlas, indent=1), encoding="utf-8")

    # Copy the files of the web page.
    src = ROOT / "src" / "slr" / "portal"
    for name in ("viewer.html", "viewer.css", "viewer.js", "leaflet.css", "leaflet.min.js",
                 "protomaps-leaflet.js", "hcu-logo.png", "sources.html"):
        target = "index.html" if name == "viewer.html" else name
        shutil.copyfile(src / name, out / target)
    print(f"done in {(time.time() - t0) / 60:.1f} min -> {out}", flush=True)
    return out


# -------------------------------------------------------------------- tiles from zoom 13 on


class DynamicTiles:
    """Draws map tiles on request, directly from the model results.

    Each pixel shows the model cell in which its centre lies. If there is a 1 m result, it is
    used, otherwise the 10 m result. Nothing is smoothed or enlarged, so the flooding on the map
    ends exactly where it ends in the model.

    A tile is a picture whose three colour channels contain codes:

    - flooding: red = water depth, green = 255 if dry behind defences
    - terrain: red = hillshade, green = height, blue = 255 if water today
    """

    def __init__(self, group: str = "northern_germany"):
        """Find the result files of all compartments and of the 1 m windows."""
        import threading

        cfg = load("prototype")
        self.step = float(cfg["web"]["depth_step_m"])
        self.comps, self.windows = [], []
        for region in cfg["groups"][group]["regions"]:
            gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
            if (gdir / "_masks.tif").exists():
                c = {"bounds": tuple(cfg["regions"][region]["bounds"]), "dir": gdir,
                     "region": region}
                coast = cfg.get("detail", {}).get("coast")
                if coast:  # folder of the 1 m results, used as soon as they are complete
                    c["dir1m"] = ROOT / coast["out_dir"].format(region=region) / "geotiff"
                self.comps.append(c)
        d_cfg = cfg.get("detail", {})
        for wid, w in d_cfg.get("windows", {}).items():
            gdir = ROOT / d_cfg["out_dir"].format(window=wid) / "geotiff"
            if w["region"] in cfg["groups"][group]["regions"] and (gdir / "_terrain.tif").exists():
                self.windows.append({"bounds": tuple(w["bounds"]), "dir": gdir})
        self._local = threading.local()
        self.group = group
        self._lock = threading.Lock()  # only one thread at a time may fill the caches below
        self._acc, self._acc_cls = None, {}
        self._prob_cache = {}  # water levels for the probability, already calculated

    def _ds(self, path: Path):
        """Open a raster file, or use it again if it is already open in this thread."""
        import rasterio

        cache = self._local.__dict__.setdefault("ds", {})
        if path not in cache:
            cache[path] = rasterio.open(path) if path.exists() else None
        return cache[path]

    def _sample(self, path: Path, bands, e, n):
        """Read the values of a raster at many points (EPSG:25832). None if the file is missing.

        Only the needed part is read, and not finer than the tile needs it.
        """
        import numpy as np
        from rasterio.windows import Window

        ds = self._ds(path)
        if ds is None:
            return None
        t = ds.transform
        col = np.floor((e - t.c) / t.a).astype(np.int64)
        row = np.floor((t.f - n) / -t.e).astype(np.int64)
        np.clip(col, 0, ds.width - 1, out=col)
        np.clip(row, 0, ds.height - 1, out=row)
        r0, r1, c0, c1 = row.min(), row.max() + 1, col.min(), col.max() + 1
        f = max(1, -(-max(r1 - r0, c1 - c0) // 1024))
        oh, ow = max(1, (r1 - r0) // f), max(1, (c1 - c0) // f)
        data = ds.read(bands, window=Window(c0, r0, c1 - c0, r1 - r0),
                       out_shape=(len(bands), oh, ow))
        rr = np.minimum((row - r0) * oh // (r1 - r0), oh - 1)
        cc = np.minimum((col - c0) * ow // (c1 - c0), ow - 1)
        return data[:, rr, cc]

    def _codes(self, kind: str, name: str, src: dict, e, n):
        """The colour codes at many points from one 10 m result or one window. Or None."""
        import numpy as np

        d = src["dir"]
        out = np.zeros((3, e.size), dtype="uint8")
        if name == "terrain":
            v = self._sample(d / "_terrain.tif", [1, 2, 3], e, n)
            return None if v is None else v.astype("uint8")
        if kind == "window":
            v = self._sample(d / f"{name}.tif", [1, 2], e, n)
            if v is None:
                return None
            out[0], out[1] = v[0], (v[1] > 0) * 255
            return out
        depth = self._sample(d / f"{name}_depth.tif", [1], e, n)
        iso = self._sample(d / f"{name}_isolated.tif", [1], e, n)
        if depth is None or iso is None:
            return None
        dep = depth[0]
        wet = np.isfinite(dep)
        out[0][wet] = np.clip(np.round(dep[wet] / self.step), 1, 255)
        out[1] = (iso[0] > 0) * 255
        return out

    def _codes_1m(self, name: str, src: dict, e, n):
        """The same from the 1 m result of a compartment. Also returns where it has data.

        Parts that were left out of the 1 m model are filled with the 10 m result.
        """
        import numpy as np

        d = src["dir1m"]
        if not (d.parent / "summary.csv").exists():  # the 1 m run is not complete
            return None
        shade = self._sample(d / "_terrain.tif", [1], e, n)
        if shade is None:
            return None
        ok = shade[0] > 0
        if name == "terrain":
            v = self._sample(d / "_terrain.tif", [1, 2, 3], e, n)
            return v.astype("uint8"), ok
        if not (d / f"{name}.tif").exists():
            return None
        v = self._sample(d / f"{name}.tif", [1, 2], e, n)
        out = np.zeros((3, e.size), dtype="uint8")
        out[0], out[1] = v[0], (v[1] > 0) * 255
        return out, ok

    def _population(self, gx, gy, px: float):
        """Inhabitants per hectare as a code (value x 10, split into red and green).

        Zoomed in: each pixel shows the census cell (100 x 100 m) in which it lies. Zoomed out:
        a pixel covers many cells, so their inhabitants are added up and divided by the area.
        """
        import numpy as np
        from pyproj import Transformer
        from rasterio.windows import Window

        from slr import exposure

        loc = self._local.__dict__
        if "to_pop" not in loc:
            crs = load("prototype")["population"]["crs"]
            loc["to_pop"] = Transformer.from_crs("EPSG:3857", crs, always_xy=True)
            loc["from_pop"] = Transformer.from_crs(crs, "EPSG:3857", always_xy=True)
        path = exposure.population_raster()
        ds, t = self._ds(path), self._ds(path).transform
        cell = t.a
        ground = px * np.cos(np.arctan(np.sinh(gy[:, 0] / 6378137.0)))  # real pixel size in m
        e, n = (np.asarray(v).ravel() for v in loc["to_pop"].transform(gx.ravel(), gy.ravel()))
        if ground.max() <= cell:
            b = ds.bounds
            inside = (e >= b.left) & (e < b.right) & (n > b.bottom) & (n <= b.top)
            per_ha = np.where(inside, self._sample(path, [1], e, n)[0], 0) * (1e4 / cell**2)
        else:
            per_ha = np.zeros(e.size)
            c0 = max(0, int((e.min() - cell - t.c) // cell))
            c1 = min(ds.width, int((e.max() + cell - t.c) // cell) + 1)
            r0 = max(0, int((t.f - n.max() - cell) // cell))
            r1 = min(ds.height, int((t.f - n.min() + cell) // cell) + 1)
            data = ds.read(1, window=Window(c0, r0, c1 - c0, r1 - r0)) \
                if c1 > c0 and r1 > r0 else np.zeros((0, 0))
            rr, cc = np.nonzero(data)
            if rr.size:
                wx, wy = loc["from_pop"].transform(t.c + (c0 + cc + 0.5) * cell,
                                                   t.f - (r0 + rr + 0.5) * cell)
                pc = np.floor((np.asarray(wx) - (gx[0, 0] - px / 2)) / px).astype(np.int64)
                pr = np.floor(((gy[0, 0] + px / 2) - np.asarray(wy)) / px).astype(np.int64)
                k = (pc >= 0) & (pc < TILE) & (pr >= 0) & (pr < TILE)
                people = np.bincount(pr[k] * TILE + pc[k], weights=data[rr[k], cc[k]],
                                     minlength=TILE * TILE)
                per_ha = people / np.repeat(ground**2 / 1e4, TILE)
        code = np.clip(np.round(per_ha * 10), 0, 65535).astype("uint16")
        return np.stack([(code >> 8).astype("uint8"), (code & 255).astype("uint8"),
                         np.where(code > 0, 255, 0).astype("uint8")])

    def _access_cells(self):
        """Load the results of the road network (one result per census cell). Only once.

        Returns None if the road network has not been calculated.
        """
        import numpy as np
        from pyproj import Transformer

        from slr import exposure

        with self._lock:
            if self._acc is not None:
                return self._acc or None
            path = (ROOT / load("prototype")["network"]["out_dir"].format(group=self.group)
                    / "cells.npz")
            if not path.exists():
                self._acc = {}
                return None
            with np.load(path) as npz:
                arrays = {k: npz[k] for k in npz.files}
            ds = self._ds(exposure.population_raster())
            t = ds.transform
            ex, ey = Transformer.from_crs(analysis_crs(), ds.crs, always_xy=True).transform(
                arrays["x"], arrays["y"])
            col = np.floor((np.asarray(ex) - t.c) / t.a).astype(np.int64)
            row = np.floor((t.f - np.asarray(ey)) / -t.e).astype(np.int64)
            wx, wy = Transformer.from_crs(analysis_crs(), "EPSG:3857", always_xy=True).transform(
                arrays["x"], arrays["y"])
            self._acc = {"arrays": arrays, "key": row * ds.width + col, "width": ds.width,
                         "t": t, "wx": np.asarray(wx), "wy": np.asarray(wy)}
            return self._acc

    def _access_class(self, svc: str, lid: str):
        """All census cells with a problem for one service in one layer.

        1 = cut off, 2 = delayed, 3 = cut off only if the defences fail. If more than one is
        true, the order is 1, 2, 3. None if there is no result for this layer.
        """
        import numpy as np

        acc = self._access_cells()
        if acc is None:
            return None
        with self._lock:
            if (svc, lid) in self._acc_cls:
                return self._acc_cls[(svc, lid)]
            a = acc["arrays"]
            entry = None
            if f"{lid}|hold|{svc}|off" in a:
                cls = np.zeros(acc["key"].size, dtype=np.uint8)
                cls[a[f"{lid}|fail|{svc}|off"]] = 3
                cls[a[f"{lid}|hold|{svc}|late"]] = 2
                cls[a[f"{lid}|hold|{svc}|off"]] = 1
                hit = np.flatnonzero(cls)
                hit = hit[np.argsort(acc["key"][hit])]
                entry = {"key": acc["key"][hit], "cls": cls[hit],
                         "wx": acc["wx"][hit], "wy": acc["wy"][hit]}
            self._acc_cls[(svc, lid)] = entry
            return entry

    def _access(self, name: str, gx, gy, px: float):
        """Tile for road access: red = 1, 2 or 3 (see ``_access_class``), blue = 255 if set.

        Zoomed out, a pixel shows the most serious problem of all cells in it.
        """
        import numpy as np
        from pyproj import Transformer

        head, lid = name.split("__", 1)
        out = np.zeros((3, TILE * TILE), dtype="uint8")
        e = self._access_class(head[len("acc_"):], lid)
        if e is None or not e["key"].size:
            return out
        acc = self._acc
        t = acc["t"]
        ground = px * np.cos(np.arctan(np.sinh(gy[:, 0] / 6378137.0)))
        if ground.max() <= t.a:
            loc = self._local.__dict__
            if "to_pop" not in loc:
                crs = load("prototype")["population"]["crs"]
                loc["to_pop"] = Transformer.from_crs("EPSG:3857", crs, always_xy=True)
                loc["from_pop"] = Transformer.from_crs(crs, "EPSG:3857", always_xy=True)
            ex, ey = (np.asarray(v).ravel()
                      for v in loc["to_pop"].transform(gx.ravel(), gy.ravel()))
            key = (np.floor((t.f - ey) / -t.e).astype(np.int64) * acc["width"]
                   + np.floor((ex - t.c) / t.a).astype(np.int64))
            pos = np.minimum(np.searchsorted(e["key"], key), e["key"].size - 1)
            hit = e["key"][pos] == key
            out[0][hit] = e["cls"][pos[hit]]
        else:
            pc = np.floor((e["wx"] - (gx[0, 0] - px / 2)) / px).astype(np.int64)
            pr = np.floor(((gy[0, 0] + px / 2) - e["wy"]) / px).astype(np.int64)
            k = (pc >= 0) & (pc < TILE) & (pr >= 0) & (pr < TILE)
            code = np.full(TILE * TILE, 255, dtype=np.uint8)
            np.minimum.at(code, pr[k] * TILE + pc[k], e["cls"][k])
            out[0] = np.where(code == 255, 0, code)
        out[2] = np.where(out[0] > 0, 255, 0)
        return out

    def _prob_fields(self, c: dict, lid: str, mode: str):
        """The numbers that are needed for the probability of flooding in one layer.

        These are the rise, the uncertainty of the projection and the error of the data. They
        are calculated once and then used for all tiles. Returns None if there is no probability
        for this layer. It exists only for the variant "closed". The uncertainty of the
        projection can only be added for the median.
        """
        import re

        import numpy as np

        from slr import prototype, sealevel

        key = (c["region"], lid, mode)
        with self._lock:
            if key in self._prob_cache:
                return self._prob_cache[key]
        base, _, variant = lid.rpartition("__")
        ds = self._ds(c["dir"] / "_threshold__closed.tif")
        entry = None
        m = re.fullmatch(r"(.+)_(\d{4})_q(\d{2})", base)
        if variant == "closed" and ds is not None and (base == "present" or m):
            cfg = load("prototype")
            reg, s_cfg = cfg["regions"][c["region"]], cfg["sea_surface"]
            web = ROOT / cfg["web"]["out_dir"].format(region=c["region"]) / "web"
            rmse = json.loads((web / "manifest.json").read_text(encoding="utf-8"))["idw_loo_rmse_m"]
            s_data = float(np.hypot(float(cfg["uncertainty"]["dem_sigma_m"]), float(rmse)))
            gauges = prototype._gauges(tuple(reg["bounds"]), s_cfg["gauge_margin_m"],
                                       reg.get("sea", "north_sea"))
            xy = np.column_stack([gauges.geometry.x, gauges.geometry.y])
            # Values at the gauges, spread over a coarse grid.

            def coarse(values):
                return sealevel._idw_coarse(xy, values, ds.transform, ds.shape,
                                            s_cfg["idw_power"], s_cfg["coarse_res_m"])

            if base == "present":
                entry = {"rise": None, "slr": None}
            else:
                sc = next(s for s in cfg["scenarios"] if s["id"] == m.group(1))
                q = int(m.group(3)) / 100
                if mode == "data" or q == 0.5:
                    qs = (q, 0.17, 0.83) if mode == "total" else (q,)
                    r = {k: sealevel.rise_at_gauges(
                        gauges, sc["ar6"]["scenario"], int(m.group(2)), quantile=k,
                        confidence=sc["ar6"]["confidence"])["rise_m"].to_numpy() for k in qs}
                    entry = {"rise": coarse(r[q]),
                             "slr": coarse((r[0.83] - r[0.17]) / 1.908) if mode == "total"
                             else None}
            if entry is not None:
                entry.update(s_data=s_data, transform=ds.transform)
        with self._lock:
            self._prob_cache[key] = entry
        return entry

    def _prob(self, c: dict, lid: str, mode: str, e, n):
        """Tile for the probability of new flooding.

        ``mode`` "data": only the errors of the data. "total": also the uncertainty of the
        projection. Red = probability in per cent, blue = 255 if it is shown.
        """
        import numpy as np
        from scipy.special import ndtr

        from slr import sealevel

        f = self._prob_fields(c, lid, mode)
        if f is None:
            return None
        th = self._sample(c["dir"] / "_threshold__closed.tif", [1], e, n)[0].astype("float64")
        t = f["transform"]
        rows = np.floor((t.f - n) / -t.e)
        cols = np.floor((e - t.c) / t.a)
        rise = 0.0 if f["rise"] is None else sealevel.coarse_at(*f["rise"], rows, cols)
        sigma = f["s_data"] if f["slr"] is None else np.hypot(
            f["s_data"], sealevel.coarse_at(*f["slr"], rows, cols))
        with np.errstate(invalid="ignore"):
            p = ndtr((rise - th) / sigma)
            show = p >= float(load("prototype")["uncertainty"]["possible"])
        out = np.zeros((3, e.size), dtype="uint8")
        out[0][show] = np.clip(np.round(p[show] * 100), 1, 100)
        out[2][show] = 255
        return out

    def render(self, name: str, z: int, x: int, y: int) -> bytes | None:
        """Draw one tile (zoom z, column x, row y) as a PNG picture. None if it is empty.

        ``name`` is the name of a layer, "terrain", "population", "acc_<service>__<layer>" for
        road access or "prob_<data or total>__<layer>" for the probability.
        """
        import io

        import numpy as np
        from PIL import Image
        from pyproj import Transformer

        from slr.prototype import WEB_HALF, web_pixel

        px = web_pixel(z)
        # Coordinates of all pixel centres.
        i = np.arange(TILE) + 0.5
        gx, gy = np.meshgrid(-WEB_HALF + (x * TILE + i) * px, WEB_HALF - (y * TILE + i) * px)
        if name == "population" or name.startswith("acc_"):
            out = (self._population(gx, gy, px) if name == "population"
                   else self._access(name, gx, gy, px))
            if not out[2].any():
                return None
            buf = io.BytesIO()
            Image.fromarray(np.ascontiguousarray(out.T.reshape(TILE, TILE, 3)), "RGB").save(
                buf, format="PNG", compress_level=1)
            return buf.getvalue()
        tr = self._local.__dict__.get("to_utm")
        if tr is None:
            tr = self._local.to_utm = Transformer.from_crs("EPSG:3857", analysis_crs(),
                                                           always_xy=True)
        e, n = (np.asarray(v).ravel() for v in tr.transform(gx.ravel(), gy.ravel()))
        out = np.zeros((3, e.size), dtype="uint8")
        todo = np.ones(e.size, dtype=bool)
        prob = None
        if name.startswith("prob_"):
            prob = name[len("prob_"):].split("__", 1)
            if len(prob) != 2 or prob[0] not in ("data", "total"):
                return None

        # First the 1 m windows, then the compartments.
        def inside(b):
            return (e >= b[0]) & (e < b[2]) & (n > b[1]) & (n <= b[3])

        for w in ([] if prob else self.windows):
            sel = todo & inside(w["bounds"])
            if sel.any():
                v = self._codes("window", name, w, e[sel], n[sel])
                if v is not None:
                    out[:, sel] = v
                    todo &= ~sel
        cand = [c for c in self.comps if inside(c["bounds"]).any()]
        if cand and todo.any():
            score = np.stack([np.minimum.reduce([e - c["bounds"][0], c["bounds"][2] - e,
                                                 n - c["bounds"][1], c["bounds"][3] - n])
                              for c in cand])
            owner = score.argmax(axis=0)
            todo &= score.max(axis=0) > 0
            for k, c in enumerate(cand):
                idx = np.flatnonzero(todo & (owner == k))
                if not idx.size:
                    continue
                if prob:
                    v = self._prob(c, prob[1], prob[0], e[idx], n[idx])
                    if v is not None:
                        out[:, idx] = v
                    continue
                if c.get("dir1m"):
                    got = self._codes_1m(name, c, e[idx], n[idx])
                    if got is not None:
                        vals, ok = got
                        out[:, idx[ok]] = vals[:, ok]
                        idx = idx[~ok]
                if idx.size:
                    v = self._codes("compartment", name, c, e[idx], n[idx])
                    if v is not None:
                        out[:, idx] = v
        if not out.any():
            return None
        buf = io.BytesIO()
        Image.fromarray(np.ascontiguousarray(out.T.reshape(TILE, TILE, 3)), "RGB").save(
            buf, format="PNG", compress_level=1)
        return buf.getvalue()


def _add_overviews(path: Path) -> bool:
    """Add smaller versions of a raster, so the map can read it faster when zoomed out.

    Returns False if they already exist.
    """
    import rasterio
    from rasterio.enums import Resampling

    with rasterio.open(path, "r+") as ds:
        if ds.overviews(1):
            return False
        ds.build_overviews([2, 4, 8, 16], Resampling.nearest)
    return True


def prepare_dynamic(group: str = "northern_germany") -> None:
    """Prepare older results, so the map can draw tiles from them (see ``DynamicTiles``).

    Adds files that did not exist in earlier versions of the model run.
    """
    from slr import prototype

    cfg = load("prototype")
    t0 = time.time()
    for region in cfg["groups"][group]["regions"]:
        gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
        if (gdir / "_masks.tif").exists() and not (gdir / "_terrain.tif").exists():
            prototype.export_terrain(region)
            print(f"    {region}: terrain raster written", flush=True)
        thr = gdir / "_threshold__closed.tif"
        if thr.exists() and _add_overviews(thr):
            print(f"    {region}: overviews on the flood thresholds", flush=True)
    d_cfg = cfg.get("detail", {})
    for wid in d_cfg.get("windows", {}):
        gdir = ROOT / d_cfg["out_dir"].format(window=wid) / "geotiff"
        n = sum(_add_overviews(p) for p in sorted(gdir.glob("*.tif")))
        if n:
            print(f"    {wid}: overviews on {n} rasters", flush=True)
    out = ROOT / cfg["atlas"]["out_dir"].format(group=group)
    if (out / "atlas.json").exists():
        atlas = json.loads((out / "atlas.json").read_text(encoding="utf-8"))
        atlas["zoom"]["dynamic"] = True
        atlas["zoom"]["max"] = int(cfg["atlas"]["max_zoom"])
        (out / "atlas.json").write_text(json.dumps(atlas, indent=1), encoding="utf-8")
    print(f"done in {(time.time() - t0) / 60:.1f} min", flush=True)


# ------------------------------------------------------------------------- windows with 1 m cells


def _detail_tiles(job) -> dict:
    """Create all tiles of one layer for one 1 m window. Runs in its own process.

    Around the window, the pixels of the normal tiles are used.
    """
    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin
    from rasterio.warp import reproject

    from slr.prototype import WEB_HALF, web_pixel

    name, src, win_bounds, box, native, zd, atlas_dir, dest = job
    terrain = name == "terrain"
    reduce = _reduce_terrain if terrain else _reduce_flood
    pix = web_pixel(zd)
    size = TILE << (zd - native - 1)
    px0, py0, px1, py1 = box
    left, bottom, right, top = win_bounds
    # A grid with only ones shows which pixels lie inside the window.
    ones = np.ones((int(round((top - bottom) / 10)), int(round((right - left) / 10))), "uint8")
    index: dict[int, list[int]] = {}
    with rasterio.open(src) as ds:
        for bx in range(px0 // size, (px1 - 1) // size + 1):
            for by in range(py0 // size, (py1 - 1) // size + 1):
                dst_t = from_origin(-WEB_HALF + bx * size * pix, WEB_HALF - by * size * pix,
                                    pix, pix)
                warp = {"dst_transform": dst_t, "dst_crs": "EPSG:3857", "src_nodata": None,
                        "dst_nodata": None, "init_dest_nodata": False}
                inside = np.zeros((size, size), "uint8")
                reproject(ones, inside, src_transform=from_origin(left, top, 10, 10),
                          src_crs=analysis_crs(), resampling=Resampling.nearest, **warp)
                fine = np.zeros((size, size, 3), "uint8")
                band = np.zeros((size, size), "uint8")
                for b in range(ds.count):
                    # Codes must stay as they are. Only hillshade and height may be smoothed.
                    rs = Resampling.bilinear if terrain and b < 2 else Resampling.nearest
                    band[:] = 0
                    reproject(rasterio.band(ds, b + 1), band, resampling=rs, **warp)
                    fine[..., b] = band
                block = np.zeros((size, size, 3), "uint8")
                parent = atlas_dir / "tiles" / name / str(native) / str(bx >> 1) / f"{by >> 1}.png"
                if parent.exists():
                    half = TILE // 2
                    r0, c0 = (by & 1) * half, (bx & 1) * half
                    q = np.asarray(Image.open(parent).convert("RGB"))[r0:r0 + half, c0:c0 + half]
                    f = size // half
                    block = np.repeat(np.repeat(q, f, axis=0), f, axis=1)
                block = np.where(inside[..., None] > 0, fine, block)
                del fine, inside
                for z in range(zd, native, -1):
                    n, span = block.shape[0] // TILE, TILE << (zd - z)
                    for j in range(n):
                        for i in range(n):
                            tx, ty = bx * n + i, by * n + j
                            if not (tx * span < px1 and (tx + 1) * span > px0
                                    and ty * span < py1 and (ty + 1) * span > py0):
                                continue
                            t = block[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE]
                            if not t.any():
                                continue
                            d = dest / str(z) / str(tx)
                            d.mkdir(parents=True, exist_ok=True)
                            Image.fromarray(np.ascontiguousarray(t), "RGB").save(
                                d / f"{ty}.png", compress_level=6)
                            index.setdefault(z, []).extend([tx, ty])
                    if z > native + 1:
                        block = reduce(block)
    return {"name": name, "index": index}


def build_detail(group: str = "northern_germany", workers: int = 4) -> Path | None:
    """Create the tiles for the 1 m windows and add them to the atlas.

        python -m slr.cli atlas-detail --group northern_germany

    Run it after ``atlas-build``, because the normal tiles are needed around the windows.
    """
    from concurrent.futures import ProcessPoolExecutor

    from pyproj import Transformer
    from rasterio.warp import transform_bounds

    from slr.prototype import WEB_HALF, web_pixel

    cfg = load("prototype")
    d_cfg = cfg["detail"]
    out = ROOT / cfg["atlas"]["out_dir"].format(group=group)
    if not (out / "atlas.json").exists():
        raise SystemExit(f"No atlas at {out}. Run: python -m slr.cli atlas-build --group {group}")
    atlas = json.loads((out / "atlas.json").read_text(encoding="utf-8"))
    native, zd = int(atlas["zoom"]["native"]), int(d_cfg["zoom"])
    regions = set(cfg["groups"][group]["regions"])
    t0 = time.time()

    windows, jobs = [], []
    to_ll = Transformer.from_crs(analysis_crs(), "EPSG:4326", always_xy=True)
    pix = web_pixel(zd)
    for wid, w in d_cfg["windows"].items():
        gdir = ROOT / d_cfg["out_dir"].format(window=wid) / "geotiff"
        if w["region"] not in regions:
            continue
        if not (gdir / "_terrain.tif").exists():
            print(f"    {wid}: not run yet (python -m slr.cli detail --window {wid})", flush=True)
            continue
        left, bottom, right, top = w["bounds"]
        x0, y0, x1, y1 = transform_bounds(analysis_crs(), "EPSG:3857", left, bottom, right, top,
                                          densify_pts=21)
        box = [int((x0 + WEB_HALF) // pix), int((WEB_HALF - y1) // pix),
               int(-(-(x1 + WEB_HALF) // pix)), int(-(-(WEB_HALF - y0) // pix))]
        ring = [(left, bottom), (right, bottom), (right, top), (left, top)]
        lon, lat = to_ll.transform(*zip(*ring, strict=True))
        windows.append({"id": wid, "label": w["label"], "label_de": w.get("label_de", w["label"]),
                        "px": box, "outline": [[round(a, 6), round(b, 6)]
                                               for a, b in zip(lat, lon, strict=True)]})
        names = ["terrain"] + [lay["id"] for lay in atlas["layers"]
                               if (gdir / f"{lay['id']}.tif").exists()]
        for name in names:
            src = gdir / ("_terrain.tif" if name == "terrain" else f"{name}.tif")
            jobs.append((name, src, (left, bottom, right, top), box, native, zd, out,
                         out / "detail" / name))
    if not windows:
        print(f"{group}: no finished 1 m detail window", flush=True)
        return None

    if (out / "detail").exists():
        shutil.rmtree(out / "detail")
    print(f"{group}: {len(windows)} detail window(s), {len(jobs)} tile sets, "
          f"z{native + 1}-z{zd}", flush=True)
    merged: dict[str, dict[int, list[int]]] = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for n, res in enumerate(pool.map(_detail_tiles, jobs), 1):
            idx = merged.setdefault(res["name"], {})
            for z, v in res["index"].items():
                idx.setdefault(z, []).extend(v)
            if n % 10 == 0 or n == len(jobs):
                print(f"    [{n}/{len(jobs)}] tile sets", flush=True)
    for name, idx in merged.items():
        (out / "detail" / name).mkdir(parents=True, exist_ok=True)
        (out / "detail" / name / "index.json").write_text(
            json.dumps({str(z): v for z, v in sorted(idx.items())}, separators=(",", ":")),
            encoding="utf-8")
    detail = {"zoom": zd, "max_zoom": int(d_cfg["max_zoom"]), "windows": windows}
    (out / "detail" / "detail.json").write_text(json.dumps(detail, indent=1), encoding="utf-8")
    atlas["detail"] = detail
    atlas["zoom"]["max"] = max(int(cfg["atlas"]["max_zoom"]), detail["max_zoom"])
    (out / "atlas.json").write_text(json.dumps(atlas, indent=1), encoding="utf-8")
    src = ROOT / "src" / "slr" / "portal"
    for name in ("viewer.js", "viewer.css"):
        shutil.copyfile(src / name, out / name)
    tiles = sum(len(v) // 2 for idx in merged.values() for v in idx.values())
    print(f"done in {(time.time() - t0) / 60:.1f} min: {tiles} tiles -> {out / 'detail'}",
          flush=True)
    return out / "detail"


# ------------------------------------------------------------------------------ results page


def _owned(comps, i: int, transform, shape, chunk: int = 1024):
    """Which cells are counted for compartment ``i``?

    Compartments overlap. Each cell belongs to the one in which it lies farthest away from the
    edge, so nothing is counted twice.
    """
    import numpy as np

    left, bottom, right, top = comps[i]["manifest"]["bounds_utm"]
    e = transform.c + (np.arange(shape[1]) + 0.5) * transform.a
    others = []
    for j, c in enumerate(comps):
        if j == i:
            continue
        ol, ob, orr, ot = c["manifest"]["bounds_utm"]
        if ol < right and orr > left and ob < top and ot > bottom:
            others.append((j, ol, ob, orr, ot))
    owned = np.ones(shape, dtype=bool)
    if not others:
        return owned
    dx = np.minimum(e - left, right - e)[None, :]
    for r0 in range(0, shape[0], chunk):
        r1 = min(shape[0], r0 + chunk)
        n = (transform.f - (np.arange(r0, r1) + 0.5) * transform.a)[:, None]
        mine = np.minimum(dx, np.minimum(n - bottom, top - n))
        for j, ol, ob, orr, ot in others:
            theirs = np.minimum(np.minimum(e - ol, orr - e)[None, :], np.minimum(n - ob, ot - n))
            owned[r0:r1] &= (mine > theirs) if j < i else (mine >= theirs)
    return owned


def summarise(group: str = "northern_germany") -> Path:
    """Calculate the areas and inhabitants of every layer and write the results page.

    The numbers come from the 10 m results and not from the map tiles. Cells in the overlap of
    compartments are counted once. Writes summary.csv and docs/results-<group>.md.
    """
    import csv

    import numpy as np
    import rasterio

    from slr import exposure, flood

    cfg, comps, _zoom = _compartments(group)
    with_pop = bool(cfg.get("population"))
    pop_area = {}  # inhabitants per compartment
    a_cfg = cfg["atlas"]
    out = ROOT / a_cfg["out_dir"].format(group=group)
    out.mkdir(parents=True, exist_ok=True)
    highlight = float(cfg["web"]["highlight_depth_m"])
    breaks = load("scenarios")["flood_depth_classes"]["breaks_m"]
    s_cfg = a_cfg["suspects"]
    t0 = time.time()
    rows, suspects = [], []
    for i, c in enumerate(comps):
        gdir = c["web"].parent / "geotiff"
        layers = c["manifest"]["layers"]
        with rasterio.open(gdir / f"{layers[0]['id']}_depth.tif") as ds:
            transform, shape = ds.transform, ds.shape
        owned = _owned(comps, i, transform, shape)
        cell_km2 = transform.a * transform.a / 1e6
        suspects += _suspects(c, gdir, owned, transform, s_cfg)
        people = None
        if with_pop:
            people = exposure.population_on_grid(transform, shape)
            people[~owned] = 0
            with rasterio.open(gdir / "_terrain.tif") as ds:
                pop_area[c["region"]] = float(people[ds.read(1) > 0].sum())
        for lay in layers:
            with rasterio.open(gdir / f"{lay['id']}_depth.tif") as ds:
                d = ds.read(1)
            with rasterio.open(gdir / f"{lay['id']}_isolated.tif") as ds:
                iso = ds.read(1).astype(bool)
            # wet = new flooding, deep = deeper than the value of the highlight
            wet = np.isfinite(d) & owned
            deep = wet & (np.nan_to_num(d) >= highlight)
            row = {
                "region": c["region"], "layer": lay["id"], "scenario": lay["scenario"],
                "year": lay["year"], "quantile": lay["quantile"], "variant": lay["variant"],
                "flooded_km2": round(float(wet.sum()) * cell_km2, 3),
                "deep_km2": round(float(deep.sum()) * cell_km2, 3),
                "isolated_km2": round(float((iso & owned).sum()) * cell_km2, 3),
                "edge_contact_km": lay["stats"]["edge_contact_km"],
                # Results of older runs do not have this value.
                "edge_open_km": lay["stats"].get("edge_open_km", lay["stats"]["edge_contact_km"]),
                "coverage_flooded_km": lay["stats"].get("coverage_end_km", {}).get("flooded"),
                "coverage_behind_km": lay["stats"].get("coverage_end_km", {}).get("behind"),
            }
            if people is not None:
                row["people_flooded"] = round(float(people[wet].sum()), 1)
                row["people_behind"] = round(float(people[iso & owned].sum()), 1)
            # Area and inhabitants per depth class.
            cls = flood.classify(np.where(wet, d, np.nan), breaks)
            for k in range(1, len(breaks) + 2):
                in_k = cls == k
                row[f"class{k}_km2"] = round(float(in_k.sum()) * cell_km2, 3)
                if people is not None:
                    row[f"class{k}_people"] = round(float(people[in_k].sum()), 1)
            rows.append(row)
            del d, iso, wet, deep, cls
        del people
        print(f"    [{i + 1}/{len(comps)}] {c['region']}: {len(layers)} layers, "
              f"{owned.mean():.0%} of its cells counted here", flush=True)
        del owned

    with open(out / "summary.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    doc = ROOT / a_cfg["summary_doc"].format(group=group)
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(_results_markdown(cfg, group, comps, rows, highlight, suspects, pop_area),
                   encoding="utf-8")
    print(f"done in {(time.time() - t0) / 60:.1f} min -> {doc}", flush=True)
    return doc


def _suspects(comp, gdir, owned, transform, s_cfg) -> list[dict]:
    """Find flooded areas that are deeper than the rise. They should be checked first.

    Land that is dry today cannot become deeper than the rise. Such areas are reached through
    an opening in a dike, or a structure is missing.
    """
    import numpy as np
    import rasterio
    from pyproj import Transformer
    from scipy import ndimage

    lay = next((x for x in comp["manifest"]["layers"] if x["id"] == s_cfg["layer"]), None)
    if lay is None:
        return []
    inside = [g["inside"] for g in comp["manifest"]["gauges"]]
    rise = max(r for r, k in zip(lay["stats"]["rise_m"], inside, strict=True) if k)
    with rasterio.open(gdir / f"{lay['id']}_depth.tif") as ds:
        d = ds.read(1)
    wet = np.isfinite(d) & owned
    lab, n = ndimage.label(wet, structure=np.ones((3, 3), dtype=bool))
    if n == 0:
        return []
    idx = np.arange(1, n + 1)
    cell_km2 = transform.a * transform.a / 1e6
    area = ndimage.sum(wet, lab, idx) * cell_km2
    mean_d = ndimage.mean(np.nan_to_num(d), lab, idx)
    pick = np.flatnonzero((area >= s_cfg["min_area_km2"])
                          & (mean_d > rise + s_cfg["depth_margin_m"]))
    if pick.size == 0:
        return []
    centres = ndimage.center_of_mass(wet, lab, idx[pick])
    to_ll = Transformer.from_crs(analysis_crs(), "EPSG:4326", always_xy=True)
    out = []
    for k, (r, c) in zip(pick, centres, strict=True):
        lon, lat = to_ll.transform(transform.c + (c + 0.5) * transform.a,
                                   transform.f - (r + 0.5) * transform.a)
        out.append({"region": comp["region"], "label": comp["manifest"]["label"],
                    "area_km2": float(area[k]), "mean_depth_m": float(mean_d[k]),
                    "rise_m": float(rise), "lat": lat, "lon": lon})
    return out


def plausibility(cfg, comps) -> list[dict]:
    """Automatic checks of each compartment. Returns a list of warnings.

    For example: water behind the coastline today, or a flood that reaches the edge of the
    modelled area. The limits are in the settings (atlas.plausibility).
    """
    p = cfg["atlas"]["plausibility"]
    out = []
    for c in comps:
        m = c["manifest"]
        layers = {x["id"]: x["stats"] for x in m["layers"]}
        ref, raw = layers.get(p["layer"]), layers.get(p["raw_layer"])
        if ref is None:
            continue
        inside = [g["inside"] for g in m["gauges"]]
        rise = max(r for r, k in zip(ref["rise_m"], inside, strict=True) if k)

        def warn(check, detail, _c=c):
            out.append({"label": _c["manifest"]["label"], "check": check, "detail": detail})

        if (m["sea"] == "north_sea" and raw and raw["flooded_km2"] >= p["raw_min_km2"]
                and ref["flooded_km2"] > p["closed_raw_max_ratio"] * raw["flooded_km2"]):
            warn("Locks closed ≈ as in DGM1",
                 f"{ref['flooded_km2']:.1f} vs {raw['flooded_km2']:.1f} km²: structures barely "
                 "matter, water may pass the defence line elsewhere")
        if ref["flooded_km2"] > 0 and ref["mean_depth_m"] > rise + p["depth_margin_m"]:
            warn("Deeper than the rise",
                 f"mean depth {ref['mean_depth_m']:.2f} m at {rise:.2f} m rise: land that was "
                 "already low got connected (spill point or data error)")
        lw = m.get("land_water_today_km2", {}).get("closed")
        if lw is not None and lw > p["land_water_today_warn_km2"]:
            warn("Water today behind the coastline",
                 f"{lw:.1f} km² of land-side low ground counts as water today (away from rivers "
                 "and canals): likely a present-day leak, missing from every figure")
        closed = [x["stats"] for x in m["layers"] if x["variant"] == "closed"]
        edge = max(x.get("edge_open_km", x["edge_contact_km"]) for x in closed)
        if edge > p["edge_contact_warn_km"]:
            warn("Edge contact", f"{edge:.1f} km of open compartment edge reached (no "
                 "neighbouring compartment covers it): widen the boundary")
        cov = max((x.get("coverage_end_km", {}).get("behind") or 0) for x in closed)
        if cov > p["coverage_end_warn_km"]:
            warn("End of the terrain", f"low land behind defences reaches {cov:.0f} km of the "
                 "inland end of the DGM1 coverage: it continues without terrain, so the area "
                 "and the people behind defences are cut short there")
    return out


def _results_markdown(cfg, group, comps, rows, highlight, suspects, pop_area=None) -> str:
    """Write the text of the results page. All numbers come from the results."""
    g = cfg["groups"][group]
    m0 = comps[0]["manifest"]
    years, qs = m0["years"], m0["quantiles"]
    q_lo, q_mid, q_hi = min(qs), 0.5, max(qs)
    future = [s for s in m0["scenarios"] if s["id"] != "present"]

    # Small helpers: sum over compartments, number format, and one table row per scenario.
    def total(key, **sel):
        return sum(r[key] for r in rows if all(r[k] == v for k, v in sel.items()))

    def km(v):
        return f"{v:,.0f}" if v >= 100 else f"{v:,.1f}"

    def pct(q):
        n = int(round(q * 100))
        suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"{n}{suffix}"

    def table(value):
        out = ["| Scenario | " + " | ".join(str(y) for y in years) + " |",
               "|---|" + "---:|" * len(years)]
        for s in future:
            out.append(f"| {s['label']} | " + " | ".join(value(s, y) for y in years) + " |")
        return out

    def flooded(s, y, q, variant="closed", **extra):
        return total("flooded_km2", scenario=s["id"], year=y, quantile=q, variant=variant,
                     **extra)

    lines = [
        f"# Results — {g['label']}",
        "",
        f"*Generated by `python -m slr.cli atlas-summary --group {group}` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. Do not edit by hand; re-run instead.*",
        "",
        f"Prototype model at {cfg['grid']['compute_res_m']} m in {len(comps)} compartments. "
        "Where compartments overlap, each cell is counted once, in the compartment it lies "
        "deepest inside. Areas are km² of land; water at today's level (mean high tide on "
        "the North Sea, mean water on the Baltic) is excluded.",
        "",
    ]
    checks = plausibility(cfg, comps)
    p_cfg = cfg["atlas"]["plausibility"]
    lines += [
        "## Plausibility checks",
        "",
        f"Automatic, per compartment, on {p_cfg['layer'].replace('__', ' ')}. A warning does "
        "not mean the figure is wrong, only that it needs a look before it is used.",
        "",
    ]
    if checks:
        lines += ["| Compartment | Check | Detail |", "|---|---|---|"]
        lines += [f"| {x['label']} | {x['check']} | {x['detail']} |" for x in checks]
    else:
        lines.append("No warnings.")
    lines += [
        "",
        "## 1. New flooding",
        "",
        f"Locks and barriers closed. Median, with the {pct(q_lo)}–{pct(q_hi)} percentile "
        "range of the AR6 projection in brackets.",
        "",
    ]
    lines += table(lambda s, y: f"{km(flooded(s, y, q_mid))} "
                                f"({km(flooded(s, y, q_lo))}–{km(flooded(s, y, q_hi))})")
    dc = load("scenarios")["flood_depth_classes"]
    n_cls = len(dc["breaks_m"]) + 1
    if f"class{n_cls}_km2" in rows[0]:
        has_pop = f"class{n_cls}_people" in rows[0]
        lines += ["", "By depth class (no class is narrower than the depth "
                  "uncertainty of about ±0.3–0.5 m). Median, km²"
                  + (", inhabitants in brackets" if has_pop else "") + ":", "",
                  "| Scenario | Year | " + " | ".join(dc["labels"]) + " |",
                  "|---|---:|" + "---:|" * n_cls]
        for s in future:
            for y in years:
                cells = []
                for k in range(1, n_cls + 1):
                    a = total(f"class{k}_km2", scenario=s["id"], year=y, quantile=q_mid,
                              variant="closed")
                    cell = km(a)
                    if has_pop:
                        p = total(f"class{k}_people", scenario=s["id"], year=y,
                                  quantile=q_mid, variant="closed")
                        cell += f" ({round(p, -1 if p < 1000 else -2):,.0f})"
                    cells.append(cell)
                lines.append(f"| {s['label']} | {y} | " + " | ".join(cells) + " |")

    today_iso = total("isolated_km2", scenario="present", variant="closed")
    lines += [
        "",
        "## 2. Land below the water level, behind defences",
        "",
        f"Today: **{km(today_iso)} km²**. This land is dry only because dikes, locks and "
        "barriers hold; it floods only if a defence fails or is overtopped. Median:",
        "",
    ]
    lines += table(lambda s, y: km(total("isolated_km2", scenario=s["id"], year=y,
                                         quantile=q_mid, variant="closed")))

    ref, ref_year = future[len(future) // 2], years[len(years) // 2]
    last, last_year = future[-1], years[-1]
    n_sec = 3
    if pop_area:
        p_cfg = cfg["population"]

        def ppl(v):  # rounded, because the census is not more exact
            return f"{round(v, -1 if v < 1000 else -2):,.0f}"

        def people(key, s, y, q, **extra):
            return total(key, scenario=s["id"], year=y, quantile=q, variant="closed", **extra)

        def ranged(key):
            return lambda s, y: (f"{ppl(people(key, s, y, q_mid))} ({ppl(people(key, s, y, q_lo))}"
                                 f"–{ppl(people(key, s, y, q_hi))})")

        today_behind = total("people_behind", scenario="present", variant="closed")
        lines += [
            "",
            "## 3. Inhabitants",
            "",
            f"Zensus 2022 (reference date 15 May 2022): inhabitants per {p_cfg['cell_m']} m "
            "cell, taken as spread evenly over the cell and counted in the model's 10 m cells. "
            "Today's population for every year: no growth, decline or "
            "relocation. Cells with fewer than 3 inhabitants are not published and count as "
            f"empty. **{ppl(sum(pop_area.values()))}** inhabitants live in the modelled area "
            "(land with DGM1 terrain in the compartments). Low land that continues beyond the "
            "DGM1 coverage, and the people on it, is not counted.",
            "",
            f"In new flooding. Locks and barriers closed. Median, with the {pct(q_lo)}–"
            f"{pct(q_hi)} percentile range in brackets:",
            "",
        ]
        lines += table(ranged("people_flooded"))
        lines += [
            "",
            f"Behind defences, on land below the water level. Today: **{ppl(today_behind)}**. "
            "Median, range in brackets:",
            "",
        ]
        lines += table(ranged("people_behind"))
        over = [f"{s['label']} {y}" for s in future for y in years
                if people("people_behind", s, y, q_hi) < people("people_behind", s, y, q_mid)]
        if over:
            lines += ["", f"Where the upper end lies below the median ({', '.join(over)}), the "
                      "higher water overtops defences: land and people move from behind "
                      "defences into new flooding."]
        lines += [
            "",
            f"Per compartment, median: inhabitants in new flooding for {ref['label']} "
            f"{ref_year} and {last['label']} {last_year}.",
            "",
            "| Compartment | In the modelled area | Behind defences today | "
            f"{ref['label']} {ref_year} | {last['label']} {last_year} |",
            "|---|---:|---:|---:|---:|",
        ]
        for c in comps:
            r = c["region"]
            lines.append(
                f"| {c['manifest']['label']} | {ppl(pop_area.get(r, 0))} | "
                f"{ppl(total('people_behind', region=r, scenario='present', variant='closed'))} | "
                f"{ppl(people('people_flooded', ref, ref_year, q_mid, region=r))} | "
                f"{ppl(people('people_flooded', last, last_year, q_mid, region=r))} |")
        n_sec = 4

    def rise_range(s, y):
        vals = []
        for c in comps:
            lay = next((x for x in c["manifest"]["layers"]
                        if x["base_id"] == f"{s['id']}_{y}_q50" and x["variant"] == "closed"),
                       None)
            if lay:
                inside = [gg["inside"] for gg in c["manifest"]["gauges"]]
                vals += [r for r, k in zip(lay["stats"]["rise_m"], inside, strict=True) if k]
        return f"{min(vals):.2f}–{max(vals):.2f}" if vals else "–"

    lines += [
        "",
        f"## {n_sec}. Sea-level rise at the gauges",
        "",
        "AR6 relative sea-level rise without background vertical land movement, offset to "
        "each gauge's reference period. Range over the gauges inside the compartments, median "
        "projection, metres:",
        "",
    ]
    lines += table(rise_range)

    lines += [
        "",
        f"## {n_sec + 1}. Compartments",
        "",
        f"New flooding for {ref['label']} {ref_year} and {last['label']} {last_year}, median, "
        "closed. *Edge contact*: the longest stretch of compartment edge that new flooding "
        "reaches in any closed layer, where no other compartment covers the edge. There the "
        "flood may continue beyond the modelled area. *End of terrain*: km of the inland end of "
        "the DGM1 coverage reached by low land behind defences in any closed layer; that land "
        "continues without terrain and is cut short.",
        "",
        "| Compartment | Sea | Gauges inside | IDW LOO RMSE (m) | Behind defences today | "
        f"{ref['label']} {ref_year} | {last['label']} {last_year} | Edge contact (km) | "
        "End of terrain (km) | Land-side water today (km²) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in comps:
        r, mf = c["region"], c["manifest"]
        mine = [x for x in rows if x["region"] == r and x["variant"] == "closed"]
        edge = max((x["edge_open_km"] for x in mine), default=0.0)
        cov = max(((x.get("coverage_behind_km") or 0.0) for x in mine), default=0.0)
        sea = "North Sea" if mf["sea"] == "north_sea" else "Baltic"
        lines.append(
            f"| {mf['label']} | {sea} | {sum(gg['inside'] for gg in mf['gauges'])} | "
            f"{mf['idw_loo_rmse_m']:.3f} | "
            f"{km(total('isolated_km2', region=r, scenario='present', variant='closed'))} | "
            f"{km(flooded(ref, ref_year, q_mid, region=r))} | "
            f"{km(flooded(last, last_year, q_mid, region=r))} | {edge:.1f} | {cov:.0f} | "
            f"{mf.get('land_water_today_km2', {}).get('closed', float('nan')):.1f} |"
        )

    s_cfg = cfg["atlas"]["suspects"]
    ref_layer = next(x for x in m0["layers"] if x["id"] == s_cfg["layer"])
    ref_label = next(s["label"] for s in m0["scenarios"] if s["id"] == ref_layer["scenario"])
    lines += [
        "",
        f"## {n_sec + 2}. Check first: likely spill points",
        "",
        f"Patches of new flooding ({ref_label} {ref_layer['year']}, median, closed) of at least "
        f"{s_cfg['min_area_km2']} km² whose mean depth exceeds the largest sea-level rise at "
        f"the compartment's gauges by more than {s_cfg['depth_margin_m']} m. Land that was dry "
        "at today's high tide cannot be deeper than the rise, so each patch was already low and "
        "became connected through one opening: a low defence, or a structure missing from "
        "OpenStreetMap. Largest first; the position opens the atlas there.",
        "",
    ]
    if suspects:
        lines += ["| Compartment | Area (km²) | Mean depth (m) | Rise (m) | Position |",
                  "|---|---:|---:|---:|---|"]
        for s in sorted(suspects, key=lambda x: -x["area_km2"]):
            lines.append(
                f"| {s['label']} | {s['area_km2']:.2f} | {s['mean_depth_m']:.2f} | "
                f"{s['rise_m']:.2f} | [{s['lat']:.4f} N {s['lon']:.4f} E]"
                f"(http://127.0.0.1:8766/#layer={s_cfg['layer']}&map=13/{s['lat']:.4f}/"
                f"{s['lon']:.4f}) |"
            )
    else:
        lines.append("None.")

    lines += [
        "",
        f"## {n_sec + 3}. Effect of restoring locks and barriers",
        "",
        "New flooding, median: structures closed versus terrain as delivered. The difference "
        "enters through openings that bare-earth DGM1 cuts through locks, sluices and dikes.",
        "",
        "| Scenario | Year | Closed | As in DGM1 | Ratio |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in future:
        for y in years:
            cl, raw = flooded(s, y, q_mid), flooded(s, y, q_mid, variant="raw")
            ratio = f"{raw / cl:.0f}×" if cl > 0 else "–"
            lines.append(f"| {s['label']} | {y} | {km(cl)} | {km(raw)} | {ratio} |")
    if any(r["variant"] == "barriers_closed" for r in rows):
        has_pop = "people_flooded" in rows[0]
        lines += [
            "",
            f"## {n_sec + 4}. Storm-surge barriers shut",
            "",
            "New flooding, median, structures closed: storm-surge barriers open (as at mean "
            "high water) against shut, with the rivers behind them at their own level. "
            "The difference is the land a barrier keeps dry when it closes.",
            "",
            "| Scenario | Year | Open (km²) | Shut (km²) | Kept dry (km²) |"
            + (" Inhabitants, open | Inhabitants, shut |" if has_pop else ""),
            "|---|---:|---:|---:|---:|" + ("---:|---:|" if has_pop else ""),
        ]
        for s in future:
            for y in years:
                op = flooded(s, y, q_mid)
                sh = flooded(s, y, q_mid, variant="barriers_closed")
                line = f"| {s['label']} | {y} | {km(op)} | {km(sh)} | {km(op - sh)} |"
                if has_pop:
                    pp = [total("people_flooded", scenario=s["id"], year=y, quantile=q_mid,
                                variant=v) for v in ("closed", "barriers_closed")]
                    line += " " + " | ".join(f"{round(v, -1 if v < 1000 else -2):,.0f}"
                                             for v in pp) + " |"
                lines.append(line)
    if any(r["variant"] == "no_dikes" for r in rows):
        has_pop = "people_flooded" in rows[0]
        ppl_r = lambda v: f"{round(v, -1 if v < 1000 else -2):,.0f}"  # noqa: E731
        lines += [
            "",
            f"## {n_sec + 5}. Dikes removed",
            "",
            "New flooding, median: dikes intact (structures closed, barriers open) against every "
            "official dike line and every OSM-mapped dike removed from the terrain and lowered to "
            "the ground beside it, with the flow recomputed. *Bathtub*: intact "
            "plus all land below the "
            "level behind defences, i.e. every barrier gone, dikes, road embankments and natural "
            "high ground alike (the case in which the defences fail). Removing the dikes "
            "lies between the two: what stays dry beyond the bathtub figure is held by ground "
            "no mapped dike covers.",
            "",
            "| Scenario | Year | Dikes intact (km²) | Dikes removed (km²) | Bathtub (km²) |"
            + (" Inhabitants, intact | Inhabitants, removed |" if has_pop else ""),
            "|---|---:|---:|---:|---:|" + ("---:|---:|" if has_pop else ""),
        ]
        cases = [(next(s for s in m0["scenarios"] if s["id"] == "present"), None, None)] + [
            (s, y, q_mid) for s in future for y in years]
        for s, y, q in cases:
            sel = {"scenario": s["id"]} if y is None else {"scenario": s["id"], "year": y,
                                                          "quantile": q}
            it = total("flooded_km2", variant="closed", **sel)
            nd = total("flooded_km2", variant="no_dikes", **sel)
            bt = it + total("isolated_km2", variant="closed", **sel)
            line = f"| {s['label']} | {y or '–'} | {km(it)} | {km(nd)} | {km(bt)} |"
            if has_pop:
                line += (f" {ppl_r(total('people_flooded', variant='closed', **sel))} |"
                         f" {ppl_r(total('people_flooded', variant='no_dikes', **sel))} |")
            lines.append(line)
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- background map
# The background map (streets, names) comes from OpenStreetMap data, prepared by Protomaps. The
# part for Northern Germany is cut out once and saved in one file. So the map needs no other
# server for its background.
#
# The file has the format PMTiles: a header, a table of contents and the tiles. The functions
# with "_pm_" read and write this format. It is described here:
# https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md

def _pm_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Read a number that is stored with a variable number of bytes."""
    val = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if b < 0x80:
            return val, pos
        shift += 7


def _pm_put_varint(v: int, out: bytearray) -> None:
    """Write a number with a variable number of bytes."""
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)


def _pm_read_dir(raw: bytes) -> list[tuple[int, int, int, int]]:
    """Read the table of contents: tile number, position, length and number of repeats."""
    n, p = _pm_varint(raw, 0)
    cols: list[list[int]] = [[], [], [], []]
    last = 0
    for _ in range(n):
        v, p = _pm_varint(raw, p)
        last += v
        cols[0].append(last)
    for k in (3, 2):  # first the repeats, then the lengths
        for _ in range(n):
            v, p = _pm_varint(raw, p)
            cols[k].append(v)
    for i in range(n):
        v, p = _pm_varint(raw, p)
        cols[1].append(cols[1][i - 1] + cols[2][i - 1] if v == 0 and i > 0 else v - 1)
    return list(zip(*cols, strict=True))


def _pm_write_dir(entries: list[tuple[int, int, int, int]]) -> bytes:
    """Write a table of contents (compressed)."""
    import gzip

    out = bytearray()
    _pm_put_varint(len(entries), out)
    last = 0
    for e in entries:
        _pm_put_varint(e[0] - last, out)
        last = e[0]
    for k in (3, 2):
        for e in entries:
            _pm_put_varint(e[k], out)
    for i, e in enumerate(entries):
        follows = i > 0 and e[1] == entries[i - 1][1] + entries[i - 1][2]
        _pm_put_varint(0 if follows else e[1] + 1, out)
    return gzip.compress(bytes(out), mtime=0)


def _pm_tile_id(z: int, x: int, y: int) -> int:
    """The number of a tile in the file, calculated from zoom, column and row."""
    n = 1 << z
    d, s = 0, n >> 1
    while s:
        rx, ry = int(x & s > 0), int(y & s > 0)
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = n - 1 - x, n - 1 - y
            x, y = y, x
        s >>= 1
    return ((1 << 2 * z) - 1) // 3 + d


def _pm_tile_range(z: int, box: tuple[float, float, float, float]) -> tuple[range, range]:
    """Columns and rows of all tiles that cover an area (west, south, east, north)."""
    n = 1 << z

    def col(lon):
        return min(n - 1, max(0, int((lon + 180) / 360 * n)))

    def row(lat):
        lat = max(-85.0511, min(85.0511, lat))
        y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2
        return min(n - 1, max(0, int(y * n)))

    return range(col(box[0]), col(box[2]) + 1), range(row(box[3]), row(box[1]) + 1)


def build_basemap(group: str = "northern_germany", dry_run: bool = False) -> Path:
    """Cut the background map out of a map of the whole world.

        python -m slr.cli atlas-basemap --group northern_germany [--dry-run]

    Only the needed parts of the world file are downloaded. Small zoom levels cover a wide area,
    large zoom levels only the compartments. ``dry_run`` only shows the size of the download.
    Run ``atlas-build`` before. Returns the path of the file.
    """
    import gzip
    import struct
    import tempfile
    from concurrent.futures import ThreadPoolExecutor

    import numpy as np
    import requests

    cfg = load("prototype")
    p_cfg = cfg["atlas"]["basemap"]["pmtiles"]
    out_dir = ROOT / cfg["atlas"]["out_dir"].format(group=group)
    atlas = json.loads((out_dir / "atlas.json").read_text(encoding="utf-8"))
    url, max_z, z_detail = p_cfg["source"], int(p_cfg["max_zoom"]), int(p_cfg["detail_from_zoom"])
    (la0, lo0), (la1, lo1) = atlas["bounds_latlon"]
    pad = float(p_cfg["overview_pad"])
    wide = (lo0 - pad * (lo1 - lo0), la0 - pad * (la1 - la0),
            lo1 + pad * (lo1 - lo0), la1 + pad * (la1 - la0))
    mx, my = p_cfg["margin_deg"]
    boxes = []
    for c in atlas["compartments"]:
        lats, lons = [p[0] for p in c["outline"]], [p[1] for p in c["outline"]]
        boxes.append((min(lons) - mx, min(lats) - my, max(lons) + mx, max(lats) + my))

    # Numbers of all tiles that are needed.
    wanted: set[int] = set()
    for z in range(max_z + 1):
        for box in ([wide] if z < z_detail else boxes):
            xs, ys = _pm_tile_range(z, box)
            wanted.update(_pm_tile_id(z, x, y) for x in xs for y in ys)
    want = np.array(sorted(wanted), dtype=np.int64)
    print(f"basemap: {len(want):,} tile ids, zoom 0-{max_z}", flush=True)

    import threading

    local = threading.local()  # one connection per thread

    # Download a part of the world file. Try again up to five times.
    def fetch(offset: int, length: int) -> bytes:
        if not hasattr(local, "s"):
            local.s = requests.Session()
        for attempt in range(5):
            try:
                r = local.s.get(url, headers={"Range": f"bytes={offset}-{offset + length - 1}"},
                                timeout=120)
                if r.status_code == 206 and len(r.content) == length:
                    return r.content
                raise OSError(f"HTTP {r.status_code}, {len(r.content)} of {length} bytes")
            except (OSError, requests.RequestException):
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
        raise AssertionError

    head = fetch(0, 127)
    if head[:7] != b"PMTiles" or head[7] != 3:
        raise SystemExit(f"{url} is not a PMTiles v3 archive")
    (root_off, root_len, meta_off, meta_len, leaf_off, _, data_off, *_) = struct.unpack(
        "<11Q", head[8:96])
    internal, tile_comp, tile_type = head[97], head[98], head[99]
    if internal != 2:
        raise SystemExit("Only gzip-compressed PMTiles directories are supported")

    # Search the table of contents for the needed tiles.
    tiles: list[tuple[int, int, int]] = []  # tile number, position, length
    level = [_pm_read_dir(gzip.decompress(fetch(root_off, root_len)))]
    pool = ThreadPoolExecutor(max_workers=8)
    while level:
        leaves = []
        for entries in level:
            for i, (tid, off, ln, run) in enumerate(entries):
                end = entries[i + 1][0] if i + 1 < len(entries) else tid + (run or 1 << 62)
                k0 = int(np.searchsorted(want, tid))
                if run == 0:
                    if k0 < len(want) and want[k0] < end:
                        leaves.append((leaf_off + off, ln))
                    continue
                k1 = int(np.searchsorted(want, tid + run))
                tiles.extend((int(w), off, ln) for w in want[k0:k1])
        level = list(pool.map(lambda r: _pm_read_dir(gzip.decompress(fetch(*r))), leaves))
        if leaves:
            print(f"  read {len(leaves)} leaf directories", flush=True)
    tiles.sort()
    unique = sorted({(off, ln) for _, off, ln in tiles})
    size = sum(ln for _, ln in unique)
    print(f"basemap: {len(tiles):,} tiles present, {len(unique):,} distinct, "
          f"{size / 1e6:,.0f} MB to download", flush=True)
    if dry_run:
        return out_dir / p_cfg["file"]

    # Tiles that lie close together are downloaded in one piece. Equal tiles are stored once.
    runs, cur = [], [unique[0]]
    for off, ln in unique[1:]:
        s0 = cur[0][0]
        if off - (cur[-1][0] + cur[-1][1]) <= 65536 and off + ln - s0 <= 32 * 2**20:
            cur.append((off, ln))
        else:
            runs.append(cur)
            cur = [(off, ln)]
    runs.append(cur)
    new_off: dict[int, int] = {}
    out = out_dir / p_cfg["file"]
    out.parent.mkdir(parents=True, exist_ok=True)
    t0, done = time.time(), 0
    with tempfile.TemporaryFile(dir=out.parent) as body:
        pos = 0

        def get(run):
            s0, s1 = run[0][0], run[-1][0] + run[-1][1]
            return run, fetch(data_off + s0, s1 - s0)

        for b0 in range(0, len(runs), 16):  # 16 pieces at a time, to save memory
            for run, blob in pool.map(get, runs[b0:b0 + 16]):
                s0 = run[0][0]
                for off, ln in run:
                    body.write(blob[off - s0:off - s0 + ln])
                    new_off[off] = pos
                    pos += ln
                done += 1
                if done % 200 == 0 or done == len(runs):
                    print(f"  {done}/{len(runs)} ranges, {pos / 1e6:,.0f} MB, "
                          f"{(time.time() - t0) / 60:.1f} min", flush=True)
        pool.shutdown()

        # Table of contents of the new file.
        entries: list[tuple[int, int, int, int]] = []
        for tid, off, ln in tiles:
            o = new_off[off]
            last = entries[-1] if entries else None
            if last and last[1] == o and last[0] + last[3] == tid:
                entries[-1] = (last[0], o, ln, last[3] + 1)
            else:
                entries.append((tid, o, ln, 1))
        # Are the tiles stored in the order of their numbers?
        seen, firsts = set(), []
        for e in entries:
            if e[1] not in seen:
                seen.add(e[1])
                firsts.append(e[1])
        clustered = int(all(b > a for a, b in zip(firsts, firsts[1:], strict=False)))

        root, leaf_blob, leaf_size = _pm_write_dir(entries), b"", 4096
        while len(root) > 16384 - 127:  # the table must fit into the first 16 KB
            parts, ptrs = [], []
            for i in range(0, len(entries), leaf_size):
                ser = _pm_write_dir(entries[i:i + leaf_size])
                ptrs.append((entries[i][0], sum(len(p) for p in parts), len(ser), 0))
                parts.append(ser)
            root, leaf_blob, leaf_size = _pm_write_dir(ptrs), b"".join(parts), leaf_size * 2

        # Put the new file together: header, table of contents, description, tiles.
        meta = json.loads(gzip.decompress(fetch(meta_off, meta_len)))
        meta["description"] = (f"Extract of {url} for the High Tide Atlas ({group}), "
                               f"zoom 0-{max_z}, made {time.strftime('%Y-%m-%d')}")
        meta_blob = gzip.compress(json.dumps(meta).encode("utf-8"), mtime=0)
        o_meta = 127 + len(root)
        o_leaf = o_meta + len(meta_blob)
        o_data = o_leaf + len(leaf_blob)
        e7 = lambda v: int(round(v * 1e7))  # noqa: E731
        header = struct.pack(
            "<7sB11QBBBBBBiiiiBii", b"PMTiles", 3,
            127, len(root), o_meta, len(meta_blob), o_leaf, len(leaf_blob), o_data, pos,
            len(tiles), len(entries), len(unique),
            clustered, 2, tile_comp, tile_type, 0, max_z,
            e7(wide[0]), e7(wide[1]), e7(wide[2]), e7(wide[3]),
            int(atlas["zoom"]["min"]), e7((lo0 + lo1) / 2), e7((la0 + la1) / 2))
        tmp = out.with_suffix(".part")
        with open(tmp, "wb") as f:
            f.write(header + root + meta_blob + leaf_blob)
            body.seek(0)
            shutil.copyfileobj(body, f, 16 * 2**20)
        tmp.replace(out)
    print(f"basemap -> {out} ({out.stat().st_size / 1e6:,.0f} MB, "
          f"{(time.time() - t0) / 60:.1f} min)", flush=True)
    return out
