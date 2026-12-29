"""The command line.

    python -m slr.cli --help                                shows all commands
    python -m slr.cli acquire-dem --dry-run                 shows the size of the download
    python -m slr.cli prototype --group northern_germany    runs the 10 m model

Each command reads its options and calls the function that does the work. All commands are
listed in ``main`` at the end of this file.
"""

from __future__ import annotations

import argparse


def run_acquire_dem(
    states: str | None,
    buffer_km: float | None,
    dry_run: bool,
    workers: int,
    max_mbps: float | None = None,
    extend: bool = False,
) -> None:
    """Find all terrain tiles in the study area and download them.

    ``extend`` first makes the area larger where the last run reached the end of the terrain.
    ``dry_run`` only lists the tiles and their size.
    """
    from slr import acquire

    if extend:
        ext, added = acquire.coverage_extension()
        print(f"Coverage extension: +{added:.0f} km2 -> {ext}")
    wanted = [s.strip().upper() for s in states.split(",")] if states else None
    tiles = acquire.manifest(states=wanted, buffer_km=buffer_km)
    path = acquire.write_manifest(tiles)

    by_state: dict[str, list] = {}
    for t in tiles:
        by_state.setdefault(t.state, []).append(t)

    print(f"Manifest: {path}")
    total = 0
    for st, group in sorted(by_state.items()):
        nbytes = sum(t.nbytes for t in group)
        total += nbytes
        print(f"  {st}  {len(group):>6} files  ~{nbytes / 2**30:8.1f} GiB")
    print(f"  {'TOTAL':<4} {len(tiles):>6} files  ~{total / 2**30:8.1f} GiB")

    if dry_run:
        print("\n--dry-run: nothing downloaded.")
        return
    acquire.download(tiles, workers=workers, max_mbps=max_mbps)


def run_convert_dem(states: str | None, workers: int, verify: bool) -> None:
    """Turn the delivered terrain tiles into one format (GeoTIFF) in data/interim/dem/.

    The original files in data/raw/ are never changed. Delete them only after this step has
    run and the check at the end has passed.
    """
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from slr import dem
    from slr.config import ROOT, analysis_crs, load

    cfg = load("dem_sources")["states"]
    wanted = [s.strip().upper() for s in states.split(",")] if states else list(cfg)
    raw_root = ROOT / "data" / "raw" / "dem"
    out_root = ROOT / "data" / "interim" / "dem"

    # 1. Unpack the states that come as ZIP files (Hamburg and Bremen).
    for st in wanted:
        if cfg[st].get("archive") != "zip":
            continue
        for zp in sorted((raw_root / st).glob("*.zip")):
            marker = out_root / st / "_unpacked" / zp.stem
            if marker.exists():
                continue
            print(f"Unpacking {st}/{zp.name} ...")
            _unpack(zp, marker)

    # 2. Reproject GeoTIFFs that use another coordinate system than the model (here MV).
    for st in wanted:
        if cfg[st]["format"] != "tif" or cfg[st]["crs"] == analysis_crs():
            continue
        srcs = sorted((raw_root / st).glob("*.tif"))
        todo = [(s, out_root / st / s.name) for s in srcs if not (out_root / st / s.name).exists()]
        if todo:
            print(f"Reprojecting {len(todo)} {st} tiles to the analysis grid (void rule applied)",
                  flush=True)
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(dem.reproject_with_void_rule, s, d, st): s for s, d in todo}
                for i, fut in enumerate(as_completed(futs), 1):
                    try:
                        fut.result()
                    except Exception as exc:  # noqa: BLE001 - one bad tile must not stop the run
                        print(f"  FAIL {st} {futs[fut].name}: {exc}", flush=True)
                    if i % 200 == 0 or i == len(todo):
                        print(f"  {i}/{len(todo)}", flush=True)

    # 3. Some GeoTIFFs name a wrong "no data" value. They get a corrected copy (Hamburg).
    for st in wanted:
        if cfg[st]["format"] != "tif" or not cfg[st].get("nodata_repair", False):
            continue
        srcs = sorted((out_root / st / "_unpacked").rglob("*.tif"))
        todo = [(s, out_root / st / s.name) for s in srcs if not (out_root / st / s.name).exists()]
        if todo:
            print(f"Repairing nodata header on {len(todo)} {st} tiles "
                  f"(declared value matches no cells; see config/dem_sources.yml)")
            for i, (s, d) in enumerate(todo, 1):
                dem.normalise_nodata(s, st, d)
                if i % 200 == 0 or i == len(todo):
                    print(f"  {i}/{len(todo)}")

    # 4. Text files with x, y and height on each line become GeoTIFFs.
    jobs = []
    for st in wanted:
        if cfg[st]["format"] != "xyz":
            continue
        roots = [raw_root / st, out_root / st / "_unpacked"]
        for root in roots:
            for src in sorted(root.rglob("*.xyz")) if root.exists() else []:
                dest = out_root / st / (src.stem + ".tif")
                if not dest.exists():
                    jobs.append((st, src, dest, cfg[st]["crs"]))

    if not jobs:
        print("Nothing to convert (XYZ states already done, or not downloaded yet).")
        return

    print(f"Converting {len(jobs)} XYZ tiles -> COG with {workers} worker processes", flush=True)
    src_bytes = out_bytes = 0
    done = failed = 0
    # Several processes at once, because reading text files keeps the processor busy.
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(dem.xyz_to_cog, s, d, c): (st, s, d) for st, s, d, c in jobs}
        for i, fut in enumerate(as_completed(futs), 1):
            st, src, dest = futs[fut]
            try:
                fut.result()
                src_bytes += src.stat().st_size
                out_bytes += dest.stat().st_size
                done += 1
            except Exception as exc:  # noqa: BLE001 - one bad tile must not stop the run
                failed += 1
                print(f"  FAIL {st} {src.name}: {exc}")
            if i % 100 == 0 or i == len(jobs):
                saved = 1 - out_bytes / src_bytes if src_bytes else 0
                print(
                    f"  {i}/{len(jobs)}  ok={done} fail={failed}  "
                    f"{src_bytes / 2**30:.1f} -> {out_bytes / 2**30:.1f} GiB ({saved:.0%} saved)",
                    flush=True,
                )

    if verify and done:
        print("\nVerifying a sample round-trip (z values must match exactly)...")
        _verify_sample(jobs)


def _unpack(zip_path, dest) -> None:
    """Unpack one ZIP file. A temporary name makes sure that no half-unpacked folder is used."""
    import zipfile

    tmp = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(tmp)
    tmp.replace(dest)


def _verify_sample(jobs, n: int = 5) -> None:
    """Read a few converted tiles again and stop if any height has changed."""
    import random

    import numpy as np
    import rasterio

    from slr import dem

    for st, src, dest, _crs in random.sample(jobs, min(n, len(jobs))):
        _x, _y, z, rejected = dem.read_xyz(src)
        with rasterio.open(dest) as ds:
            a = ds.read(1)
        v = a[a != dem.XYZ_NODATA]
        same = np.array_equal(np.sort(v), np.sort(z.astype(np.float32)))
        print(
            f"  {st} {src.name}: {len(z):,} pts, {rejected} non-numeric lines "
            f"stripped, z identical: {same}"
        )
        if not same:
            raise SystemExit(f"CONVERSION ALTERED DATA in {dest} -- do not delete the raw tile")


def run_acquire_gauges(reuse_snapshot: bool = False) -> None:
    """Download the tide gauges and work out today's water level at each of them.

    Writes the gauges that are used and a list of the excluded ones with the reason to
    data/interim/tide_gauges/. With ``reuse_snapshot`` nothing is downloaded: the newest file
    already on disk is used.
    """
    from slr import acquire, sealevel
    from slr.config import ROOT

    if reuse_snapshot:
        snaps = sorted((ROOT / "data" / "raw" / "tide_gauges").glob("pegelonline_stations_*.json"))
        if not snaps:
            raise SystemExit("no PEGELONLINE snapshot in data/raw/tide_gauges/")
        snap = snaps[-1]
    else:
        snap = acquire.acquire_gauges()
    print(f"Snapshot: {snap}")
    gdf, excluded = sealevel.gauge_base_levels(snap)

    out_dir = ROOT / "data" / "interim" / "tide_gauges"
    out_dir.mkdir(parents=True, exist_ok=True)
    gdf.to_file(out_dir / "base_levels.gpkg", driver="GPKG")
    gdf.drop(columns="geometry").to_csv(out_dir / "base_levels.csv", index=False)

    import pandas as pd

    pd.DataFrame(excluded).to_csv(out_dir / "excluded.csv", index=False)

    print(f"\nKept {len(gdf)} gauges -> {out_dir / 'base_levels.gpkg'}")
    for regime, grp in gdf.groupby("regime"):
        stat = grp["statistic"].iloc[0]
        print(
            f"  {regime:<9} {len(grp):>3} gauges, {stat}: "
            f"{grp['base_level_m'].min():.2f} .. {grp['base_level_m'].max():.2f} m NHN"
        )
    reasons = pd.DataFrame(excluded)["reason"].str.split(":").str[0].value_counts()
    print(f"Excluded {len(excluded)} (see excluded.csv):")
    for reason, n in reasons.items():
        print(f"  {n:>4}  {reason}")


def run_acquire_ar6() -> None:
    """Download the sea-level projections of the IPCC report AR6."""
    from slr import acquire

    files = acquire.acquire_ar6()
    total = sum(f.stat().st_size for f in files)
    print(f"\n{len(files)} AR6 files, {total / 2**30:.2f} GiB in data/raw/sealevel/ar6/")


def run_acquire_dikes(refresh: bool) -> None:
    """Download the official dike lines of the states."""
    from slr import acquire

    acquire.acquire_dikes(refresh=refresh)
    lines = acquire.dike_lines()
    km = (lines.length.groupby(lines["state"]).sum() / 1000).round(0)
    print(f"\n{len(lines)} dike features: " + ", ".join(f"{s} {k:.0f} km" for s, k in km.items()))


def run_atlas(group: str, port: int, open_browser: bool = True, host: str = "127.0.0.1") -> None:
    """Start the web server for the High Tide Atlas.

    The atlas cannot be opened by double-clicking the file: browsers do not let a page read
    the pixels of image files on the disk.

    ``host`` 127.0.0.1 means that only this computer can open the page. The public website
    uses 0.0.0.0 inside its container (see deploy/).
    """
    import functools
    import http.server
    import threading
    import webbrowser

    from slr.config import ROOT, load

    out = ROOT / load("prototype")["atlas"]["out_dir"].format(group=group)
    if not (out / "atlas.json").exists():
        raise SystemExit(f"No atlas at {out}. Run: python -m slr.cli atlas-build --group {group}")

    import re
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from slr.atlas import DynamicTiles

    dynamic = DynamicTiles(group)
    dyn_path = re.compile(r"^/dyn/([a-z0-9_]+)/(\d+)/(\d+)/(\d+)\.png$")

    class Server(http.server.ThreadingHTTPServer):
        # 24 fixed threads. Each one keeps its raster files open, so the next tile is fast.
        # A new thread for every request would have to open the files again each time.
        pool = ThreadPoolExecutor(max_workers=24, thread_name_prefix="tiles")

        def process_request(self, request, client_address):
            self.pool.submit(self.process_request_thread, request, client_address)

    class Handler(http.server.SimpleHTTPRequestHandler):
        # Keep the connection open, so the browser does not open a new one for every tile.
        protocol_version = "HTTP/1.1"
        timeout = 20  # close a connection that has been idle for this many seconds
        extensions_map = {
            **http.server.SimpleHTTPRequestHandler.extensions_map,
            ".html": "text/html; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".pmtiles": "application/octet-stream",
        }

        def send_range(self) -> bool:
            """Send only the requested part of a file. The background map is one large file, of
            which the browser reads small pieces. Returns False if no valid part was asked for."""
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
            path = Path(self.translate_path(self.path))
            if not m or not path.is_file() or m.group(1) == m.group(2) == "":
                return False
            size = path.stat().st_size
            if m.group(1) == "":  # the last n bytes
                start, end = max(0, size - int(m.group(2))), size - 1
            else:
                start = int(m.group(1))
                end = min(size - 1, int(m.group(2))) if m.group(2) else size - 1
            if start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
            with open(path, "rb") as f:
                f.seek(start)
                body = f.read(end - start + 1)
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(str(path)))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)
            return True

        def do_GET(self):
            # /dyn/<layer>/<z>/<x>/<y>.png is drawn right now from the model results (zoom 13
            # and up). Everything else is a normal file. 204 means the tile is empty.
            hit = dyn_path.match(self.path.split("?")[0])
            if not hit:
                if "Range" in self.headers and self.send_range():
                    return None
                return super().do_GET()
            name, z, x, y = hit.group(1), *(int(v) for v in hit.groups()[1:])
            try:
                png = dynamic.render(name, z, x, y)
            except Exception as exc:  # noqa: BLE001 - one bad tile must not stop the server
                self.send_error(500, str(exc)[:200])
                return
            if png is None:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.end_headers()
            self.wfile.write(png)

        def end_headers(self):
            # Tell the browser to check for a new version every time. Otherwise it keeps the
            # old page after the atlas has been rebuilt.
            self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def log_message(self, *args):  # print nothing: there are thousands of tile requests
            pass

    handler = functools.partial(Handler, directory=str(out))
    with Server((host, port), handler) as srv:
        url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}/"
        print(f"High Tide Atlas ({group}): {url}   (Ctrl+C to stop)", flush=True)
        if open_browser:
            threading.Timer(0.5, webbrowser.open, args=(url,)).start()
        srv.serve_forever()


def run_figures() -> None:
    """Draw all thesis figures."""
    from slr.figures import build_all

    build_all()


def main() -> None:
    """Set up all commands, read what was typed and run the matching function."""
    parser = argparse.ArgumentParser(prog="slr")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("figures", help="Draw all thesis figures")

    a = sub.add_parser("acquire-dem", help="Download state DGM1 tiles inside the coastal AOI")
    a.add_argument("--states", help="Comma-separated subset, e.g. SH,NI. Default: all.")
    a.add_argument("--buffer-km", type=float, help="Override aoi.buffer_km from dem_sources.yml")
    a.add_argument("--dry-run", action="store_true", help="Resolve and size the manifest only")
    a.add_argument(
        "--extend",
        action="store_true",
        help="First grow the AOI inland where the last run reached the end of the terrain "
        "(aoi.extension in dem_sources.yml); repeat after each rerun until nothing is added.",
    )
    a.add_argument("--workers", type=int, default=6)
    a.add_argument(
        "--max-mbps",
        type=float,
        help="Cap total download speed (Mbit/s). Saturating the line fills the router "
        "queue and pushes ping past a second, which makes browsing and games unusable. "
        "Leave roughly a third of the line free.",
    )

    ag = sub.add_parser(
        "acquire-gauges", help="Snapshot PEGELONLINE tide gauges and derive base water levels"
    )
    ag.add_argument(
        "--reuse-snapshot",
        action="store_true",
        help="Rebuild from the newest snapshot in data/raw/tide_gauges/, download nothing",
    )
    sub.add_parser("acquire-ar6", help="Extract IPCC AR6 sea-level projection files")
    ad = sub.add_parser("acquire-dikes", help="Download the official dike lines per state")
    ad.add_argument("--refresh", action="store_true", help="Fetch again even if on disk")

    pr = sub.add_parser(
        "prototype", help="Run a region, or a group of compartments, through all scenarios"
    )
    pr.add_argument("--region", help="Run a single compartment, e.g. weser_bremen")
    pr.add_argument("--group", help="Run every compartment of a group, e.g. northern_germany")
    pr.add_argument("--force", action="store_true", help="Re-run compartments already done")
    gs = sub.add_parser("gap-sensitivity",
                        help="Results for other gap-repair widths -> docs/gap-sensitivity-*.md")
    gs.add_argument("--group", default="northern_germany")
    gs.add_argument("--region", action="append", help="Only these compartments (repeatable)")
    un = sub.add_parser("uncertainty",
                        help="Flooding probability from input errors -> docs/uncertainty-*.md")
    un.add_argument("--group", default="northern_germany")
    un.add_argument("--region", action="append", help="Only these compartments (repeatable)")

    de = sub.add_parser("detail", help="Run a 1 m detail window, or 1 m for whole compartments")
    de.add_argument("--window", help="A window of config detail.windows")
    de.add_argument("--coast", action="store_true",
                    help="Whole compartments, the layers of detail.coast (resumable)")
    de.add_argument("--region", help="With --coast: one compartment only")
    de.add_argument("--borders", action="store_true",
                    help="With --coast: only let the water cross the compartment borders")
    de.add_argument("--group", default="northern_germany")

    dr = sub.add_parser("detail-resolution",
                        help="1 m against 10 m on the same cells -> docs/resolution-*.md")
    dr.add_argument("--group", default="northern_germany")

    ad_ = sub.add_parser("atlas-detail", help="Tile the finished 1 m detail windows into the atlas")
    ad_.add_argument("--group", default="northern_germany")
    ad_.add_argument("--workers", type=int, default=4)

    ap = sub.add_parser("atlas-prepare",
                        help="Rasters for the map server's zoom 13+ tiles (runs that predate it)")
    ap.add_argument("--group", default="northern_germany")


    abm = sub.add_parser("atlas-basemap",
                         help="Cut the Protomaps background map for the atlas (one PMTiles file)")
    abm.add_argument("--group", default="northern_germany")
    abm.add_argument("--dry-run", action="store_true", help="Report tile count and size only")

    ab = sub.add_parser("atlas-build", help="Combine a group's compartments into one tiled map")
    ab.add_argument("--group", default="northern_germany")
    ab.add_argument("--only", help="Comma-separated layer ids to re-tile (viewer always rebuilt)")
    ab.add_argument("--partial", action="store_true",
                    help="Use only the compartments finished so far (preview)")

    asum = sub.add_parser("atlas-summary", help="Area figures per scenario -> docs/results-*.md")
    asum.add_argument("--group", default="northern_germany")

    inf = sub.add_parser("infrastructure",
                         help="Critical facilities per scenario -> outputs/infrastructure/")
    inf.add_argument("--group", default="northern_germany")
    nw = sub.add_parser("network", help="Road network and accessibility -> outputs/network/")
    nw.add_argument("--group", default="northern_germany")
    nw.add_argument("--step", choices=["roads", "graph", "access", "all"], default="all")

    at = sub.add_parser("atlas", help="Open the group map viewer in the browser")
    at.add_argument("--group", default="northern_germany")
    at.add_argument("--port", type=int, default=8766)
    at.add_argument("--host", default="127.0.0.1",
                    help="Address to listen on (0.0.0.0 in the Docker container, deploy/)")
    at.add_argument("--no-browser", dest="browser", action="store_false")

    c = sub.add_parser("convert-dem", help="Convert delivered ASCII XYZ tiles to COG")
    c.add_argument("--states", help="Comma-separated subset. Default: all XYZ states.")
    c.add_argument("--workers", type=int, default=4)
    c.add_argument(
        "--no-verify",
        dest="verify",
        action="store_false",
        help="Skip the sample round-trip check. Do not skip it before deleting raw tiles.",
    )

    args = parser.parse_args()
    if args.command == "figures":
        run_figures()
    elif args.command == "acquire-dem":
        run_acquire_dem(
            args.states, args.buffer_km, args.dry_run, args.workers, args.max_mbps, args.extend
        )
    elif args.command == "atlas-build":
        from slr import atlas

        atlas.build(args.group, args.only.split(",") if args.only else None, args.partial)
    elif args.command == "detail":
        from slr import prototype

        if args.coast and args.borders:
            prototype.coast_borders(args.group)
        elif args.coast:
            prototype.run_coast(args.group, args.region)
        elif args.window:
            prototype.run_detail(args.window)
        else:
            raise SystemExit("detail: give --window NAME or --coast")
    elif args.command == "detail-resolution":
        from slr import prototype

        print(f"-> {prototype.resolution_comparison(args.group)}")
    elif args.command == "atlas-detail":
        from slr import atlas

        atlas.build_detail(args.group, args.workers)
    elif args.command == "atlas-basemap":
        from slr import atlas

        atlas.build_basemap(args.group, args.dry_run)
    elif args.command == "atlas-prepare":
        from slr import atlas

        atlas.prepare_dynamic(args.group)
    elif args.command == "atlas":
        run_atlas(args.group, args.port, args.browser, args.host)
    elif args.command == "atlas-summary":
        from slr import atlas

        atlas.summarise(args.group)
    elif args.command == "gap-sensitivity":
        from slr import prototype

        print(f"-> {prototype.gap_sensitivity(args.group, args.region)}")
    elif args.command == "uncertainty":
        from slr import prototype

        print(f"-> {prototype.uncertainty(args.group, args.region)}")
    elif args.command == "infrastructure":
        from slr import exposure

        print(f"-> {exposure.facility_status(args.group)}")
    elif args.command == "network":
        from slr import network

        network.run(args.group, args.step)
    elif args.command == "prototype":
        from slr import prototype

        if args.group:
            prototype.run_group(args.group, force=args.force)
        elif args.region:
            prototype.run(args.region)
        else:
            parser.error("prototype needs --group or --region")
    elif args.command == "acquire-gauges":
        run_acquire_gauges(reuse_snapshot=args.reuse_snapshot)
    elif args.command == "acquire-ar6":
        run_acquire_ar6()
    elif args.command == "acquire-dikes":
        run_acquire_dikes(args.refresh)
    elif args.command == "convert-dem":
        run_convert_dem(args.states, args.workers, args.verify)


if __name__ == "__main__":
    main()
