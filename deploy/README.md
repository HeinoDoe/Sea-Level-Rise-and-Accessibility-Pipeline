# Putting the High Tide Atlas online

Two Docker containers on the server (Ubuntu, Docker installed, your user in the `docker`
group): `atlas`, the Python map server (`python -m slr.cli atlas`), and `caddy` in front of it.
Caddy serves the page, the pre-cut tiles and the basemap file itself and passes only the tiles
drawn on request (`/dyn/…`) to the map server. On the server everything lives in `~/atlas`,
laid out like the project folder here.

| File | What it does |
|---|---|
| `upload.py` | Sends code and data to `~/atlas` in parts (tar over ssh), resumable |
| `Dockerfile`, `environment.yml` | The map server image: Python, GDAL/rasterio and `src/` only |
| `Dockerfile.dockerignore` | Keeps the tens of GB of data out of the image build |
| `docker-compose.yml` | The two containers; data mounted read-only |
| `Caddyfile` | Web server: static files, `/dyn/` to the map server, HTTPS once there is a domain |

## Once, on this PC: the key in the ssh-agent

Each upload part opens an ssh connection. With the key in Windows' ssh-agent the passphrase is
asked once, not for every part. In a PowerShell **run as administrator**:

```powershell
Get-Service ssh-agent | Set-Service -StartupType Automatic
Start-Service ssh-agent
```

Then in a normal PowerShell (asks for the key passphrase once; Windows keeps it from then on):

```powershell
ssh-add $env:USERPROFILE\.ssh\id_ed25519
```

## 1. Upload (PowerShell, in the project folder)

```powershell
conda activate slr
python deploy\upload.py --host <user>@<server-ip> --dry-run   # parts and sizes
python deploy\upload.py --host <user>@<server-ip>             # 10 m atlas, ~20 GB
```

If it stops, run the same command again: only missing or changed files are sent. `--limit 2` caps
it at 2 MB/s (without a cap it uses the whole upstream of a home connection). The 1 m coast rasters
(~50 GB more, sharper map from zoom 13 along the whole coast) can follow later with
`--with-1m`; the atlas works without them (10 m cells when zoomed in).

## 2. Start (on the server: `ssh <user>@<server-ip>`)

```bash
cd ~/atlas
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml ps        # both "running"?
docker compose -f deploy/docker-compose.yml logs -f   # Ctrl+C to leave the log
```

The first build takes a few minutes (it downloads Python and GDAL). Then the atlas is at
`http://<server-ip>/` (plain HTTP, no domain yet).

## 3. Domain and HTTPS

Point the domain at `<server-ip>`. When it resolves, on the server:

```bash
cd ~/atlas
echo "SITE_ADDRESS=sealevelrise.de" > deploy/.env
docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d
```

Caddy then fetches an HTTPS certificate by itself; ports 80 and 443 must be reachable from
outside (`sudo ufw status`; if the firewall is active: `sudo ufw allow 80,443/tcp`).
Several names are separated by a comma, each gets its own certificate:
`SITE_ADDRESS="sealevelrise.de, www.sealevelrise.de"`. A name that points at the server but is
missing here (e.g. `www.`) answers with a certificate error.

**From now on always pass `--env-file deploy/.env`** (as below). Without it Compose may not find
the file, and the next `up` falls back to plain HTTP on port 80 without a warning. Live since
2026-12-18 at `https://sealevelrise.de`.

## Updates

| After | On this PC | On the server |
|---|---|---|
| a code change | `deploy\upload.py --host <user>@<server-ip> --only code` | `docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d --build` |
| `atlas-build` (viewer, tiles) | `deploy\upload.py --host <user>@<server-ip> --only atlas` | nothing (Caddy reads the files directly) |
| a model rerun | `deploy\upload.py --host <user>@<server-ip>` | `docker compose --env-file deploy/.env -f deploy/docker-compose.yml restart atlas` |

Files deleted here stay on the server until removed there.
