"""All downloads: terrain, tide gauges, sea-level projections, OpenStreetMap, census, dikes.

Files are saved in data/raw/ and used again in the next run. To get a newer version, delete
the file. Many files have the date in their name, so it is always clear which data was used.

The terrain is the largest part. The five states publish it in five different ways. For each
state, this file makes a list of all tiles, keeps those close to the coast and the tidal
rivers, and downloads only them.

Coordinates: EPSG:25832. Heights: m NHN.

    python -m slr.cli acquire-dem --dry-run        list the tiles and their size only
    python -m slr.cli acquire-dem --states SH,NI   download two states
"""

from __future__ import annotations

import csv
import hashlib
import http.client
import io
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from slr.config import ROOT, analysis_crs, load

# Name that is sent to the servers with every request.
USER_AGENT = "slr-thesis/0.1 (HCU Hamburg master thesis; contact via repository)"
# Give up on a request after 600 seconds.
_TIMEOUT = 600


def _raw_dem_dir() -> Path:
    """Folder for the terrain tiles as they are delivered."""
    return ROOT / "data" / "raw" / "dem"


def _index_dir() -> Path:
    """Folder for the tile lists of the states."""
    d = _raw_dem_dir() / "_index"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Errors that usually go away after a short time, such as an overloaded server.
_TRANSIENT_HTTP = {429, 500, 502, 503, 504}
_FETCH_RETRIES = 6


def _fetch(url: str, data: bytes | None = None, cache: Path | None = None) -> bytes:
    """Download one address. With ``cache``, a file that is already on disk is used instead.

    If the server is busy, the download is tried again up to five times with longer and longer
    breaks in between.
    """
    import urllib.error

    if cache is not None and cache.exists() and cache.stat().st_size > 0:
        return cache.read_bytes()
    for attempt in range(_FETCH_RETRIES):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                payload = resp.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code not in _TRANSIENT_HTTP or attempt == _FETCH_RETRIES - 1:
                raise
            wait = min(300, 15 * 2**attempt)
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException):
            if attempt == _FETCH_RETRIES - 1:
                raise
            wait = min(300, 15 * 2**attempt)
        print(f"    fetch retry {attempt + 1} in {wait}s ({url[:60]}...)", flush=True)
        time.sleep(wait)
    if cache is not None:
        cache.write_bytes(payload)
    return payload


# ------------------------------------------------------------------- study area


def _overpass_lines(query: str, url: str, cache: Path):
    """Ask OpenStreetMap (Overpass server) for lines, e.g. the coastline. Result in EPSG:4326."""
    from shapely.geometry import LineString

    payload = _fetch(url, data=query.encode("utf-8"), cache=cache)
    doc = json.loads(payload.decode("utf-8"))
    lines = []
    for el in doc.get("elements", []):
        geom = el.get("geometry") or []
        if len(geom) >= 2:
            lines.append(LineString([(p["lon"], p["lat"]) for p in geom]))
    return lines


def coastal_aoi(buffer_km: float | None = None, refresh: bool = False):
    """The area for which terrain is downloaded, in EPSG:25832.

    It is a strip on both sides of the coastline and of the tidal rivers, ``buffer_km`` wide.
    OpenStreetMap draws the coastline up the Weser and the Ems to their weirs. The Elbe ends
    near Wedel, so its part up to Geesthacht is added with a second request. Areas that were
    added later (see ``coverage_extension``) are included.
    """
    import geopandas as gpd
    from shapely.ops import unary_union

    cfg = load("dem_sources")["aoi"]
    buffer_m = float(buffer_km if buffer_km is not None else cfg["buffer_km"]) * 1000.0

    coast_cache = _index_dir() / "osm_coastline.json"
    river_cache = _index_dir() / "osm_tidal_rivers.json"
    if refresh:
        for c in (coast_cache, river_cache):
            c.unlink(missing_ok=True)

    lines = _overpass_lines(cfg["coastline_query"], cfg["overpass_url"], coast_cache)
    lines += _overpass_lines(cfg["tidal_rivers_query"], cfg["overpass_url"], river_cache)

    gs = gpd.GeoSeries(lines, crs="EPSG:4326").to_crs(analysis_crs())
    aoi = unary_union(gs.buffer(buffer_m).values)
    ext = ROOT / cfg["extension"]["file"]
    if ext.exists():
        aoi = aoi.union(unary_union(gpd.read_file(ext).to_crs(analysis_crs()).geometry.values))
    return aoi


def coverage_extension(group: str = "northern_germany") -> tuple[Path, float]:
    """Make the study area larger where the last model run reached the end of the terrain.

    If low land continues beyond the last terrain tile, its area is cut off. This function
    looks for such places and adds a ring of ``ring_km`` around them. After that: download the
    new tiles, run the model again, and repeat until the low land ends.

    Returns the file with the added area and its size in km2.
    """
    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio import features
    from scipy import ndimage
    from shapely.geometry import box, shape
    from shapely.ops import unary_union

    ecfg = load("dem_sources")["aoi"]["extension"]
    pcfg = load("prototype")
    ring = float(ecfg["ring_km"]) * 1000.0
    lid = f"{ecfg['layer']}__{ecfg['variant']}"
    parts = []
    for region in pcfg["groups"][group]["regions"]:
        g = ROOT / pcfg["web"]["out_dir"].format(region=region) / "geotiff"
        if not (g / f"{lid}_isolated.tif").exists():
            continue
        with rasterio.open(g / "_terrain.tif") as ds:
            covered = ds.read(2) != 0
            tr = ds.transform
        with rasterio.open(g / "_masks.tif") as ds:
            sea = ds.read(1).astype(bool)
        with rasterio.open(g / f"{lid}_isolated.tif") as ds:
            hit = ds.read(1) > 0
        with rasterio.open(g / f"{lid}_depth.tif") as ds:
            d = ds.read(1)
            hit |= np.isfinite(d) & (d > 0)
        # Only land without terrain that continues to the edge of the grid counts.
        beyond = ~covered & ~sea
        lab, _n = ndimage.label(beyond)
        outer = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
        beyond = np.isin(lab, outer[outer > 0])
        # end = low cells right at the end of the terrain
        end = hit & covered & ndimage.binary_dilation(beyond, np.ones((3, 3), bool))
        if not end.any():
            continue
        cells = [shape(s) for s, _v in features.shapes(end.astype("uint8"), mask=end,
                                                        transform=tr)]
        x0, y0, x1, y1 = pcfg["regions"][region]["bounds"]
        parts.append(unary_union(cells).buffer(ring).intersection(box(x0, y0, x1, y1)))

    path = ROOT / ecfg["file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    new = unary_union(parts) if parts else None
    if path.exists():
        old = unary_union(gpd.read_file(path).to_crs(analysis_crs()).geometry.values)
        added = new.difference(old).area if new is not None else 0.0
        new = old if new is None else old.union(new)
    else:
        added = new.area if new is not None else 0.0
    if new is not None:
        gpd.GeoSeries([new], crs=analysis_crs()).to_file(path, driver="GeoJSON")
    return path, added / 1e6


# ------------------------------------------------------------------- tile lists


@dataclass(frozen=True)
class Tile:
    """One terrain tile that can be downloaded. ``nbytes`` is only an estimate."""

    state: str
    tile_id: str
    url: str
    date: str
    nbytes: int
    filename: str


def _tile_box(east_km: int, north_km: int, size_km: int, src_crs: str):
    """The outline of a tile, taken from the kilometre numbers in its file name (EPSG:25832)."""
    import geopandas as gpd
    from shapely.geometry import box

    b = box(
        east_km * 1000,
        north_km * 1000,
        (east_km + size_km) * 1000,
        (north_km + size_km) * 1000,
    )
    if src_crs == analysis_crs():
        return b
    return gpd.GeoSeries([b], crs=src_crs).to_crs(analysis_crs()).iloc[0]


def _index_sh(cfg: dict):
    """Tile list of Schleswig-Holstein: one file with a download link per tile (1 km)."""
    import geopandas as gpd
    from shapely.geometry import shape

    payload = _fetch(cfg["index_url"], cache=_index_dir() / "sh_dgm1_index.geojson")
    doc = json.loads(payload.decode("utf-8"))
    rows, geoms = [], []
    for feat in doc["features"]:
        p = feat["properties"]
        url = p[cfg["url_field"]]
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        tile_id = str(p[cfg["id_field"]])
        fname = parsed.get("file", [""])[0] or (tile_id + ".xyz")
        rows.append(
            Tile(
                state="SH",
                tile_id=tile_id,
                url=url,
                date=str(p.get(cfg["date_field"], "")),
                nbytes=int(cfg["bytes_per_tile"]),
                filename=fname,
            )
        )
        geoms.append(shape(feat["geometry"]))
    return gpd.GeoDataFrame({"tile": rows}, geometry=geoms, crs=cfg["crs"]).to_crs(analysis_crs())


def _index_ni(cfg: dict, aoi):
    """Tile list of Niedersachsen: a search service (STAC) that answers page by page."""
    import geopandas as gpd
    from shapely.geometry import shape

    bbox = gpd.GeoSeries([aoi], crs=analysis_crs()).to_crs("EPSG:4326").total_bounds
    base = cfg["stac_url"].rstrip("/")
    bbox_s = ",".join(f"{v:.6f}" for v in bbox)
    url = f"{base}/search?bbox={bbox_s}&limit=500"

    # The name of the saved list depends on the area. A larger area needs a new list.
    key = hashlib.sha1(bbox_s.encode()).hexdigest()[:12]
    cache = _index_dir() / f"ni_dgm1_stac_{key}.json"
    if cache.exists() and cache.stat().st_size > 0:
        feats = json.loads(cache.read_text(encoding="utf-8"))
    else:
        feats = []
        while url:
            doc = json.loads(_fetch(url).decode("utf-8"))
            batch = doc.get("features", [])
            if not batch:
                break
            feats.extend(batch)
            nxt = next((x for x in doc.get("links", []) if x.get("rel") == "next"), None)
            url = nxt.get("href") if nxt else None
            time.sleep(0.1)
        cache.write_text(json.dumps(feats), encoding="utf-8")

    rows, geoms = [], []
    for f in feats:
        href = f["assets"][cfg["asset"]]["href"]
        rows.append(
            Tile(
                state="NI",
                tile_id=f["id"],
                url=href,
                date=str(f["properties"].get("datetime", ""))[:10],
                nbytes=int(cfg["bytes_per_tile"]),
                filename=href.rsplit("/", 1)[-1],
            )
        )
        geoms.append(shape(f["geometry"]))
    return gpd.GeoDataFrame({"tile": rows}, geometry=geoms, crs="EPSG:4326").to_crs(analysis_crs())


# File names of Mecklenburg-Vorpommern: zone, x and y in km, tile size in km.
_MV_NAME = re.compile(r"dgm1_(\d{2})_(\d{3})_(\d{4})_(\d)_gtiff\.tif")


def _index_mv(cfg: dict):
    """Tile list of Mecklenburg-Vorpommern: a news feed (ATOM) with one link per tile.

    The feed offers six versions. Only the one chosen with ``entry_index`` contains heights,
    the others are pictures.
    """
    import geopandas as gpd

    payload = _fetch(cfg["index_url"], cache=_index_dir() / "mv_dgm_atom.xml")
    xml = payload.decode("utf-8", errors="replace")
    entries = re.findall(r"<entry>(.*?)</entry>", xml, re.S)
    entry = entries[int(cfg["entry_index"])]

    rows, geoms = [], []
    for href in re.findall(r'href="([^"]+)"', entry):
        href = href.replace("&amp;", "&")
        if "file=" not in href:
            continue
        fname = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)["file"][0]
        m = _MV_NAME.match(fname)
        if not m:
            continue
        _zone, east, north, size = m.groups()
        rows.append(
            Tile(
                state="MV",
                tile_id=fname.rsplit(".", 1)[0],
                url=href,
                date="",
                nbytes=int(cfg["bytes_per_tile"]),
                filename=fname,
            )
        )
        geoms.append(_tile_box(int(east), int(north), int(size), cfg["crs"]))
    return gpd.GeoDataFrame({"tile": rows}, geometry=geoms, crs=analysis_crs())


def tile_index(state: str, aoi=None):
    """All tiles that one state offers. Hamburg and Bremen have no tile list, only ZIP files."""
    cfg = load("dem_sources")["states"][state]
    kind = cfg["index_kind"]
    if kind == "geojson":
        return _index_sh(cfg)
    if kind == "stac":
        if aoi is None:
            raise ValueError("the Niedersachsen STAC index is queried by AOI bbox")
        return _index_ni(cfg, aoi)
    if kind == "atom":
        return _index_mv(cfg)
    raise ValueError(f"unknown index_kind '{kind}' for state {state}")


# --------------------------------------------------------- which tiles to download


def manifest(states: list[str] | None = None, buffer_km: float | None = None) -> list[Tile]:
    """The list of all files to download.

    For three states: every tile that touches the study area, newest version only. Hamburg and
    Bremen offer one ZIP file for the whole state, which is taken completely.
    """
    cfg = load("dem_sources")["states"]
    states = states or list(cfg)
    aoi = coastal_aoi(buffer_km)

    out: list[Tile] = []
    for st in states:
        s = cfg[st]
        if s["mode"] == "bulk":
            for f in s["files"]:
                out.append(
                    Tile(
                        state=st,
                        tile_id=f["name"],
                        url=f["url"],
                        date=str(f.get("epoch", "")),
                        nbytes=int(f["bytes"]),
                        filename=f["name"],
                    )
                )
            continue
        idx = tile_index(st, aoi=aoi)
        hit = idx[idx.intersects(aoi)]
        out.extend(_newest_per_square(hit["tile"].tolist()))
    return out


# The square of a tile in its file name: zone, x and y in km.
_SQUARE = re.compile(r"dgm1_(\d{2})_(\d{3})_(\d{4})_")


def _newest_per_square(tiles: list[Tile]) -> list[Tile]:
    """Keep only the newest version of each tile.

    Niedersachsen offers many squares several times, measured in different years.
    """
    best: dict[tuple, Tile] = {}
    for t in tiles:
        m = _SQUARE.match(t.filename)
        key = (t.state, *m.groups()) if m else (t.state, t.tile_id)
        if key not in best or (t.date or "") > (best[key].date or ""):
            best[key] = t
    return list(best.values())


_MANIFEST_HEADER = ["state", "tile_id", "date", "bytes_est", "filename", "url"]


def write_manifest(tiles: list[Tile], dest: Path | None = None) -> Path:
    """Write the list of tiles to data/raw/dem/_manifest.csv.

    Only the rows of the states in this run are replaced. The other states stay in the list.
    """
    dest = dest or _raw_dem_dir() / "_manifest.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)

    covered = {t.state for t in tiles}
    rows: dict[tuple[str, str], list] = {}
    if dest.exists():
        with open(dest, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                # These rows are written again below.
                if row["state"] in covered:
                    continue
                rows[(row["state"], row["tile_id"])] = [row[c] for c in _MANIFEST_HEADER]
    for t in tiles:
        rows[(t.state, t.tile_id)] = [t.state, t.tile_id, t.date, t.nbytes, t.filename, t.url]

    with open(dest, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(_MANIFEST_HEADER)
        for key in sorted(rows):
            w.writerow(rows[key])
    return dest


# -------------------------------------------------------------------- download


# A file with less than a quarter of the expected size is an error page and not a tile.
_MIN_SIZE_FRACTION = 0.25


def _looks_like_payload(head: bytes, fmt_hint: str) -> bool:
    """Check the first bytes of a download: is it really the promised format?

    Some servers send an error page instead of a tile and still report success. Every format
    starts in a typical way, for example a ZIP file always begins with "PK".
    """
    low = head.lower()
    if b"<html" in low or b"<!doctype" in low:
        return False
    if fmt_hint == "tif":
        return head[:4] in (b"II*\x00", b"MM\x00*")
    if fmt_hint == "zip":
        return head[:2] == b"PK"
    if fmt_hint == "json":
        return head.lstrip()[:1] in (b"{", b"[")
    if fmt_hint == "xyz":
        for line in head.splitlines():
            parts = line.split()
            if not parts:
                continue
            if len(parts) != 3:
                return False
            try:
                [float(p) for p in parts]
            except ValueError:
                return False
            return True
        return False
    return True


class _RateLimiter:
    """Limits the download speed of all threads together (bytes per second).

    A download at full speed would make the internet connection unusable for everything else.
    With ``rate`` None there is no limit.
    """

    def __init__(self, rate: float | None):
        self.rate = rate
        # Allow at most a quarter of a second of traffic at once.
        self._burst = max(float(rate or 0) / 4, float(1 << 16))
        self._allowance = self._burst
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, nbytes: int) -> None:
        """Wait until ``nbytes`` may be downloaded without exceeding the limit."""
        if not self.rate:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                self._allowance = min(
                    self._burst, self._allowance + (now - self._last) * self.rate
                )
                self._last = now
                if self._allowance >= nbytes:
                    self._allowance -= nbytes
                    return
                deficit = (nbytes - self._allowance) / self.rate
            time.sleep(min(deficit, 0.5))


_limiter = _RateLimiter(None)


def _download_one(t: Tile, root: Path) -> tuple[Tile, str, int]:
    """Download one tile. Returns the tile, "ok" or "skip", and the number of bytes.

    The file first gets the ending ".part". Only a complete and checked file gets its real
    name, so an interrupted download is never mistaken for a finished one.
    """
    dest = root / t.state / t.filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return t, "skip", 0
    # Text tiles may be deleted after conversion to save space. Then the GeoTIFF is enough.
    if dest.suffix == ".xyz":
        cog = ROOT / "data" / "interim" / "dem" / t.state / (dest.stem + ".tif")
        if cog.exists() and cog.stat().st_size > 0:
            return t, "skip", 0
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(t.url, headers={"User-Agent": USER_AGENT})
    name = t.filename.lower()
    fmt_hint = "tif" if name.endswith(".tif") else "xyz" if name.endswith(".xyz") else "other"

    n = 0
    # head = the first 4 KB, used to check the format.
    head = b""
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp, open(tmp, "wb") as fh:
        declared = resp.headers.get("Content-Length")
        declared = int(declared) if declared and declared.isdigit() else None
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            _limiter.consume(len(chunk))
            if len(head) < 4096:
                head += chunk[: 4096 - len(head)]
            fh.write(chunk)
            n += len(chunk)

    if not _looks_like_payload(head, fmt_hint):
        tmp.unlink(missing_ok=True)
        raise OSError(f"server returned a web page, not data ({n} bytes) for {t.filename}")
    if declared is not None:
        # The server told us the size, so the file must have exactly this size.
        if n != declared:
            tmp.unlink(missing_ok=True)
            raise OSError(f"truncated: {n} of {declared} bytes for {t.filename}")
    elif t.nbytes and n < t.nbytes * _MIN_SIZE_FRACTION:
        # The server did not tell the size, so compare with the expected size.
        tmp.unlink(missing_ok=True)
        raise OSError(f"truncated: {n} bytes, expected about {t.nbytes} for {t.filename}")

    tmp.replace(dest)
    return t, "ok", n


def download(
    tiles: list[Tile],
    workers: int = 6,
    root: Path | None = None,
    max_mbps: float | None = None,
) -> dict:
    """Download many tiles at the same time into data/raw/dem/<state>/.

    Files that already exist are skipped, so an interrupted download can simply be started
    again. If a tile fails, a message is shown and the others continue.
    """
    root = root or _raw_dem_dir()
    global _limiter
    _limiter = _RateLimiter(max_mbps * 1_000_000 / 8 if max_mbps else None)
    stats = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0}
    total = len(tiles)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_download_one, t, root): t for t in tiles}
        for i, fut in enumerate(as_completed(futs), 1):
            t = futs[fut]
            try:
                _, status, n = fut.result()
                stats[status] += 1
                stats["bytes"] += n
            except Exception as exc:  # noqa: BLE001 - one bad tile must not stop the run
                stats["fail"] += 1
                print(f"  FAIL {t.state} {t.tile_id}: {exc}", flush=True)
            if i % 50 == 0 or i == total:
                done = stats["bytes"] / 2**30
                print(
                    f"  {i}/{total}  ok={stats['ok']} skip={stats['skip']} "
                    f"fail={stats['fail']}  {done:.1f} GiB",
                    flush=True,
                )
    return stats


# ------------------------------------------------------------------- tide gauges


def _raw_dir(*parts: str) -> Path:
    """A folder inside data/raw/. It is created if it does not exist."""
    d = ROOT / "data" / "raw"
    for p in parts:
        d = d / p
    d.mkdir(parents=True, exist_ok=True)
    return d


def acquire_gauges() -> Path:
    """Download the tide gauges and their mean water levels from PEGELONLINE.

    Saved with the date in the file name, because the authority updates the values from time
    to time.
    """
    cfg = load("sealevel_sources")["gauges"]
    query = urllib.parse.urlencode(
        {
            "waters": ",".join(cfg["waters"]),
            "includeTimeseries": "true",
            "includeCurrentMeasurement": "false",
            "includeCharacteristicValues": "true",
        }
    )
    stamp = time.strftime("%Y-%m-%d")
    dest = _raw_dir("tide_gauges") / f"pegelonline_stations_{stamp}.json"
    payload = _fetch(f"{cfg['api']}?{query}", cache=dest)
    json.loads(payload.decode("utf-8"))  # stops here if the answer is an error page
    return dest


# --------------------------------------------------------- sea-level projections (AR6)


class RangeNotSupported(RuntimeError):
    """The server cannot send parts of a file and would send all of it."""


# A request for a part of a file: 60 seconds at most, up to 8 attempts.
_RANGE_TIMEOUT = 60
_RANGE_RETRIES = 8


class _HTTPRangeFile(io.RawIOBase):
    """Reads parts of a large file on a server as if it were a file on this computer.

    The IPCC data is stored in ZIP files of 8-9 GB, but only a few files inside are needed.
    With this class only those are downloaded. If a request fails or hangs, it is repeated.
    """

    def __init__(self, url: str):
        """Ask the server for the size of the file."""
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            self.url = resp.geturl()
            self.size = int(resp.headers["Content-Length"])
        self.pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self.pos, 2: self.size}[whence]
        self.pos = base + offset
        return self.pos

    def readinto(self, buf) -> int:
        if self.pos >= self.size or len(buf) == 0:
            return 0
        end = min(self.pos + len(buf), self.size) - 1
        want = end - self.pos + 1
        req = urllib.request.Request(
            self.url, headers={"Range": f"bytes={self.pos}-{end}", "User-Agent": USER_AGENT}
        )
        for attempt in range(_RANGE_RETRIES):
            try:
                with urllib.request.urlopen(req, timeout=_RANGE_TIMEOUT) as resp:
                    if resp.status != 206:
                        raise RangeNotSupported(
                            f"server ignored the Range header (HTTP {resp.status}); refusing"
                        )
                    data = resp.read()
                if len(data) != want:
                    raise OSError(f"short range read: {len(data)} of {want} bytes")
                break
            except RangeNotSupported:
                raise
            except (OSError, http.client.HTTPException) as exc:
                if attempt == _RANGE_RETRIES - 1:
                    raise
                wait = min(120, 5 * 2**attempt)
                print(f"    range retry {attempt + 1} in {wait}s: {exc}", flush=True)
                time.sleep(wait)
        buf[: len(data)] = data
        self.pos += len(data)
        return len(data)


def _ar6_members() -> list[tuple[str, str, str, str]]:
    """List all projection files to download, as chosen in config/sealevel_sources.yml."""
    cfg = load("sealevel_sources")["ar6"]
    out = []
    for variant, levels in cfg["extract"].items():
        root = cfg["archives"][variant].removesuffix(".zip")
        for confidence, scenarios in levels.items():
            for scenario in scenarios:
                member = cfg["member"].format(
                    archive_root=root,
                    subdir=cfg["subdir"][variant],
                    confidence=confidence,
                    scenario=scenario,
                )
                out.append((variant, confidence, scenario, member))
    return out


def acquire_ar6() -> list[Path]:
    """Download the AR6 projection files into data/raw/sealevel/ar6/.

    The files cover the whole world and stay unchanged. The values for the German coast are
    picked out later. Files that already exist are skipped.
    """
    import zipfile

    cfg = load("sealevel_sources")["ar6"]
    record = json.loads(_fetch(cfg["record"]).decode("utf-8"))
    urls = {f["key"]: f["links"]["self"] for f in record["files"]}

    written = []
    for variant, _confidence, _scenario, member in _ar6_members():
        dest = _raw_dir("sealevel", "ar6", variant) / member.rsplit("/", 1)[-1]
        if dest.exists() and dest.stat().st_size > 0:
            print(f"  skip {variant}/{dest.name}", flush=True)
            written.append(dest)
            continue
        # Open the archive again for every file, because its download link expires.
        archive = _HTTPRangeFile(urls[cfg["archives"][variant]])
        with zipfile.ZipFile(io.BufferedReader(archive, buffer_size=2 << 20)) as z:
            info = z.getinfo(member)
            print(
                f"  {variant}/{dest.name}  ({info.file_size / 2**20:.0f} MB)", flush=True
            )
            tmp = dest.with_suffix(dest.suffix + ".part")
            with z.open(member) as src, open(tmp, "wb") as fh:
                while True:
                    chunk = src.read(2 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
        tmp.replace(dest)
        written.append(dest)
    return written


# ------------------------------------------------------------- OpenStreetMap requests


def _region_overpass(region: str, block: str, stem: str) -> Path:
    """Request OpenStreetMap data for one region, with the query of a settings block."""
    cfg = load("prototype")
    return _bounds_overpass(cfg["regions"][region]["bounds"], region, block, stem,
                            float(cfg[block].get("margin_deg", 0.0)))


def _bounds_overpass(bounds, name: str, block: str, stem: str, margin_deg: float) -> Path:
    """Request OpenStreetMap data inside ``bounds`` (EPSG:25832) and save the answer.

    If the same request was made before, the saved file is used, whatever its date. This way
    a new run works with the same data. Delete the file to get the current state.
    """
    import geopandas as gpd
    from shapely.geometry import box

    qcfg = load("prototype")[block]
    left, bottom, right, top = bounds
    w, s, e, n = gpd.GeoSeries([box(left, bottom, right, top)], crs=analysis_crs()).to_crs(
        "EPSG:4326"
    ).total_bounds
    mg = margin_deg
    query = qcfg["query"].format(s=s - mg, w=w - mg, n=n + mg, e=e + mg)
    stamp = time.strftime("%Y-%m-%d")
    # A short code of the query is part of the name, so a changed query gives a new file.
    qhash = hashlib.sha1(query.encode("utf-8")).hexdigest()[:8]
    existing = sorted(_raw_dir(block).glob(f"{stem}_{name}_*_{qhash}.json"))
    if existing and existing[-1].stat().st_size > 0:
        return existing[-1]
    dest = _raw_dir(block) / f"{stem}_{name}_{stamp}_{qhash}.json"
    payload = _fetch(qcfg["overpass_url"], data=query.encode("utf-8"), cache=dest)
    json.loads(payload.decode("utf-8"))
    return dest


def acquire_structures(region: str) -> Path:
    """Download locks, sluices, weirs, storm-surge barriers and docks of a region."""
    return _region_overpass(region, "structures", "osm_hydraulic_structures")


def acquire_facilities(group: str = "northern_germany") -> Path:
    """Download the critical facilities (hospitals, fire stations, substations, ...).

    The area is larger than the study area, because the nearest hospital can lie inland.
    """
    cfg = load("prototype")
    regions = cfg["groups"][group]["regions"]
    b = [cfg["regions"][r]["bounds"] for r in regions]
    m = float(cfg["infrastructure"]["margin_m"])
    bounds = (min(x[0] for x in b) - m, min(x[1] for x in b) - m,
              max(x[2] for x in b) + m, max(x[3] for x in b) + m)
    return _bounds_overpass(bounds, group, "infrastructure", "osm_facilities", 0.0)


def acquire_osm_extracts(refresh: bool = False) -> list[Path]:
    """Download the complete OpenStreetMap data of the five states (about 1.2 GB).

    Used for the roads and the dikes. The file date is set to the date of the data.
    """
    import email.utils
    import os
    import urllib.request

    cfg = load("prototype")["network"]
    out = ROOT / cfg["extract_dir"]
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for state in cfg["states"]:
        dest = out / f"{state}-latest.osm.pbf"
        if dest.exists() and dest.stat().st_size > 0 and not refresh:
            paths.append(dest)
            continue
        url = cfg["extract_url"].format(state=state)
        part = dest.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(part, "wb") as fh:
            while chunk := r.read(1 << 20):
                fh.write(chunk)
            stamp = r.headers.get("Last-Modified")
        part.replace(dest)
        if stamp:
            t = email.utils.parsedate_to_datetime(stamp).timestamp()
            os.utime(dest, (t, t))
        paths.append(dest)
    return paths


def acquire_population(refresh: bool = False) -> Path:
    """Download the census 2022: inhabitants per cell of 100 x 100 m."""
    cfg = load("prototype")["population"]
    dest = ROOT / load("paths")["inputs"]["population"]
    if dest.exists() and dest.stat().st_size > 0 and not refresh:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = _fetch(cfg["url"])
    if not payload.startswith(b"PK"):
        raise OSError(f"{cfg['url']}: not a ZIP file ({len(payload)} bytes)")
    dest.write_bytes(payload)
    return dest


def acquire_water_areas(region: str) -> Path:
    """Download lakes, lagoons, inlets and river surfaces of a region."""
    return _region_overpass(region, "water_areas", "osm_water_areas")


def acquire_coastline(region: str) -> Path:
    """Download the coastline of a region."""
    return _region_overpass(region, "coastline", "osm_coastline")


def coastline_lines(snapshot: Path):
    """The coastline as lines in EPSG:25832. Their direction matters, see connect.sea_mask."""
    import geopandas as gpd

    lines = _overpass_lines("", "", snapshot)
    return list(gpd.GeoSeries(lines, crs="EPSG:4326").to_crs(analysis_crs()).values)


# --------------------------------------------------------------------------- dikes


def acquire_dikes(refresh: bool = False) -> dict[str, Path]:
    """Download the official dike lines of the states into data/raw/dikes/<state>/.

    The sources are listed in config/prototype.yml under ``dikes``.
    """
    out = {}
    for state, src in load("prototype")["dikes"]["sources"].items():
        ext = ".zip" if src.get("member") else ".geojson"
        existing = sorted(_raw_dir("dikes", state).glob(f"dikes_{state}_*{ext}"))
        if existing and existing[-1].stat().st_size > 0 and not refresh:
            out[state] = existing[-1]
            continue
        dest = _raw_dir("dikes", state) / f"dikes_{state}_{time.strftime('%Y-%m-%d')}{ext}"
        # Write to disk piece by piece: the file of Schleswig-Holstein is 6.8 GB large.
        part = dest.with_suffix(dest.suffix + ".part")
        req = urllib.request.Request(src["url"], headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp, open(part, "wb") as f:
            head = resp.read(64)
            if not _looks_like_payload(head, "zip" if ext == ".zip" else "json"):
                raise RuntimeError(f"{state}: dike download is not a {ext} file ({src['url']})")
            f.write(head)
            while chunk := resp.read(1 << 20):
                f.write(chunk)
        part.replace(dest)
        print(f"    {state}: {dest.stat().st_size / 1e6:.1f} MB -> {dest.name}", flush=True)
        out[state] = dest
    return out


def dike_lines():
    """All official dike lines in one table (EPSG:25832).

    Columns: state, name, kind (the German name of the dike type) and height in m NHN where
    the state publishes it.
    """
    import geopandas as gpd
    import pandas as pd

    cfg = load("prototype")["dikes"]["sources"]
    parts = []
    for state, path in acquire_dikes().items():
        src = cfg[state]
        target = f"/vsizip/{path.as_posix()}/{src['member']}" if src.get("member") else path
        g = gpd.read_file(target, layer=src.get("layer"))
        if src.get("crs"):
            g = g.set_crs(src["crs"], allow_override=True)
        # Not every state publishes all three columns.
        height = float("nan")
        if src.get("height"):
            height = pd.to_numeric(g[src["height"]], errors="coerce")
        parts.append(gpd.GeoDataFrame({
            "state": state,
            "name": g[src["name"]] if src.get("name") else None,
            "kind": g[src["kind"]] if src.get("kind") else None,
            "height_m": height,
        }, geometry=g.geometry.values, crs=g.crs).to_crs(analysis_crs()))
    lines = pd.concat(parts, ignore_index=True)
    return lines[lines.geometry.notna() & ~lines.geometry.is_empty]


def osm_dike_lines(refresh: bool = False):
    """All dikes in OpenStreetMap (EPSG:25832).

    The official lines leave out many smaller dikes. For the variant "Dikes removed", these
    are needed as well. The result is saved, so the large OpenStreetMap files
    are read only once.
    """
    import geopandas as gpd
    import pandas as pd
    import pyogrio

    cfg = load("prototype")["dikes"]["removal"]
    dest = ROOT / cfg["osm_cache"]
    if dest.exists() and not refresh:
        return gpd.read_file(dest, layer="dykes")
    pyogrio.set_gdal_config_options({"OSM_CONFIG_FILE": str(ROOT / "config" / "osmconf.ini"),
                                     "OSM_USE_CUSTOM_INDEXING": "YES"})
    tag = f"%\"man_made\"=>\"{cfg['osm_man_made']}\"%"
    parts = []
    for pbf in acquire_osm_extracts():
        df = pyogrio.read_dataframe(pbf, layer="lines", where=f"other_tags LIKE '{tag}'",
                                    columns=["osm_id", "name"])
        print(f"    {pbf.name}: {len(df):,} OSM dikes", flush=True)
        parts.append(df)
    g = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs="EPSG:4326")
    g = g.drop_duplicates("osm_id").to_crs(analysis_crs())
    g = g[g.geometry.notna() & ~g.geometry.is_empty].reset_index(drop=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    g.to_file(dest, layer="dykes", driver="GPKG")
    print(f"    {len(g):,} OSM dikes, {g.length.sum() / 1000:,.0f} km -> {dest}", flush=True)
    return g
