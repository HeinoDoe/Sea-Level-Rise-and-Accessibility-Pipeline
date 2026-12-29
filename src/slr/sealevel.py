"""The water level: today's level at the tide gauges plus the sea-level rise.

Today's level: on the North Sea and in the tidal rivers the mean high water is used (German:
Mittleres Tidehochwasser, MThw). The Baltic Sea has almost no tide, so the mean water (MW) is
used. The value called "MHW" in the gauge data is something else, the mean of the yearly
highest floods, and is never used.

The rise comes from the IPCC report AR6. Between the gauges, the level is interpolated.

Units: metres. Heights: m NHN, the same as the terrain. Coordinates: EPSG:25832.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from slr.config import ROOT, analysis_crs, load

# AR6 gives the rise compared with the mean of 1995-2014. The middle of this period is 2004.5.
_AR6_BASELINE_MID = 2004.5


def _year_fraction(iso: str | None) -> float | None:
    """Turn a date such as "2015-07-01" into a year with decimals (2015.5)."""
    if not iso:
        return None
    d = date.fromisoformat(iso[:10])
    return d.year + (d.timetuple().tm_yday - 1) / 365.25


def gauge_base_levels(snapshot: Path, clip_to_aoi: bool | None = None):
    """Today's water level at each tide gauge, in m NHN.

    ``snapshot`` is the gauge file of ``acquire.acquire_gauges``. With ``clip_to_aoi`` only
    gauges inside the study area are kept (by default the setting in the config). Returns
    the gauges with their water level and the period it was measured in, and a list of the
    excluded gauges with the reason for each.
    """
    import geopandas as gpd
    from shapely.geometry import Point

    cfg = load("sealevel_sources")["gauges"]
    regime_of = {}
    for regime, spec in cfg["base_level"].items():
        for water in spec["waters"]:
            regime_of[water] = (regime, spec["statistic"])

    # Some gauges do not measure the sea, e.g. one above a weir. They are listed in the config.
    manual = {str(k): str(v) for k, v in (cfg.get("exclude_stations") or {}).items()}

    stations = json.loads(Path(snapshot).read_text(encoding="utf-8"))
    rows, excluded = [], []
    for st in stations:
        water = (st.get("water") or {}).get("longname")
        name = st.get("longname")
        if name in manual:
            excluded.append({"station": name, "water": water, "reason": manual[name]})
            continue
        if water not in regime_of:
            excluded.append({"station": name, "water": water, "reason": "water not configured"})
            continue
        regime, statistic = regime_of[water]
        ts = next((t for t in st.get("timeseries", []) if t.get("shortname") == "W"), None)
        if ts is None:
            excluded.append({"station": name, "water": water, "reason": "no W timeseries"})
            continue
        values = {c["shortname"]: c for c in ts.get("characteristicValues", [])}
        stat = values.get(statistic)
        if stat is None:
            # Mostly gauges so far up the river that there is no tide any more.
            excluded.append(
                {"station": name, "water": water, "reason": f"no {statistic} published"}
            )
            continue
        # The gauge value counts from the zero point of the gauge. Its height must be in NHN.
        gz = ts.get("gaugeZero") or {}
        if "NHN" not in str(gz.get("unit", "")) or gz.get("value") is None:
            excluded.append(
                {"station": name, "water": water, "reason": f"gauge zero not in NHN: {gz}"}
            )
            continue
        if stat.get("unit") != "cm":
            excluded.append(
                {"station": name, "water": water, "reason": f"unit {stat.get('unit')}"}
            )
            continue
        start = _year_fraction(stat.get("timespanStart"))
        end = _year_fraction(stat.get("timespanEnd"))
        rows.append(
            {
                "station": name,
                "uuid": st.get("uuid"),
                "water": water,
                "regime": regime,
                "statistic": statistic,
                "value_cm": float(stat["value"]),
                "gauge_zero_m": float(gz["value"]),
                "gauge_zero_from": gz.get("validFrom"),
                # water level = height of the gauge's zero point + measured value
                "base_level_m": round(float(gz["value"]) + float(stat["value"]) / 100.0, 3),
                "period_start": stat.get("timespanStart"),
                "period_end": stat.get("timespanEnd"),
                "period_mid": (start + end) / 2 if start and end else None,
                "geometry": Point(st["longitude"], st["latitude"]),
            }
        )

    gdf = gpd.GeoDataFrame(rows, crs="EPSG:4326").to_crs(analysis_crs())

    if clip_to_aoi if clip_to_aoi is not None else cfg.get("clip_to_dem_aoi", False):
        from slr.acquire import coastal_aoi

        aoi = coastal_aoi()
        inside = gdf.within(aoi)
        for _, r in gdf[~inside].iterrows():
            excluded.append(
                {"station": r["station"], "water": r["water"], "reason": "outside DEM AOI"}
            )
        gdf = gdf[inside].reset_index(drop=True)
    return gdf, excluded


def ar6_file(scenario: str, confidence: str = "medium", variant: str = "novlm") -> Path:
    """Where the AR6 file of a scenario is stored. Gives an error if it is not downloaded yet."""
    name = f"total_{scenario}_{confidence}_confidence_values.nc"
    path = ROOT / "data" / "raw" / "sealevel" / "ar6" / variant / name
    if not path.exists():
        raise FileNotFoundError(f"{path} -- run `python -m slr.cli acquire-ar6` first")
    return path


def rise_at_gauges(
    gauges,
    scenario: str,
    year: int,
    quantile: float = 0.5,
    confidence: str = "medium",
    variant: str = "novlm",
):
    """Sea-level rise at each gauge for one scenario, year and percentile (metres).

    1. Find the AR6 location that is closest to the gauge and read its rise.
    2. Correct the starting year. AR6 counts from 1995-2014, but the gauge value is from a
       later period, for example 2011-2020. The rise in between is already part of the gauge
       value, so it is subtracted. Otherwise it would count twice.

    AR6 starts in 2020. The rise before that is taken as a straight line from 2004.5 to 2020.

    Returns a table with one row per gauge: AR6 location and its distance, the rise before
    the correction, the correction and the final rise (``rise_m``).
    """
    import numpy as np
    import pandas as pd
    import xarray as xr

    ds = xr.open_dataset(ar6_file(scenario, confidence, variant))
    try:
        slc = ds["sea_level_change"].sel(quantiles=quantile, method="nearest")
        years = ds["years"].values
        if not years.min() <= year <= years.max():
            raise ValueError(f"year {year} outside the AR6 file range {years.min()}-{years.max()}")

        lat = ds["lat"].values.astype("float64")
        lon = ds["lon"].values.astype("float64")
        at_2020 = slc.sel(years=2020).values
        valid = np.isfinite(at_2020)

        g = gauges.to_crs("EPSG:4326")
        glat = g.geometry.y.to_numpy()
        glon = g.geometry.x.to_numpy()

        # Distance from each gauge to all AR6 locations on the round earth. The closest counts.
        vlat, vlon = np.radians(lat[valid]), np.radians(lon[valid])
        vidx = np.flatnonzero(valid)
        out = []
        if year in years:
            target = slc.sel(years=year).values
        else:  # AR6 has one value every ten years; years in between are interpolated
            target = slc.interp(years=float(year)).values
        for i, (la, lo) in enumerate(zip(np.radians(glat), np.radians(glon), strict=True)):
            d = np.arccos(
                np.clip(
                    np.sin(la) * np.sin(vlat) + np.cos(la) * np.cos(vlat) * np.cos(vlon - lo),
                    -1.0,
                    1.0,
                )
            )
            j = vidx[int(np.argmin(d))]
            # AR6 gives millimetres; divide by 1000 for metres.
            rise_raw = float(target[j]) / 1000.0
            r2020 = float(at_2020[j]) / 1000.0
            mid = gauges.iloc[i].get("period_mid")
            if mid is None or not np.isfinite(mid):
                offset = float("nan")
            elif mid >= 2020:
                offset = float(slc.interp(years=float(mid)).values[j]) / 1000.0
            else:
                offset = max(0.0, (mid - _AR6_BASELINE_MID) / (2020 - _AR6_BASELINE_MID)) * r2020
            out.append(
                {
                    "location": int(ds["locations"].values[j]),
                    "distance_km": float(np.min(d)) * 6371.0,
                    "rise_raw_m": round(rise_raw, 4),
                    "offset_m": round(offset, 4),
                    "rise_m": round(rise_raw - offset, 4),
                }
            )
        return pd.DataFrame(out, index=gauges.index)
    finally:
        ds.close()


def _idw_coarse(xy, values, transform, shape, power: float, coarse_res: float):
    """Interpolate the water level on a coarse grid. Returns the grid and its cell size.

    IDW = inverse distance weighting: each gauge counts, and a close gauge counts more.
    """
    import numpy as np

    xy = np.asarray(xy, dtype="float64")
    values = np.asarray(values, dtype="float64")
    nrows, ncols = shape
    res = transform.a
    step = max(1, int(round(coarse_res / res)))
    cr = np.arange(0, nrows + step, step)
    cc = np.arange(0, ncols + step, step)
    cx = transform.c + (cc + 0.5) * res
    cy = transform.f - (cr + 0.5) * res
    gx, gy = np.meshgrid(cx, cy)
    d2 = (gx[..., None] - xy[:, 0]) ** 2 + (gy[..., None] - xy[:, 1]) ** 2
    w = 1.0 / np.maximum(d2, 1.0) ** (power / 2.0)
    return (w * values).sum(axis=-1) / w.sum(axis=-1), step


def idw_at(xy, values, transform, shape, power: float, coarse_res: float, rows, cols):
    """The interpolated water level at single cells, without calculating the whole grid.

    Gives the same value that the flood model used in that cell.
    """
    coarse, step = _idw_coarse(xy, values, transform, shape, power, coarse_res)
    return coarse_at(coarse, step, rows, cols)


def coarse_at(coarse, step: int, rows, cols):
    """Read a value from the coarse grid, interpolated between its four nearest points."""
    import numpy as np

    fc = np.asarray(cols, dtype="float64") / step
    c0 = np.clip(np.floor(fc).astype(np.intp), 0, coarse.shape[1] - 2)
    tc = fc - c0
    fr = np.asarray(rows, dtype="float64") / step
    r0 = np.clip(np.floor(fr).astype(np.intp), 0, coarse.shape[0] - 2)
    tr = fr - r0
    top_ = coarse[r0, c0] * (1 - tc) + coarse[r0, c0 + 1] * tc
    low = coarse[r0 + 1, c0] * (1 - tc) + coarse[r0 + 1, c0 + 1] * tc
    return top_ * (1 - tr) + low * tr


def idw_grid(xy, values, transform, shape, power: float, coarse_res: float):
    """The water level in every cell, interpolated between the gauges.

    The gauges are many kilometres apart, so the level changes slowly. It is therefore
    calculated on a coarse grid first and then refined to the model grid. This is much faster.
    """
    import numpy as np

    nrows, ncols = shape
    coarse, step = _idw_coarse(xy, values, transform, shape, power, coarse_res)

    # Refine the coarse grid, 1024 rows at a time to save memory.
    fc = np.arange(ncols) / step
    c0 = np.clip(np.floor(fc).astype(np.intp), 0, coarse.shape[1] - 2)
    tc = (fc - c0).astype("float32")
    along = (coarse[:, c0] * (1 - tc) + coarse[:, c0 + 1] * tc).astype("float32")
    fr = np.arange(nrows) / step
    r0 = np.clip(np.floor(fr).astype(np.intp), 0, coarse.shape[0] - 2)
    tr = (fr - r0).astype("float32")[:, None]
    out = np.empty(shape, dtype="float32")
    for i in range(0, nrows, 1024):
        sl = slice(i, i + 1024)
        out[sl] = along[r0[sl]] * (1 - tr[sl]) + along[r0[sl] + 1] * tr[sl]
    return out


def loo_rmse(xy, values, power: float) -> float:
    """How wrong is the interpolation? Leave-one-out test, result in metres.

    Each gauge is left out once and its level is estimated from all others. The result is the
    typical difference between the estimated and the real level (RMSE).
    """
    import numpy as np

    xy = np.asarray(xy, dtype="float64")
    values = np.asarray(values, dtype="float64")
    err = []
    for i in range(len(values)):
        m = np.arange(len(values)) != i
        d2 = ((xy[m] - xy[i]) ** 2).sum(axis=1)
        w = 1.0 / np.maximum(d2, 1.0) ** (power / 2.0)
        err.append((w * values[m]).sum() / w.sum() - values[i])
    return float(np.sqrt(np.mean(np.square(err))))
