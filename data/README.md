# Data

The folder `data/` is not in git, only this file. It lists every dataset the pipeline uses,
where it comes from, when it was downloaded and under which licence.

| Folder | Content |
|---|---|
| `raw/` | Data as downloaded. Never changed by the pipeline. |
| `interim/`, `processed/` | Built from `raw/` by the pipeline and can be built again. Exception: the Schleswig-Holstein terrain (see [Deleted originals](#deleted-originals)). |

Most inputs are downloaded automatically the first time a step needs them.
The commands are in the main `README.md` under *Input data*. A snapshot in `raw/` is reused whatever its date:
delete it to download it again.

## Sources and licences

| Data | Provider | Downloaded | Licence |
|---|---|---|---|
| Terrain DGM1, Schleswig-Holstein | [LVermGeo SH](https://geodaten.schleswig-holstein.de/gaialight-sh/_apps/dladownload/dl-dgm1.html) | Sep–Nov 2026 | CC BY 4.0 |
| Terrain DGM1, Niedersachsen | [LGLN](https://dgm.stac.lgln.niedersachsen.de) | Sep–Nov 2026 | CC BY 4.0 |
| Terrain DGM1, Mecklenburg-Vorpommern | [GeoPortal MV](https://www.geodaten-mv.de/dienste/dgm_atom) | Sep–Nov 2026 | CC BY 4.0 |
| Terrain DGM1, Hamburg | [LGV Hamburg, Transparenzportal](https://suche.transparenz.hamburg.de/dataset/gelaendemodelle-hamburg-dgm) | Sep 2026 | DL-DE/BY-2.0 |
| Terrain DGM1, Bremen | [GeoInformation Bremen](https://gdi2.geo.bremen.de/inspire/download/DGM/data/) | Sep 2026 | CC BY 4.0 |
| Tide gauges | [WSV, PEGELONLINE](https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations.json) | 13 Sep 2026 | DL-DE/Zero-2.0 |
| Sea-level projections | [IPCC AR6, Garner et al. 2021](https://doi.org/10.5281/zenodo.5914710) | 13 Sep 2026 | CC BY 4.0 |
| Dike lines, Niedersachsen | NLWKN | Sep 2026 | DL-DE/BY-2.0 |
| Dike lines, Hamburg | LSBG Hamburg | Sep 2026 | DL-DE/BY-2.0 |
| Dike lines, Schleswig-Holstein | MEKUN SH | Sep 2026 | CC BY 4.0 |
| Dike lines, Bremen | SUKW Bremen | Sep 2026 | CC BY |
| Dike lines, Mecklenburg-Vorpommern | LUNG MV | Sep 2026 | CC BY-SA 3.0 |
| Coastline, water areas, structures | © OpenStreetMap contributors, Overpass API | Sep–Oct 2026 | ODbL |
| Critical facilities | © OpenStreetMap contributors, Overpass API | 20 Oct 2026 | ODbL |
| Roads | © OpenStreetMap contributors, [Geofabrik](https://download.geofabrik.de/europe/germany/) | 20 Oct 2026 | ODbL |
| Inhabitants (Zensus 2022) | [Statistische Ämter des Bundes und der Länder](https://www.destatis.de/static/DE/zensus/gitterdaten/Zensus2022_Bevoelkerungszahl.zip) | 17 Oct 2026 | DL-DE/BY-2.0 |
| Overview map of the figures | [Natural Earth](https://www.naturalearthdata.com) 1:10m | 21 Nov 2026 | Public domain |
| Background map of the atlas | [Protomaps](https://protomaps.com), © OpenStreetMap contributors | Dec 2026 | ODbL |

The download links of the dike lines are in `config/prototype.yml` (`dikes.sources`).

## Notes per dataset

**Terrain (DGM1)**
- 1 m bare-earth terrain from airborne laser scanning. Heights in m NHN (DHHN2016),
  positions in EPSG:25832, except Mecklenburg-Vorpommern (EPSG:25833, reprojected when read).
- Survey years differ per tile. In Schleswig-Holstein about 4,500 of 18,685 tiles are still
  from 2005–2007.
- Formats: Schleswig-Holstein and Bremen deliver ASCII XYZ, Hamburg one 1.4 GB archive,
  Niedersachsen and Mecklenburg-Vorpommern GeoTIFF. `convert-dem` turns all of them into
  GeoTIFF (settings per state in `config/dem_sources.yml`).

**Tide gauges**
- 100 gauges are used: 67 tidal gauges with mean high water (MThw) and 33 Baltic gauges with
  mean water (MW). 94 gauges are left out, mostly because they publish no MThw or MW, have no
  water-level series or lie outside the terrain.
- The values are mostly means of November 2010 to October 2020.
- The German MThw is not the same as the English MHW.

**Sea-level projections**
- Only the `total_*_values.nc` files, version 20210809, reference period 1995–2014.
- Without land movement: SSP1-1.9 to SSP5-8.5 (medium confidence) and SSP5-8.5 (low
  confidence). The pipeline uses this version.

**OpenStreetMap**
- Roads: 870 MB of state extracts in `raw/osm/`, with OSM data of 19 October 2026. The roads
  are extracted to `interim/network/roads.gpkg` with `config/osmconf.ini`.
- Facilities: hospitals, fire, ambulance and police stations, substations, water works,
  wastewater plants and pumping stations within 30 km of the compartments. The query is in
  `config/prototype.yml` (`infrastructure`).

**Inhabitants**
- Inhabitants per 100 m cell of the INSPIRE grid (EPSG:3035), reference date 15 May 2022.
- Cells with fewer than 3 inhabitants are not published, so Germany sums to 82,570,995.
- Rasterised to the 10 m grid in `interim/population/`.

## Terrain download area

- The terrain was downloaded for a band of 15 km around the sea and the tidal rivers
  (`config/dem_sources.yml`, `aoi.buffer_km`).
- Where flooding or land behind dikes reached the inland edge of the terrain, a 5 km band was
  added (`aoi.extension`, `acquire-dem --extend`): round 1 on 2 Nov 2026 (2,966 tiles), round 2
  on 7 Nov 2026 (about 1,870 tiles).
- `acquire-dem` can be stopped and started again; it skips tiles that already exist.

**Known download problems**
- Schleswig-Holstein refuses 107 old tiles (2005/2006) in the Wadden Sea. They were never
  downloaded.

## Deleted originals

The Schleswig-Holstein terrain comes as ASCII XYZ files, which need a lot of disk space.
They were converted without loss to Cloud-Optimized GeoTIFF in `interim/dem/SH/`
(`python -m slr.cli convert-dem`; float32, LZW, nodata -9999) and then deleted:

- 14 Sep 2026: 9,303 tiles (239 GB), the first download.
- 8 Nov 2026: 4,460 tiles (123 GB), the 15 km band and both inland extension rounds.

Before deleting, every XYZ tile was checked to have a readable GeoTIFF of the same name, and
a sample of 109 tiles gave exactly the same heights after conversion.

**The GeoTIFFs in `interim/dem/SH/` are therefore the original data for Schleswig-Holstein.
Do not delete them.** `acquire-dem` skips tiles whose GeoTIFF exists. To get the ASCII files
back, delete the GeoTIFFs first or download the tiles by hand.
