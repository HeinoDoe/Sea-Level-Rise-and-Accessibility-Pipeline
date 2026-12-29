"""Can people still reach a hospital or a fire station by road?

Three steps. Each one writes a file that the next one reads:

1. ``extract_roads``: take all roads for cars from OpenStreetMap.
2. ``build_graph``: turn them into a network of points and connections with travel times. Then
   find the roads that are flooded in each scenario. A road is cut if the water on it is
   0.30 m deep or more. Bridges and tunnels are never cut.
3. ``accessibility``: calculate the time from every home to the nearest hospital and to the
   nearest fire or ambulance station, today and in each scenario. A home is "cut off" if it
   stays dry but no road leads to an open service any more.

    python -m slr.cli network --step roads    (or graph, access, all)
"""

from __future__ import annotations

from pathlib import Path


def _cfg() -> dict:
    """The settings ``network`` from config/prototype.yml."""
    from slr.config import load

    return load("prototype")["network"]


def _extent(group: str) -> tuple:
    """The area for the roads: all compartments plus 30 km, because hospitals can lie inland."""
    from slr import exposure

    b = [bounds for _r, bounds in exposure.compartments(group)]
    m = float(_cfg()["margin_m"])
    return (min(x[0] for x in b) - m, min(x[1] for x in b) - m,
            max(x[2] for x in b) + m, max(x[3] for x in b) + m)


def _out(group: str) -> Path:
    """Folder for the results. It is created if it does not exist."""
    from slr.config import ROOT

    out = ROOT / _cfg()["out_dir"].format(group=group)
    out.mkdir(parents=True, exist_ok=True)
    return out


# ------------------------------------------------------------------------------ 1. roads


def extract_roads(group: str = "northern_germany") -> Path:
    """Step 1: take the roads for cars from the OpenStreetMap files and save them (EPSG:25832).

    A road at a state border is part of two files and is kept only once.
    """
    import geopandas as gpd
    import pandas as pd
    import pyogrio
    from shapely.geometry import box

    from slr import acquire
    from slr.config import ROOT, analysis_crs

    cfg = _cfg()
    pyogrio.set_gdal_config_options({"OSM_CONFIG_FILE": str(ROOT / "config" / "osmconf.ini"),
                                     "OSM_USE_CUSTOM_INDEXING": "YES"})
    bbox = tuple(gpd.GeoSeries([box(*_extent(group))], crs=analysis_crs())
                 .to_crs("EPSG:4326").total_bounds)
    classes = ",".join(f"'{c}'" for c in cfg["highway_classes"])
    parts = []
    for pbf in acquire.acquire_osm_extracts():
        df = pyogrio.read_dataframe(
            pbf, layer="lines", bbox=bbox, where=f"highway IN ({classes})",
            columns=["osm_id", "name", "highway", "bridge", "tunnel", "maxspeed", "oneway",
                     "access", "service"])
        print(f"    {pbf.name}: {len(df):,} road ways", flush=True)
        parts.append(df)
    roads = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs="EPSG:4326")
    roads = roads.drop_duplicates("osm_id")
    # Lanes inside car parks and drive-throughs are not needed.
    roads = roads[~roads["service"].isin(["parking_aisle", "drive-through"])]
    roads = roads.to_crs(analysis_crs()).explode(index_parts=False).reset_index(drop=True)
    dest = ROOT / cfg["roads"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    roads.to_file(dest, layer="roads", driver="GPKG")
    print(f"    {len(roads):,} road ways, {roads.length.sum() / 1000:,.0f} km -> {dest}",
          flush=True)
    return dest


# ------------------------------------------------------------------------------ 2. graph


def _speed_kmh(maxspeed, highway, defaults: dict, implicit: dict | None = None):
    """Speed of each road in km/h.

    First choice: the number in the OpenStreetMap tag ``maxspeed``. Second: a value without a
    number, such as "none" or "DE:urban". Third: a default for the kind of road.
    """
    import numpy as np
    import pandas as pd

    tag = maxspeed.fillna("").str.strip()
    num = pd.to_numeric(tag.str.extract(r"(\d+)")[0], errors="coerce")
    base = highway.map(defaults).astype("float64")
    if implicit:
        base = tag.map({str(k): float(v) for k, v in implicit.items()}).fillna(base)
    v = num.where((num >= 5) & (num <= 130), base).fillna(base)
    return np.clip(v.to_numpy(dtype="float64"), 5, 130)


def _segments(roads):
    """Split all roads into short straight pieces between two points.

    Returns the points (nodes), the start and end point of each piece (``u``, ``v``) and the
    road it belongs to. Two roads are connected where they share a point. Points closer than
    1 cm count as the same point.
    """
    import numpy as np
    import shapely

    coords, idx = shapely.get_coordinates(roads.geometry.values, return_index=True)
    same = idx[:-1] == idx[1:]
    cm = np.round(coords * 100).astype(np.int64)
    key = cm[:, 0] * 1_000_000_000 + cm[:, 1]
    _ukey, first_at, inv = np.unique(key, return_index=True, return_inverse=True)
    nodes = coords[first_at]
    u, v, road = inv[:-1][same], inv[1:][same], idx[:-1][same]
    keep = u != v
    return nodes, u[keep], v[keep], road[keep]


def build_graph(group: str = "northern_germany") -> Path:
    """Step 2: build the road network and find the flooded roads of each layer.

    Writes two files: graph.npz with the network (points, pieces, length, travel time), and
    blocked.npz with the roads that are cut in each layer, for defences that hold and fail.
    """
    import time

    import geopandas as gpd
    import numpy as np

    from slr import exposure
    from slr.config import ROOT, load

    cfg = _cfg()
    t0 = time.time()
    roads = gpd.read_file(ROOT / cfg["roads"], layer="roads")
    nodes, u, v, road = _segments(roads)
    a, b = nodes[u], nodes[v]
    length = np.hypot(*(b - a).T)
    speed = _speed_kmh(roads["maxspeed"], roads["highway"], cfg["speeds_kmh"],
                       cfg.get("implicit_speeds_kmh"))[road]
    time_s = length / (speed / 3.6)
    bridge = (~roads["bridge"].fillna("no").isin(["no"])).to_numpy()[road]
    # In a tunnel, the terrain above it says nothing about the road, so tunnels are never cut.
    tunnel = (~roads["tunnel"].fillna("no").isin(["no", "building_passage"])).to_numpy()[road]
    motor = roads["highway"].isin(["motorway", "motorway_link", "trunk", "trunk_link"]) \
        .to_numpy()[road]
    # If two pieces connect the same two points, keep only the faster one.
    lo, hi = np.minimum(u, v), np.maximum(u, v)
    order = np.lexsort((time_s, hi, lo))
    first = np.ones(order.size, dtype=bool)
    first[1:] = (lo[order][1:] != lo[order][:-1]) | (hi[order][1:] != hi[order][:-1])
    e = order[first]
    u, v, length, time_s = lo[e], hi[e], length[e], time_s[e]
    bridge, tunnel, motor = bridge[e], tunnel[e], motor[e]
    print(f"    graph: {nodes.shape[0]:,} nodes, {u.size:,} edges, "
          f"{length.sum() / 1000:,.0f} km, {bridge.sum():,} bridge and {tunnel.sum():,} tunnel "
          "segments", flush=True)
    out = _out(group)
    np.savez_compressed(out / "graph.npz", nodes=nodes, u=u, v=v, length=length.astype("float32"),
                        time_s=time_s.astype("float32"), bridge=bridge, tunnel=tunnel,
                        motor=motor)

    # Read the water depth every 10 m along each road (not on bridges and in tunnels).
    step = float(cfg["sample_step_m"])
    seg = np.flatnonzero(~bridge & ~tunnel)
    n = np.maximum(1, np.ceil(length[seg] / step)).astype(np.int64)
    which = np.repeat(seg, n)
    start = np.repeat(np.cumsum(n) - n, n)
    frac = (np.arange(which.size) - start + 0.5) / np.repeat(n, n)
    pa, pb = nodes[u[which]], nodes[v[which]]
    px = pa[:, 0] + frac * (pb[:, 0] - pa[:, 0])
    py = pa[:, 1] + frac * (pb[:, 1] - pa[:, 1])
    del pa, pb, frac, start
    thr = float(load("scenarios")["road_impassability_depth_m"])
    comps = exposure.compartments(group)
    own = exposure.owner(px, py, comps)
    print(f"    {which.size:,} depth samples, {int((own >= 0).sum()):,} inside the compartments",
          flush=True)
    blocked: dict[str, list] = {}
    # One compartment after the other: read the depth, then note the roads that are cut.
    for k, (region, _b) in enumerate(comps):
        sel = np.flatnonzero(own == k)
        if not sel.size:
            continue
        s = exposure.LayerSampler(region, px[sel], py[sel])
        edges = which[sel[s.inside]]
        for lay in exposure.closed_layers(region):
            r = s.layer(lay)
            for case in ("hold", "fail"):
                cut = np.unique(edges[np.nan_to_num(r[case], nan=-1.0) >= thr])
                blocked.setdefault(f"{lay['id']}|{case}", []).append(cut)
        print(f"    [{k + 1}/{len(comps)}] {region}: {sel.size:,} samples", flush=True)
    np.savez_compressed(out / "blocked.npz", **{
        k: np.unique(np.concatenate(v)) if v else np.zeros(0, dtype=np.int64)
        for k, v in blocked.items()})
    print(f"    done in {(time.time() - t0) / 60:.1f} min", flush=True)
    return out


# ------------------------------------------------------------------------------ 3. access


def _cells(group: str):
    """All homes: census cells with inhabitants whose centre lies in a compartment.

    Returns x, y (EPSG:25832), the number of people and the compartment of each cell.
    """
    import numpy as np
    import rasterio
    from pyproj import Transformer

    from slr import exposure
    from slr.config import analysis_crs

    with rasterio.open(exposure.population_raster()) as ds:
        a = ds.read(1)
        t, crs = ds.transform, ds.crs
    r, c = np.nonzero(a)
    x3035, y3035 = t.c + (c + 0.5) * t.a, t.f + (r + 0.5) * t.e
    x, y = Transformer.from_crs(crs, analysis_crs(), always_xy=True).transform(x3035, y3035)
    x, y = np.asarray(x), np.asarray(y)
    comps = exposure.compartments(group)
    own = exposure.owner(x, y, comps)
    m = own >= 0
    return x[m], y[m], a[r[m], c[m]].astype("int64"), own[m]


def accessibility(group: str = "northern_germany") -> Path:
    """Step 3: travel time from every home to the nearest open service, for each layer.

    Each home gets one of these results per service, layer and case:

    - flooded: the centre of its census cell is under water
    - cut off: dry, the service can be reached today, but not in the scenario
    - delayed: dry, but the trip takes more than 10 minutes longer than today
    - unaffected: everything else

    Writes access.csv (number of people per result) and cells.npz (the result of every home).
    """
    import time

    import geopandas as gpd
    import numpy as np
    import pandas as pd
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    from scipy.spatial import cKDTree

    from slr import exposure
    from slr.config import ROOT, load

    cfg = _cfg()
    t0 = time.time()
    out = _out(group)
    g = np.load(out / "graph.npz")
    nodes, u, v, w = g["nodes"], g["u"], g["v"], g["time_s"].astype("float64")
    # Very short pieces would get a travel time of zero and be lost, so 1 ms is the minimum.
    w = np.maximum(w, 1e-3)
    blocked = np.load(out / "blocked.npz")
    nn = nodes.shape[0]
    # Homes and services are linked to the nearest normal street, not to a driveway, a quay or
    # a motorway. Otherwise a home would count as cut off when only its driveway is flooded. For
    # the trips themselves, all roads are used.
    roads = gpd.read_file(ROOT / cfg["roads"], layer="roads", columns=["highway"])
    rnodes, ru, rv, rroad = _segments(roads)
    if rnodes.shape != nodes.shape:
        raise RuntimeError("roads.gpkg changed since graph.npz was built: run --step graph")
    street = roads["highway"].isin(cfg["link_classes"]).to_numpy()[rroad]
    local = np.zeros(nn, dtype=bool)  # points on normal streets
    local[ru[street]] = True
    local[rv[street]] = True
    del roads, rnodes, ru, rv, rroad, street
    tree = cKDTree(nodes[local])
    local_ids = np.flatnonzero(local)

    # Number of the nearest street point, or -1 if none is closer than ``limit`` metres.
    def snap(x, y, limit):
        d, i = tree.query(np.column_stack([x, y]), distance_upper_bound=limit)
        return np.where(np.isfinite(d), local_ids[np.minimum(i, local_ids.size - 1)], -1)

    # The network with only the roads in ``keep_edges``.
    def network(keep_edges):
        k = keep_edges
        return coo_matrix((w[k], (u[k], v[k])), shape=(nn, nn)).tocsr()

    def times(mat, sources):
        """Minutes from every point to the nearest service.

        The search (Dijkstra) starts at all services at once and spreads along the roads. So
        one search is enough for all homes. Roads can be used in both directions.
        """
        if not len(sources):
            return np.full(nn, np.inf)
        return dijkstra(mat, directed=False, indices=np.unique(sources), min_only=True) / 60.0

    # Link each home to the nearest street point.
    cx, cy, people, _own = _cells(group)
    cnode = snap(cx, cy, float(cfg["snap_max_m"]))
    linked = cnode >= 0
    print(f"    {people.sum():,} inhabitants in {people.size:,} cells, "
          f"{people[~linked].sum():,} more than {cfg['snap_max_m']} m from a road", flush=True)
    homes_layers, homes = exposure.sample_points(group, cx, cy)

    # Link each service to the nearest street point.
    i_cfg = load("prototype")["infrastructure"]
    fdir = ROOT / i_cfg["out_dir"].format(group=group)
    fac = gpd.read_file(fdir / "facilities.gpkg")
    status = pd.read_csv(fdir / "status.csv")
    thr_fac = float(i_cfg["failure_depth_m"])
    services = {}
    for svc, classes in cfg["services"].items():
        f = fac[fac["cls"].isin(classes)].copy()
        f["node"] = snap(f.geometry.x, f.geometry.y, 2 * float(cfg["snap_max_m"]))
        services[svc] = f[f["node"] >= 0]
        print(f"    {svc}: {len(services[svc])} facilities on the network", flush=True)

    # Travel times today: no road is cut and every service is open.
    all_edges = np.ones(u.size, dtype=bool)
    full = network(all_edges)
    today = {s: times(full, f["node"].to_numpy())[cnode] for s, f in services.items()}
    for s in today:
        today[s][~linked] = np.inf
    delay = float(cfg["delay_report_min"])
    rows, changed = [], {}
    for lay in homes_layers:
        lid = lay["id"]
        st = status[status["layer"] == lid].set_index("osm")
        for case in ("hold", "fail"):
            cut = blocked[f"{lid}|{case}"]
            # Take the flooded roads out of the network.
            keep = all_edges.copy()
            keep[cut] = False
            mat = network(keep) if cut.size else full
            depth = st[f"depth_{case}_m"]
            wet_home = np.nan_to_num(homes[lid][case], nan=-1.0) > 0
            for svc, f in services.items():
                # Services with water at their point are closed.
                down = np.nan_to_num(depth.reindex(f["osm"]).to_numpy(), nan=-1.0) > thr_fac
                if cut.size or down.any():
                    t1 = times(mat, f["node"].to_numpy()[~down])[cnode]
                    t1[~linked] = np.inf
                else:  # nothing has changed, so today's times are used
                    t1 = today[svc]
                t_0 = today[svc]
                reach0 = np.isfinite(t_0)
                # cut off: reached today, not reached any more, home is dry
                off = reach0 & ~np.isfinite(t1) & ~wet_home
                with np.errstate(invalid="ignore"):  # homes that never reach a service
                    extra = t1 - t_0
                # late = still reached, but more than 10 minutes later
                late = reach0 & np.isfinite(t1) & ~wet_home & (extra > delay)
                rows.append({
                    "layer": lid, "scenario": lay["scenario"], "year": lay.get("year"),
                    "quantile": lay.get("quantile"), "case": case, "service": svc,
                    "roads_cut": int(cut.size), "services_down": int(down.sum()),
                    "people": int(people.sum()), "people_reached_today": int(people[reach0].sum()),
                    "people_home_flooded": int(people[wet_home].sum()),
                    "people_cut_off": int(people[off].sum()),
                    "people_delayed": int(people[late].sum()),
                    "mean_delay_min": round(float(np.average(extra[late],
                                                             weights=people[late])), 1)
                    if late.any() else 0.0})
                changed[f"{lid}|{case}|{svc}|off"] = np.flatnonzero(off)
                changed[f"{lid}|{case}|{svc}|late"] = np.flatnonzero(late)
            print(f"    {lid} {case}: {cut.size:,} segments cut, " + ", ".join(
                f"{r['service']} {r['people_cut_off']:,} cut off" for r in rows[-len(services):]),
                flush=True)
    pd.DataFrame(rows).to_csv(out / "access.csv", index=False)
    np.savez_compressed(out / "cells.npz", x=cx, y=cy, people=people,
                        **{f"today|{s}": t.astype("float32") for s, t in today.items()}, **changed)
    print(f"    done in {(time.time() - t0) / 60:.1f} min -> {out}", flush=True)
    exposure.write_doc(group)
    return out


def run(group: str = "northern_germany", step: str = "all") -> None:
    """Run one step or all three: roads, graph, access."""
    if step in ("roads", "all"):
        extract_roads(group)
    if step in ("graph", "all"):
        build_graph(group)
    if step in ("access", "all"):
        accessibility(group)
