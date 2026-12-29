"""Send the code and the data of the atlas to the server.

    python deploy/upload.py --host user@server              code and all 10 m results (~20 GB)
    python deploy/upload.py --host user@server --with-1m    also the 1 m results (~50 GB more)
    python deploy/upload.py --host user@server --dry-run    only show what would be sent
    python deploy/upload.py --host user@server --only code  only the code
    python deploy/upload.py --host user@server --limit 2    at most 2 MB/s

The files go to the folder ~/atlas on the server. Files that are already there are skipped, so an
interrupted upload can be started again. See deploy/README.md for the SSH key.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from slr.config import ROOT, load  # noqa: E402

# The server (set with --host) and the folder on it.
HOST = ""
DEST = "atlas"
GROUP = "northern_germany"
# On Windows, use the programs of Windows itself. Only they know the saved SSH key.
_WIN = Path(r"C:\Windows\System32")
SSH = str(_WIN / "OpenSSH" / "ssh.exe") if (_WIN / "OpenSSH" / "ssh.exe").exists() else "ssh"
TAR = str(_WIN / "tar.exe") if (_WIN / "tar.exe").exists() else (shutil.which("tar") or "tar")


def rel(paths) -> list[str]:
    """Paths relative to the project folder, sorted. Folders are left out."""
    return sorted({p.relative_to(ROOT).as_posix() for p in paths if p.is_file()})


def parts(with_1m: bool) -> list[tuple[str, list[str]]]:
    """The files to send, in parts: code, atlas, inputs, then one part per compartment."""
    from slr.sealevel import ar6_file

    cfg = load("prototype")
    regions = cfg["groups"][GROUP]["regions"]
    portal = ROOT / "src" / "slr" / "portal"
    out = [("code", rel([*(ROOT / "src").rglob("*.py"), *portal.glob("*"),
                         *(ROOT / "config").glob("*.yml"), ROOT / "pyproject.toml",
                         *(ROOT / "deploy").glob("*")]))]
    out.append(("atlas", rel((ROOT / cfg["atlas"]["out_dir"].format(group=GROUP)).rglob("*"))))
    ar6 = {ar6_file(s["ar6"]["scenario"], s["ar6"]["confidence"])
           for s in cfg["scenarios"] if s.get("ar6")}
    out.append(("inputs", rel([
        ROOT / cfg["network"]["out_dir"].format(group=GROUP) / "cells.npz",
        ROOT / cfg["population"]["raster"],
        ROOT / load("paths")["inputs"]["tide_gauges"],
        *ar6])))
    for region in regions:
        g = ROOT / cfg["web"]["out_dir"].format(region=region)
        files = [g / "web" / "manifest.json"]
        files += [g / "geotiff" / n
                  for n in ("_masks.tif", "_terrain.tif", "_threshold__closed.tif")]
        files += [*(g / "geotiff").glob("*_depth.tif"), *(g / "geotiff").glob("*_isolated.tif")]
        if (g / "geotiff" / "_masks.tif").exists():
            out.append((f"10m-{region}", rel(files)))
    d_cfg = cfg.get("detail", {})
    for wid in d_cfg.get("windows", {}):
        wdir = ROOT / d_cfg["out_dir"].format(window=wid) / "geotiff"
        out.append((f"window-{wid}", rel(wdir.glob("*"))))
    if with_1m and d_cfg.get("coast"):
        for region in regions:
            gdir = ROOT / d_cfg["coast"]["out_dir"].format(region=region) / "geotiff"
            if gdir.exists():
                # summary.csv is sent last. The map uses the 1 m results only if it exists.
                out.append((f"1m-{region}", rel([*gdir.glob("*"), gdir.parent / "summary.csv"])))
    return [(name, files) for name, files in out if files]


def ssh(*cmd: str, **kw) -> subprocess.CompletedProcess:
    """Run a command on the server."""
    return subprocess.run([SSH, HOST, *cmd], **kw)


def on_server() -> dict[str, tuple[int, int]]:
    """Size and date of all files that are already on the server."""
    r = ssh(f"mkdir -p {DEST} && cd {DEST} && find . -type f -printf '%s %T@ %P\\n'",
            capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"ssh {HOST} failed: {r.stderr.strip()}")
    rows = (line.split(" ", 2) for line in r.stdout.splitlines())
    return {path: (int(size), int(float(mtime))) for size, mtime, path in rows}


def outdated(files: list[str], there: dict[str, tuple[int, int]]) -> list[str]:
    """Files that are missing on the server or have another size or date."""
    out = []
    for f in files:
        st, old = (ROOT / f).stat(), there.get(f)
        if old is None or old[0] != st.st_size or abs(old[1] - int(st.st_mtime)) > 2:
            out.append(f)
    return out


def send(name: str, files: list[str], size: int, limit: float | None = None) -> bool:
    """Send files to the server. ``limit`` = largest speed in MB/s. True if it worked."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(files) + "\n")
        listing = f.name
    tar = subprocess.Popen([TAR, "-cf", "-", "-T", listing],
                           cwd=ROOT, stdout=subprocess.PIPE)
    remote = f"mkdir -p {DEST} && tar -xf - -C {DEST}"
    sink = subprocess.Popen([SSH, HOST, remote], stdin=subprocess.PIPE)
    t0, sent, shown = time.time(), 0, 0.0
    try:
        while chunk := tar.stdout.read(2**18):
            sink.stdin.write(chunk)
            sent += len(chunk)
            if limit:
                time.sleep(max(0.0, sent / (limit * 1e6) - (time.time() - t0)))
            if time.time() - shown > 5:
                rate = sent / max(time.time() - t0, 1e-6) / 1e6
                eta = (size - sent) / 1e6 / max(rate, 1e-6) / 60
                print(f"\r   {sent / 1e9:6.2f} of {size / 1e9:.2f} GB, {rate:5.1f} MB/s, "
                      f"~{max(eta, 0):.0f} min left   ", end="", flush=True)
                shown = time.time()
        sink.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    ok = tar.wait() == 0 and sink.wait() == 0
    Path(listing).unlink(missing_ok=True)
    print(f"\r   {name}: {'done' if ok else 'FAILED'}, {sent / 1e9:.2f} GB in "
          f"{(time.time() - t0) / 60:.1f} min" + " " * 30, flush=True)
    return ok


def main() -> None:
    """Read the options, compare with the server and send the missing files."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", required=True, help="the server as user@address")
    ap.add_argument("--with-1m", action="store_true", help="also the 1 m coast rasters (~50 GB)")
    ap.add_argument("--dry-run", action="store_true", help="list parts and sizes only")
    ap.add_argument("--force", action="store_true", help="send files already on the server again")
    ap.add_argument("--limit", type=float, metavar="MB/s", help="cap the upload speed")
    ap.add_argument("--only", help="comma-separated part names (e.g. code,atlas)")
    args = ap.parse_args()
    global HOST
    HOST = args.host

    todo = parts(args.with_1m)
    if args.only:
        keep = set(args.only.split(","))
        todo = [p for p in todo if p[0] in keep]
    there = {} if args.force else on_server()
    total = 0
    for k, (name, files) in enumerate(todo):
        files = outdated(files, there)
        size = sum((ROOT / f).stat().st_size for f in files)
        todo[k], total = (name, files), total + size
        print(f"{name:28s} {len(files):6,d} files to send {size / 1e9:7.2f} GB", flush=True)
    print(f"{'total':28s} {sum(len(f) for _, f in todo):6,d} files to send {total / 1e9:7.2f} GB")
    if args.dry_run:
        return
    for name, files in todo:
        if files and not send(name, files, sum((ROOT / f).stat().st_size for f in files),
                              args.limit):
            sys.exit(f"Stopped at {name}. Run the same command again to resume from there.")
    print("All parts are on the server.")


if __name__ == "__main__":
    main()
