"""Which cells lie below the water, how deep the water is, and the depth classes."""

from __future__ import annotations


def raw_extent(dem, sea_surface):
    """All cells whose ground is at or below the water level (True/False per cell).

    This is the simple "bathtub" result: it also marks low land that the sea cannot reach.
    ``connect.hydrologically_connected`` removes that land in the next step. Cells without
    terrain data are never marked.
    """
    import numpy as np

    with np.errstate(invalid="ignore"):
        return np.isfinite(dem) & (dem <= sea_surface)


def depth(dem, sea_surface, mask):
    """Water depth in metres: water level minus ground.

    Only cells inside ``mask`` (the flooded cells) get a value of 0 or more. All other cells
    are NaN (no value).
    """
    import numpy as np

    out = np.full(dem.shape, np.nan, dtype="float32")
    with np.errstate(invalid="ignore"):
        out[mask] = np.maximum(sea_surface[mask] - dem[mask], 0.0)
    return out


def flood_threshold(cost, seeds, floor, inflow=None):
    """For each cell: how far must the water rise until this cell floods? (metres)

    One calculation gives the answer for every possible rise. A cell floods when both are true:

    1. The water can get there. Think of all paths from the sea to the cell. Each path has a
       highest point that the water has to pass. The path with the lowest highest point counts.
    2. The ground of the cell itself lies below the water.

    ``cost`` is the height the water has to pass in each cell, minus today's water level
    (m): +inf = water never passes (closed lock, no data), -inf = water always passes
    (river, sea). ``seeds`` is today's water, where all paths start. ``floor`` is the
    ground height of each cell, minus today's water level. ``inflow`` (optional) holds the
    results of a neighbouring compartment, for water that comes in from there.

    The lowest highest point is found with "greyscale reconstruction" (Vincent 1993). Cells
    count as neighbours along the sides and the corners. NaN = no rise floods this cell.
    """
    import numpy as np
    from skimage.morphology import reconstruction

    big = np.float32(1e4)
    # Keep all values between -10,000 and 10,000 m. A few broken cells had a height of 3.4e38,
    # which would stop the calculation.
    mask = np.clip(np.where(np.isfinite(cost), cost, np.where(cost < 0, -big, big)),
                   -big, big).astype("float32")
    marker = np.where(seeds, mask, big).astype("float32")
    if inflow is not None:
        known = np.isfinite(inflow)
        marker[known] = np.minimum(marker[known], np.maximum(mask[known], inflow[known]))
    r = reconstruction(marker, mask, method="erosion", footprint=np.ones((3, 3), dtype=bool))
    out = np.maximum(r, floor).astype("float32")
    out[r >= big] = np.nan
    return out


def classify(depth_array, breaks):
    """Depth class of each cell: 1, 2, 3, ... from shallow to deep, 0 = not flooded.

    ``breaks`` are the limits between the classes in metres. With 0.5, 1 and 2 m, a depth of
    0.4 m is class 1 and 0.5 m is class 2. The limits are set in config/scenarios.yml.
    """
    import numpy as np

    d = np.asarray(depth_array)
    out = np.zeros(d.shape, dtype="uint8")
    wet = np.isfinite(d)
    out[wet] = np.digitize(d[wet], np.asarray(breaks, dtype="float64")) + 1
    return out
