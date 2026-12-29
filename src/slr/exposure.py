"""Who and what is affected: inhabitants and critical facilities (hospitals, substations, ...).

For each point (a facility, a home), this file reads what the flood model calculated there.
There are always two cases:

- "hold": the defences hold. Only new flooding counts.
- "fail": all defences fail. The land behind them floods as well.
"""

from __future__ import annotations

from pathlib import Path


def population_raster(refresh: bool = False) -> Path:
    """The census 2022 as a grid: inhabitants per cell of 100 x 100 m.

    It is created once from the published table. Cells with 0 are empty or have fewer than
    three inhabitants, which are not published. The grid keeps the coordinate system of the
    census (EPSG:3035).
    """
    import zipfile

    import numpy as np
    import pandas as pd
    import rasterio
    from rasterio.transform import from_origin

    from slr import acquire
    from slr.config import ROOT, load

    cfg = load("prototype")["population"]
    dest = ROOT / cfg["raster"]
    if dest.exists() and not refresh:
        return dest
    cols, cell = cfg["columns"], float(cfg["cell_m"])
    with zipfile.ZipFile(acquire.acquire_population()) as z, z.open(cfg["member"]) as fh:
        df = pd.read_csv(fh, sep=";", encoding="latin-1",
                         usecols=[cols["x"], cols["y"], cols["value"]])
    x, y = df[cols["x"]].to_numpy(), df[cols["y"]].to_numpy()
    n = pd.to_numeric(df[cols["value"]], errors="coerce").fillna(0).to_numpy()
    left, top = x.min() - cell / 2, y.max() + cell / 2
    width = int(round((x.max() - x.min()) / cell)) + 1
    height = int(round((y.max() - y.min()) / cell)) + 1
    grid = np.zeros((height, width), dtype="uint16")
    grid[np.round((top - cell / 2 - y) / cell).astype(int),
         np.round((x - left - cell / 2) / cell).astype(int)] = np.clip(n, 0, 65535)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        dest, "w", driver="GTiff", height=height, width=width, count=1, dtype="uint16",
        crs=cfg["crs"], transform=from_origin(left, top, cell, cell), nodata=None,
        compress="deflate", tiled=True,
    ) as ds:
        ds.write(grid, 1)
        ds.descriptions = ("inhabitants per cell, Zensus 2022",)
    return dest


def population_on_grid(transform, shape):
    """Inhabitants per model cell (e.g. 10 x 10 m), in EPSG:25832.

    The people of a census cell are spread evenly over it. A 10 m cell therefore gets one
    hundredth of them. The centre of the model cell decides to which census cell it belongs.
    """
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    from slr.config import analysis_crs

    with rasterio.open(population_raster()) as ds:
        # inhabitants per square metre
        density = ds.read(1).astype("float32") / float(ds.transform.a * -ds.transform.e)
        src_t, src_crs = ds.transform, ds.crs
    out = np.zeros(shape, dtype="float32")
    reproject(density, out, src_transform=src_t, src_crs=src_crs, dst_transform=transform,
              dst_crs=analysis_crs(), resampling=Resampling.nearest,
              src_nodata=None, dst_nodata=None, init_dest_nodata=False)
    return out * float(transform.a * -transform.e)


# --------------------------------------------------------- reading the model results at points


def compartments(group: str = "northern_germany") -> list[tuple[str, tuple]]:
    """All compartments of a group that are already calculated, with their outline (bounds)."""
    from slr.config import ROOT, load

    cfg = load("prototype")
    out = []
    for region in cfg["groups"][group]["regions"]:
        gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
        if (gdir / "_masks.tif").exists():
            out.append((region, tuple(cfg["regions"][region]["bounds"])))
    return out


def owner(x, y, comps):
    """To which compartment does each point belong? Returns its number, or -1 if there is none.

    The compartments overlap. A point belongs to the one in which it lies farthest away from
    the edge. This way every point is counted exactly once.
    """
    import numpy as np

    x, y = np.asarray(x, dtype="float64"), np.asarray(y, dtype="float64")
    if not comps:
        return np.full(x.shape, -1)
    # Distance to the closest edge of each compartment. Negative = outside.
    score = np.stack([np.minimum.reduce([x - b[0], b[2] - x, y - b[1], b[3] - y])
                      for _r, b in comps])
    best = score.argmax(axis=0)
    return np.where(score.max(axis=0) > 0, best, -1)


def _read_cells(path, rows, cols, band: int = 1, block: int = 512):
    """Read single cells of a large raster file. Only the parts that are needed are loaded."""
    import numpy as np
    import rasterio
    from rasterio.windows import Window

    rows, cols = np.asarray(rows), np.asarray(cols)
    with rasterio.open(path) as ds:
        out = np.empty(rows.size, dtype=ds.dtypes[band - 1])
        key = (rows // block) * (ds.width // block + 1) + cols // block
        order = np.argsort(key, kind="stable")
        cuts = np.flatnonzero(np.diff(key[order])) + 1
        for idx in np.split(order, cuts):
            if not idx.size:
                continue
            r0, c0 = rows[idx[0]] // block * block, cols[idx[0]] // block * block
            win = Window(c0, r0, min(block, ds.width - c0), min(block, ds.height - r0))
            a = ds.read(band, window=win)
            out[idx] = a[rows[idx] - r0, cols[idx] - c0]
    return out


class LayerSampler:
    """Reads the model results of one compartment at a list of points (EPSG:25832).

    It uses the same files, gauges and water levels as the flood model, so every point gets
    exactly the value that the model calculated there.
    """

    def __init__(self, region: str, x, y):
        """Find the cell of every point and load ground height and tide gauges."""
        import numpy as np
        import rasterio

        from slr import prototype
        from slr.config import ROOT, load

        cfg = load("prototype")
        self.cfg, self.region = cfg, region
        reg = cfg["regions"][region]
        self.gdir = ROOT / cfg["web"]["out_dir"].format(region=region) / "geotiff"
        with rasterio.open(self.gdir / "present__closed_depth.tif") as ds:
            self.transform, self.shape = ds.transform, ds.shape
        t = self.transform
        cols = np.floor((np.asarray(x) - t.c) / t.a).astype(np.int64)
        rows = np.floor((t.f - np.asarray(y)) / -t.e).astype(np.int64)
        self.inside = (rows >= 0) & (rows < self.shape[0]) & (cols >= 0) & (cols < self.shape[1])
        self.rows, self.cols = rows[self.inside], cols[self.inside]
        sources = reg.get("sources") or next(
            g["sources"] for g in cfg["groups"].values() if region in g["regions"])
        mosaic = (ROOT / "data" / "interim" / "prototype"
                  / f"{region}_{'-'.join(sources)}_{int(t.a)}m_mosaic.tif")
        self.ground = _read_cells(mosaic, self.rows, self.cols, band=2)  # mean height, m NHN
        sea = reg.get("sea", "north_sea")
        self.gauges = prototype._gauges(tuple(reg["bounds"]),
                                        cfg["sea_surface"]["gauge_margin_m"], sea)
        self.xy = np.column_stack([self.gauges.geometry.x, self.gauges.geometry.y])
        self.scen = {s["id"]: s for s in cfg["scenarios"]}

    def level(self, lay: dict):
        """The water level of a scenario at the points, in m NHN."""
        import numpy as np

        from slr import sealevel

        sc = self.scen[lay["scenario"]]
        base = self.gauges["base_level_m"].to_numpy()
        rise = np.zeros(len(base))
        if "ar6" in sc:
            rise = sealevel.rise_at_gauges(
                self.gauges, sc["ar6"]["scenario"], lay["year"], quantile=lay["quantile"],
                confidence=sc["ar6"]["confidence"])["rise_m"].to_numpy()
        s = self.cfg["sea_surface"]
        return sealevel.idw_at(self.xy, base + rise, self.transform, self.shape,
                               s["idw_power"], s["coarse_res_m"], self.rows, self.cols)

    def layer(self, lay: dict) -> dict:
        """Water depth at the points in metres (NaN = dry), for both cases.

        "hold" = new flooding only, "fail" = also the land behind the defences,
        "behind" = whether the point lies behind defences (True/False).
        """
        import numpy as np

        lid = lay["id"]
        new = _read_cells(self.gdir / f"{lid}_depth.tif", self.rows, self.cols)
        iso = _read_cells(self.gdir / f"{lid}_isolated.tif", self.rows, self.cols) > 0
        fail = new.astype("float64")
            # Behind the defences the depth is the water level minus the ground.
        if iso.any():
            behind = np.maximum(self.level(lay) - self.ground, 0.0)
            fail[iso] = behind[iso]
        return {"hold": new.astype("float64"), "fail": fail, "behind": iso}


def closed_layers(region: str) -> list[dict]:
    """All results of a compartment with closed locks, starting with today."""
    import json

    from slr.config import ROOT, load

    cfg = load("prototype")
    mf = ROOT / cfg["web"]["out_dir"].format(region=region) / "web" / "manifest.json"
    layers = json.loads(mf.read_text(encoding="utf-8"))["layers"]
    # Three variants: Closed, Barriers shut and Dikes removed.
    return [lay for lay in layers if lay["variant"] in ("closed", "barriers_closed", "no_dikes")]


def sample_points(group: str, x, y, progress: str = "") -> tuple[list[dict], dict]:
    """Read the results of all scenarios at a list of points.

    Each point is read from the compartment it belongs to (see ``owner``). Points outside all
    compartments stay dry, because nothing was modelled there.

    Returns the list of layers and, for each layer, the values "hold", "fail" and "behind".
    """
    import numpy as np

    comps = compartments(group)
    own = owner(x, y, comps)
    layers = closed_layers(comps[0][0])
    n = len(np.asarray(x))
    out = {lay["id"]: {"hold": np.full(n, np.nan), "fail": np.full(n, np.nan),
                       "behind": np.zeros(n, dtype=bool)} for lay in layers}
    for k, (region, _b) in enumerate(comps):
        sel = np.flatnonzero(own == k)
        if not sel.size:
            continue
        s = LayerSampler(region, np.asarray(x)[sel], np.asarray(y)[sel])
        idx = sel[s.inside]
        for lay in closed_layers(region):
            v = s.layer(lay)
            o = out.setdefault(lay["id"], {"hold": np.full(n, np.nan),
                                           "fail": np.full(n, np.nan),
                                           "behind": np.zeros(n, dtype=bool)})
            o["hold"][idx], o["fail"][idx], o["behind"][idx] = v["hold"], v["fail"], v["behind"]
        if progress:
            print(f"    {progress} [{k + 1}/{len(comps)}] {region}: {idx.size} points", flush=True)
    return layers, out


# ------------------------------------------------------------------------------ facilities


def _osm_shape(el: dict):
    """Turn an OpenStreetMap object into a point, a line or an area. None if it has no shape."""
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import polygonize, unary_union

    if el["type"] == "node":
        return Point(el["lon"], el["lat"])
    if el["type"] == "way":
        pts = [(p["lon"], p["lat"]) for p in el.get("geometry", []) if p]
        if len(pts) >= 4 and pts[0] == pts[-1]:
            return Polygon(pts)
        return LineString(pts) if len(pts) >= 2 else None
    lines = [LineString([(p["lon"], p["lat"]) for p in m["geometry"] if p])
             for m in el.get("members", [])
             if m.get("type") == "way" and m.get("role") != "inner"
             and len([p for p in (m.get("geometry") or []) if p]) >= 2]
    poly = unary_union(list(polygonize(lines)))
    if not poly.is_empty:
        return poly
    pts = [Point(m["lon"], m["lat"]) for m in el.get("members", []) if m.get("type") == "node"]
    return unary_union(lines + pts) if lines or pts else None


def _matches(tags: dict, rule: dict) -> bool:
    """Does an OpenStreetMap object fit a rule from the settings, e.g. amenity = hospital?"""
    for k, v in rule.items():
        # Substations only count from a certain voltage. An object can have several voltages.
        if k == "voltage_min":
            volts = [float(p) for p in str(tags.get("voltage", "")).split(";")
                     if p.strip().replace(".", "", 1).isdigit()]
            if not volts or max(volts) < float(v):
                return False
        elif isinstance(v, list):
            if tags.get(k) not in v:
                return False
        elif tags.get(k) != v:
            return False
    return True


def facilities(group: str = "northern_germany"):
    """All critical facilities as points (EPSG:25832).

    A facility is a point in OpenStreetMap or an outline. For an outline, a point inside it is
    used. Many facilities are mapped more than once, so duplicates are removed:

    1. a point or a building inside the outline of the same kind of facility
    2. facilities of the same kind and the same name closer than ``dedupe_m`` (250 m)

    Returns a table: OpenStreetMap number, kind, group, name, area in m2 and the point.
    """
    import json

    import geopandas as gpd

    from slr import acquire
    from slr.config import analysis_crs, load

    cfg = load("prototype")["infrastructure"]
    doc = json.loads(acquire.acquire_facilities(group).read_text(encoding="utf-8"))
    rows = []
    for el in doc.get("elements", []):
        tags = el.get("tags", {})
        cls = next((c for c, rule in cfg["classes"].items()
                    if any(_matches(tags, m) for m in rule["match"])), None)
        geom = _osm_shape(el) if cls else None
        if geom is None or geom.is_empty:
            continue
        rows.append({"osm": f"{el['type']}/{el['id']}", "cls": cls,
                     "group": cfg["classes"][cls]["group"], "name": tags.get("name", ""),
                     "geometry": geom})
    gdf = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326").to_crs(analysis_crs())
    # Repairs outlines that cross themselves.
    gdf["geometry"] = gdf.geometry.buffer(0).where(gdf.geometry.area > 0, gdf.geometry)
    area = gdf.geometry.area
    gdf["footprint_m2"] = area.round(0)
    # Duplicates, rule 1: inside a larger outline of the same kind.
    outline = gdf[area > 0][["cls", "footprint_m2", "geometry"]]
    hit = gpd.sjoin(gdf, outline, predicate="within")
    hit = hit[(hit["cls_left"] == hit["cls_right"]) & (hit.index != hit["index_right"])
              & (hit["footprint_m2_left"] < hit["footprint_m2_right"])]
    gdf = gdf.drop(index=hit.index.unique())
    # Duplicates, rule 2: same name and close together. The largest one is kept.
    gdf = gdf.sort_values("footprint_m2", ascending=False)
    pts = gdf.geometry.representative_point()
    keep, near = [], float(cfg["dedupe_m"])
    for (_cls, name), grp in gdf.groupby(["cls", "name"], sort=False):
        if not name:
            keep += list(grp.index)
            continue
        kept = []
        for i in grp.index:  # the largest comes first
            if all(pts[i].distance(pts[j]) > near for j in kept):
                kept.append(i)
        keep += kept
    gdf = gdf.loc[sorted(keep)]
    gdf["geometry"] = gdf.geometry.representative_point()
    return gdf.reset_index(drop=True)


def facility_status(group: str = "northern_germany") -> Path:
    """Is each facility flooded? For all scenarios and both cases (defences hold / fail).

    Writes three files to outputs/infrastructure/:

    - facilities.gpkg: the facilities
    - status.csv: water depth at every facility in every layer
    - summary.csv: number of affected facilities per kind and layer

    A facility is out of service as soon as there is water at its point
    (``failure_depth_m`` = 0).
    """
    import numpy as np
    import pandas as pd

    from slr.config import ROOT, load

    cfg = load("prototype")["infrastructure"]
    out = ROOT / cfg["out_dir"].format(group=group)
    out.mkdir(parents=True, exist_ok=True)
    fac = facilities(group)
    comps = compartments(group)
    fac["region"] = [comps[k][0] if k >= 0 else "" for k in
                     owner(fac.geometry.x, fac.geometry.y, comps)]
    print(f"    {len(fac)} facilities: " + ", ".join(
        f"{c} {n}" for c, n in fac["cls"].value_counts().items()), flush=True)
    layers, res = sample_points(group, fac.geometry.x.to_numpy(), fac.geometry.y.to_numpy(),
                                progress="facilities")
    thr = float(cfg["failure_depth_m"])
    status, summary = [], []
    inside = fac["region"] != ""
    for lay in layers:
        r = res[lay["id"]]
        hold_out = np.nan_to_num(r["hold"], nan=-1) > thr
        fail_out = np.nan_to_num(r["fail"], nan=-1) > thr
        status.append(pd.DataFrame({
            "osm": fac["osm"], "layer": lay["id"],
            "depth_hold_m": np.round(r["hold"], 2), "depth_fail_m": np.round(r["fail"], 2),
            "behind_defences": r["behind"]}))
        for cls in cfg["classes"]:
            m = (fac["cls"] == cls).to_numpy() & inside.to_numpy()
            summary.append({
                "layer": lay["id"], "scenario": lay["scenario"], "year": lay.get("year"),
                "quantile": lay.get("quantile"), "cls": cls,
                "group": cfg["classes"][cls]["group"], "n": int(m.sum()),
                "out_hold": int((hold_out & m).sum()),
                "behind": int((r["behind"] & m).sum()),
                "out_fail": int((fail_out & m).sum())})
    fac.to_file(out / "facilities.gpkg", driver="GPKG")
    pd.concat(status).to_csv(out / "status.csv", index=False)
    pd.DataFrame(summary).to_csv(out / "summary.csv", index=False)
    write_doc(group)
    return out


# ------------------------------------------------------------ results page in docs/

# Layers shown on the page: today and the four main scenarios.
DOC_LAYERS = ["present__closed", "ssp245_2100_q50__closed", "ssp585_2100_q50__closed",
              "ssp585_2150_q50__closed", "ssp585_low_2150_q50__closed"]


def write_doc(group: str = "northern_germany") -> Path:
    """Write the results page docs/exposure-<group>.md: facilities and road access.

    All numbers are read from the result files. Nothing is typed in by hand.
    """
    import time

    import geopandas as gpd
    import pandas as pd

    from slr.config import ROOT, load

    cfg = load("prototype")
    i_cfg, n_cfg = cfg["infrastructure"], cfg["network"]
    names = {s["id"]: s["label"] for s in cfg["scenarios"]}
    fdir = ROOT / i_cfg["out_dir"].format(group=group)
    ndir = ROOT / n_cfg["out_dir"].format(group=group)
    thr = load("scenarios")["road_impassability_depth_m"]

    # Readable name of a layer, e.g. "SSP2-4.5 2100".
    def label(lid):
        s = lid.replace("__closed", "").split("_")
        if s[0] == "present":
            return "Today"
        scen = "ssp585_low" if lid.startswith("ssp585_low") else s[0]
        year = lid.replace("__closed", "").split("_")[-2]
        return f"{names.get(scen, scen)} {year}"

    lines = [
        f"# Exposure — {cfg['groups'][group]['label']}",
        "",
        f"*Generated by `python -m slr.cli infrastructure` and `network` on "
        f"{time.strftime('%Y-%m-%d %H:%M')}. Do not edit by hand; re-run instead.*",
        "",
        "Critical facilities and road access in the 10 m model, structures closed, medians. "
        "Two cases: **defences hold** (only new flooding counts) and "
        "**defences fail** (land behind defences also floods, to the scenario's water level; an "
        "upper bound, as if every defence failed at once). Counts cover the compartments; "
        "facilities just inland count as destinations but are never flooded.",
        "",
    ]
    if (fdir / "summary.csv").exists():
        s = pd.read_csv(fdir / "summary.csv")
        s = s[s["layer"].isin(DOC_LAYERS)]
        lines += [
            "## 1. Critical facilities",
            "",
            "Out of service: water at the facility's site "
            f"(more than {i_cfg['failure_depth_m']} m). Per layer: out of service with the "
            "defences holding / if they fail. *Today* shows the facilities that lie below "
            "today's water level behind defences.",
            "",
            "| Facility | In the area | " + " | ".join(label(x) for x in DOC_LAYERS) + " |",
            "|---|---:|" + "---:|" * len(DOC_LAYERS),
        ]
        for cls in i_cfg["classes"]:
            c = s[s["cls"] == cls].set_index("layer")
            if c.empty:
                continue
            cells = [str(int(c.loc[x, "behind"])) if x == "present__closed"
                     else f"{int(c.loc[x, 'out_hold'])} / {int(c.loc[x, 'out_fail'])}"
                     for x in DOC_LAYERS]
            lines.append(f"| {cls.replace('_', ' ')} | {int(c['n'].iloc[0]):,} | "
                         + " | ".join(cells) + " |")
        fac = gpd.read_file(fdir / "facilities.gpkg")
        st = pd.read_csv(fdir / "status.csv")
        # Second table: facilities per depth class.
        import numpy as np

        from slr import flood

        dc = load("scenarios")["flood_depth_classes"]
        inside = set(fac.loc[fac["region"] != "", "osm"])
        lines += ["", "Facilities under water if the defences fail, by the water depth at the "
                  "site (with the defences holding see the "
                  "first number per layer above):", "",
                  "| Layer | " + " | ".join(dc["labels"]) + " |",
                  "|---|" + "---:|" * (len(dc["breaks_m"]) + 1)]
        for lid in DOC_LAYERS:
            v = st[(st["layer"] == lid) & st["osm"].isin(inside)]["depth_fail_m"].to_numpy()
            cls = flood.classify(np.where(v > float(i_cfg["failure_depth_m"]), v, np.nan),
                                 dc["breaks_m"])
            lines.append(f"| {label(lid)} | " + " | ".join(
                f"{int((cls == k).sum()):,}" for k in range(1, len(dc["breaks_m"]) + 2)) + " |")
        hosp = st[(st["layer"] == "present__closed") & st["behind_defences"]].merge(
            fac[fac["cls"] == "hospital"][["osm", "name", "region"]], on="osm")
        if len(hosp):
            lines += [
                "",
                "Hospitals below today's water level behind defences, with the water depth at "
                "the site if the defences failed today:",
                "",
                "| Hospital | Compartment | Depth if defences fail (m) |",
                "|---|---|---:|",
            ]
            for _i, h in hosp.sort_values("depth_fail_m", ascending=False).iterrows():
                lines.append(f"| {h['name'] or '(no name in OSM)'} | {h['region']} | "
                             f"{h['depth_fail_m']:.2f} |")
    else:
        lines += ["## 1. Critical facilities", "",
                  "Not run yet: `python -m slr.cli infrastructure`."]
    lines += [""]
    if (ndir / "access.csv").exists():
        a = pd.read_csv(ndir / "access.csv")
        a = a[a["layer"].isin(DOC_LAYERS)]
        lines += [
            "## 2. Road access to services",
            "",
            f"A road is impassable where the water on it reaches {thr:.2f} m (Pregnolato et al. "
            "2017); bridges and tunnels never. Travel time from every inhabited 100 m census "
            "cell to the nearest service that is still running. *Cut off*: home dry, the "
            "service reached today, none reachable now. *Delayed*: home dry, more than "
            f"{n_cfg['delay_report_min']} minutes longer. *Homes flooded*: inhabitants of "
            "census cells whose centre is under water (the results page spreads them over the "
            "cell instead, so its figures differ slightly). People per layer: defences hold / "
            "fail.",
            "",
        ]
        for svc in n_cfg["services"]:
            v = a[a["service"] == svc]
            lines += [
                f"**{svc.replace('_', ' ').capitalize()}** "
                f"({', '.join(n_cfg['services'][svc]).replace('_', ' ')})",
                "",
                "| Layer | Roads cut | Services down | Homes flooded | Cut off | Delayed |",
                "|---|---:|---:|---:|---:|---:|",
            ]
            for lid in DOC_LAYERS:
                h = v[(v["layer"] == lid) & (v["case"] == "hold")]
                f = v[(v["layer"] == lid) & (v["case"] == "fail")]
                if h.empty or f.empty:
                    continue
                h, f = h.iloc[0], f.iloc[0]
                lines.append(
                    f"| {label(lid)} | {h['roads_cut']:,} / {f['roads_cut']:,} | "
                    f"{h['services_down']} / {f['services_down']} | "
                    f"{h['people_home_flooded']:,} / {f['people_home_flooded']:,} | "
                    f"{h['people_cut_off']:,} / {f['people_cut_off']:,} | "
                    f"{h['people_delayed']:,} / {f['people_delayed']:,} |")
            lines.append("")
        first = a.iloc[0]
        lines += [
            f"Homes: {first['people']:,} inhabitants in the compartments' rectangles, including "
            "dry land beyond the terrain coverage whose roads cross the modelled area (the "
            "results page counts only land with terrain). "
            f"{first['people_reached_today']:,} of them reach a hospital by road today; the "
            "rest live on islands without a road link (ferries are not modelled) or more than "
            f"{n_cfg['snap_max_m']} m from a road.",
        ]
    else:
        lines += ["## 2. Road access to services", "",
                  "Not run yet: `python -m slr.cli network`."]
    doc = ROOT / "docs" / f"exposure-{group}.md"
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc
