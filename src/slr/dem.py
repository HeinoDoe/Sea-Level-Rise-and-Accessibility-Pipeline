"""The terrain (DGM1): read the tiles, bring them into one format, reduce 1 m to 10 m.

The DGM1 is the official terrain model of the states with one height per square metre. All
five states use the same height system (DHHN2016, m NHN), so heights are never converted.

The states deliver different file formats, and Mecklenburg-Vorpommern uses another coordinate
system (EPSG:25833). This file brings everything to GeoTIFF in EPSG:25832. The download itself
is in ``acquire.py``.
"""

from __future__ import annotations

from pathlib import Path

# Value for cells without a height. Zero cannot be used, because 0 m is a real height here.
XYZ_NODATA = -9999.0


def read_xyz(path: Path) -> tuple:
    """Read a text tile: one line per cell with x, y and height.

    Slow but safe: lines that are not three numbers are skipped and counted. Schleswig-Holstein
    for example adds a small piece of a web page at the end of each file.

    Returns x, y and height (metres, in the coordinate system of the tile) and the number
    of skipped lines.
    """
    import numpy as np

    rows, rejected = [], 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) != 3:
                rejected += 1
                continue
            try:
                rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
            except ValueError:
                rejected += 1
    arr = np.asarray(rows, dtype=np.float64)
    x = arr[:, 0]
    # Some files put the UTM zone in front of the x coordinate (32466000 instead of 466000).
    # Without this correction the tile would lie 32,000 km too far east.
    if x.size and x.min() >= 1_000_000:
        zone = np.floor(x.min() / 1_000_000)
        x = x - zone * 1_000_000
        if not (100_000 <= x.min() and x.max() <= 900_000):
            raise ValueError(f"{path}: cannot resolve easting {arr[0, 0]} to a UTM easting")
    return x, arr[:, 1], arr[:, 2], rejected


def read_xyz_fast(path: Path) -> tuple:
    """Same result as ``read_xyz``, but about four times faster.

    Cuts off the web page at the end and skips a header line. If anything looks unusual,
    ``read_xyz`` is used instead.
    """
    import io

    import numpy as np
    import pandas as pd

    raw = Path(path).read_bytes()
    cut = raw.find(b"<")
    if cut >= 0:
        raw = raw[:cut]
    start = 0
    while start < len(raw) and raw[start:start + 1] not in b"0123456789-+.":
        nl = raw.find(b"\n", start)
        start = len(raw) if nl < 0 else nl + 1
    try:
        a = pd.read_csv(
            io.BytesIO(raw[start:]), sep=" ", header=None, names=["x", "y", "z"],
            dtype=np.float64, engine="c", skip_blank_lines=True,
        ).to_numpy()
    except (ValueError, pd.errors.ParserError):
        return read_xyz(path)
    if a.size == 0 or not np.isfinite(a).all():
        return read_xyz(path)
    x = a[:, 0]
    if x.min() >= 1_000_000:  # UTM zone in front of x, see read_xyz
        x = x - np.floor(x.min() / 1_000_000) * 1_000_000
    return x, a[:, 1], a[:, 2], 0


def xyz_to_cog(src: Path, dest: Path, crs: str, res: float = 1.0) -> Path:
    """Convert one text tile to a compressed GeoTIFF. No height is changed.

    A text file repeats the coordinates in every line. The GeoTIFF needs only about an eighth
    of the space.
    """
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    x, y, z, _rejected = read_xyz_fast(src)
    cols = int(round((x.max() - x.min()) / res)) + 1
    rows = int(round((y.max() - y.min()) / res)) + 1

    grid = np.full((rows, cols), XYZ_NODATA, dtype=np.float32)
    ci = np.round((x - x.min()) / res).astype(np.intp)
    ri = np.round((y.max() - y) / res).astype(np.intp)
    grid[ri, ci] = z

    dest.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        dest,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="float32",
        crs=crs,
        transform=from_origin(x.min() - res / 2, y.max() + res / 2, res, res),
        nodata=XYZ_NODATA,
        compress="lzw",
        predictor=3,
        tiled=True,
        blockxsize=512,
        blockysize=512,
    ) as ds:
        ds.write(grid, 1)
    return dest


def reproject_with_void_rule(src: Path, dest: Path, state: str) -> Path:
    """Move one tile to the coordinate system of the model (EPSG:25832, 1 m cells).

    Each new cell takes the height of the closest old cell. Heights are never averaged, so the
    top of a dike keeps its height. Mecklenburg-Vorpommern writes 0 where data is missing:
    large areas of exactly 0 are therefore marked as "no data" first.
    """
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin
    from rasterio.warp import reproject, transform_bounds
    from scipy import ndimage

    from slr.config import analysis_crs, load

    cfg = load("dem_sources")["states"][state]
    out_nodata = float(cfg["nodata_actual"])
    with rasterio.open(src) as ds:
        a = ds.read(1).astype("float32")
        src_t, src_crs = ds.transform, ds.crs
        left, bottom, right, top = transform_bounds(ds.crs, analysis_crs(), *ds.bounds)
    rule = cfg.get("void_rule")
    if rule:
        z = a == np.float32(rule["value"])
        lab, n = ndimage.label(z)
        if n:
            sizes = np.bincount(lab.ravel())
            min_cells = rule["min_area_m2"] / abs(src_t.a * src_t.e)
            a[(sizes >= min_cells)[lab] & z] = out_nodata
    left, top = np.floor(left), np.ceil(top)
    width, height = int(np.ceil(right) - left), int(top - np.floor(bottom))
    dst_t = from_origin(left, top, 1.0, 1.0)
    out = np.full((height, width), out_nodata, dtype="float32")
    reproject(
        a, out, src_transform=src_t, src_crs=src_crs, dst_transform=dst_t,
        dst_crs=analysis_crs(), resampling=Resampling.nearest,
        src_nodata=out_nodata, dst_nodata=out_nodata,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        dest, "w", driver="GTiff", height=height, width=width, count=1, dtype="float32",
        crs=analysis_crs(), transform=dst_t, nodata=out_nodata,
        compress="lzw", predictor=3, tiled=True, blockxsize=512, blockysize=512,
    ) as ds:
        ds.write(out, 1)
    return dest


def effective_nodata(state: str) -> float:
    """The value that a state really uses for "no data" (from config/dem_sources.yml).

    The files themselves cannot be trusted: Hamburg names a wrong value and
    Mecklenburg-Vorpommern names none. A cell with -9999 would then count as very low land and
    always flood. If the value is not known yet, the program stops.
    """
    from slr.config import load

    cfg = load("dem_sources")["states"][state]
    value = cfg.get("nodata_actual")
    if value is None:
        raise ValueError(
            f"nodata_actual is not yet established for {state}. Determine it on a coastal "
            f"tile (inland tiles are often void-free) and record it in "
            f"config/dem_sources.yml before mosaicking."
        )
    return float(value)


def normalise_nodata(path: Path, state: str, dest: Path) -> Path:
    """Copy a tile and write the correct "no data" value into it. No height is changed."""
    import rasterio

    nodata = effective_nodata(state)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path) as src:
        profile = src.profile.copy()
        profile.update(
            nodata=nodata, compress="lzw", predictor=3, tiled=True,
            blockxsize=512, blockysize=512,
        )
        with rasterio.open(dest, "w", **profile) as dst:
            for band in range(1, src.count + 1):
                dst.write(src.read(band), band)
    return dest


_FOOTPRINT_CACHE: dict = {}


def _footprints(folder: Path) -> list:
    """The position of every tile in a folder.

    Hamburg, Bremen and Mecklenburg-Vorpommern do not have it in the file name, so every file
    has to be opened. The result is kept in memory, because this is slow.
    """
    import rasterio

    files = sorted(folder.glob("*.tif"))
    key = (str(folder), len(files), files[-1].stat().st_mtime if files else 0)
    if key not in _FOOTPRINT_CACHE:
        fp = []
        for p in files:
            with rasterio.open(p) as ds:
                b = ds.bounds
            fp.append((p, (b.left, b.bottom, b.right, b.top)))
        if len(_FOOTPRINT_CACHE) > 8:
            _FOOTPRINT_CACHE.clear()
        _FOOTPRINT_CACHE[key] = fp
    return _FOOTPRINT_CACHE[key]


def region_tiles(bounds, sources: list[str]) -> list[tuple[Path, str]]:
    """All terrain tiles that touch the given area.

    ``bounds`` is (left, bottom, right, top) in EPSG:25832. ``sources`` lists the states in the
    order in which they are used where two of them overlap.
    """
    import csv

    from slr.config import ROOT

    left, bottom, right, top = bounds
    raw = ROOT / "data" / "raw" / "dem"
    interim = ROOT / "data" / "interim" / "dem"

    def hits(e_km: float, n_km: float, size_km: float) -> bool:
        return (
            e_km * 1000 < right
            and (e_km + size_km) * 1000 > left
            and n_km * 1000 < top
            and (n_km + size_km) * 1000 > bottom
        )

    out: list[tuple[Path, str]] = []
    for state in sources:
        if state == "NI":
            with open(raw / "_manifest.csv", newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if row["state"] != "NI":
                        continue
                    parts = row["filename"].split("_")  # dgm1_32_EEE_NNNN_1_ni_YYYY.tif
                    p = raw / "NI" / row["filename"]
                    if hits(int(parts[2]), int(parts[3]), 1) and p.exists():
                        out.append((p, state))
        elif state == "SH":  # the position is part of the file name, so no file is opened
            for p in sorted((interim / state).glob("dgm1_32_*_1_sh_*.tif")):
                parts = p.name.split("_")
                if hits(int(parts[2]), int(parts[3]), 1):
                    out.append((p, state))
        else:  # all other states: the position of each converted file is read from the file
            for p, b in _footprints(interim / state):
                if b[0] < right and b[2] > left and b[1] < top and b[3] > bottom:
                    out.append((p, state))
    return out


def _reduce_tile(job):
    """Reduce one 1 m tile to larger cells (e.g. 10 m). Runs in its own process.

    For each large cell: the highest point, the mean height and the share without data.
    """
    import numpy as np
    import rasterio

    path, nodata, bounds, res = job
    left, bottom, right, top = bounds
    with rasterio.open(path) as ds:
        a = ds.read(1).astype("float32")
        t = ds.transform
        if abs(t.a - 1.0) > 1e-6 or abs(t.e + 1.0) > 1e-6:
            raise ValueError(f"{path}: expected a 1 m grid, got {t.a} x {t.e}")
        x0, y0 = t.c, t.f
    # Use only complete large cells that fit the grid of the region.
    col0 = int(np.ceil((max(x0, left) - left) / res))
    row0 = int(np.ceil((top - min(y0, top)) / res))
    # gx0, gy0: corner of the first large cell. ox, oy: how far it lies inside the tile.
    gx0 = left + col0 * res  # region-aligned block origin inside the tile
    gy0 = top - row0 * res
    ox, oy = int(round(gx0 - x0)), int(round(y0 - gy0))
    nb_c = (min(a.shape[1] - ox, int(right - gx0))) // int(res)
    nb_r = (min(a.shape[0] - oy, int(gy0 - bottom))) // int(res)
    if nb_c <= 0 or nb_r <= 0:
        return None
    r = int(res)
    sub = a[oy : oy + nb_r * r, ox : ox + nb_c * r]
    void = (sub == nodata) | ~np.isfinite(sub)
    sub = np.where(void, np.nan, sub).reshape(nb_r, r, nb_c, r)
    with np.errstate(all="ignore"):
        vmax = np.nanmax(sub, axis=(1, 3)).astype("float32")
        vmean = np.nanmean(sub, axis=(1, 3)).astype("float32")
    vfrac = void.reshape(nb_r, r, nb_c, r).mean(axis=(1, 3)).astype("float32")
    return row0, col0, vmax, vmean, vfrac


def block_mosaic(bounds, sources: list[str], res: float, workers: int = 8):
    """Put all 1 m tiles of an area together to one grid with larger cells (e.g. 10 m).

    Each cell keeps three values:
    - the highest point: decides whether water can pass, so a narrow dike is not lost
    - the mean height: used for the water depth
    - the share of missing data

    Where two states overlap, the first one in ``sources`` with a real height is used.

    Returns these three grids (m NHN), where tiles exist, and the grid position.
    """
    from concurrent.futures import ProcessPoolExecutor

    import numpy as np
    from rasterio.transform import from_origin

    from slr.config import analysis_crs

    left, bottom, right, top = bounds
    ncols = int(round((right - left) / res))
    nrows = int(round((top - bottom) / res))
    vmax = np.full((nrows, ncols), np.nan, dtype="float32")
    vmean = np.full((nrows, ncols), np.nan, dtype="float32")
    vfrac = np.full((nrows, ncols), np.nan, dtype="float32")

    tiles = region_tiles(bounds, sources)
    jobs = [(p, effective_nodata(st), bounds, res) for p, st in tiles]
    print(f"  block mosaic: {len(jobs)} tiles -> {nrows} x {ncols} grid at {res:g} m", flush=True)
    done = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for out in pool.map(_reduce_tile, jobs, chunksize=8):
            done += 1
            if done % 500 == 0:
                print(f"    {done}/{len(jobs)} tiles", flush=True)
            if out is None:
                continue
            r0, c0, bmax, bmean, bfrac = out
            h, w = bmax.shape
            h, w = min(h, nrows - r0), min(w, ncols - c0)
            if h <= 0 or w <= 0:
                continue
            win = (slice(r0, r0 + h), slice(c0, c0 + w))
            # Fill only cells that are still empty.
            empty = np.isnan(vfrac[win]) | (vfrac[win] >= 1.0)
            vmax[win] = np.where(empty, bmax[:h, :w], vmax[win])
            vmean[win] = np.where(empty, bmean[:h, :w], vmean[win])
            vfrac[win] = np.where(empty, bfrac[:h, :w], vfrac[win])
    return {
        "max": vmax,
        "mean": vmean,
        "void": vfrac,
        "covered": ~np.isnan(vfrac),
        "transform": from_origin(left, top, res, res),
        "crs": analysis_crs(),
    }


def hillshade(dem, res: float, azimuth: float = 315.0, altitude: float = 45.0):
    """Shading of the terrain for the map: 0 = dark, 1 = bright. Light comes from north-west."""
    import numpy as np

    z = np.where(np.isfinite(dem), dem, np.nanmean(dem)).astype("float64")
    gy, gx = np.gradient(z, res)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    az, alt = np.radians(360.0 - azimuth + 90.0), np.radians(altitude)
    shade = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
    shade = np.clip(shade, 0, 1).astype("float32")
    shade[~np.isfinite(dem)] = np.nan
    return shade
