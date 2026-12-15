# Sources

Every file the map is built from, where it comes from and under which licence. The exact files
used, with size, timestamp and SHA-256, are listed in [`data/manifest.json`](data/manifest.json).

## In use

All from [OpenGeodata.NRW](https://www.opengeodata.nrw.de/produkte/geobasis/), owner Land
Nordrhein-Westfalen, Bezirksregierung Köln, Geobasis NRW. EPSG:25832, heights in DHHN2016.

| Product | What we take from it | Files | Survey date (product metadata) | Licence |
| --- | --- | --- | --- | --- |
| LoD2 CityGML | Roofs, walls and ground footprints; building function and height; the bridges. Addresses are never read. | `LoD2_32_<e>_<n>_1_NW.gml`; 247 tiles for all of Bonn | file timestamps 2026-05-26 | dl-de/zero-2-0 |
| DGM1 GeoTIFF | Bare-ground height, 1 m grid | `dgm1_32_…_1_nw_2021.tif` | 2021-12-22 (`dgm1_meta.zip`) | dl-de/zero-2-0 expected; **to confirm** |
| nDOM50 GeoTIFF | Height above ground, 0.5 m grid: tree crowns | `ndom50_32…_1_nw_2025.tif` | surface 2025-05-01, ground 2021-12-22 (`ndom50_meta.zip`) | dl-de/zero-2-0 expected; **to confirm** |
| DOP10 JPEG 2000 | Aerial photo, red, green, blue and infrared, read at 40 cm. Its infrared sets the Rhine's waterline, and it shows the ships on the river | `dop10rgbi_32_…_1_nw_2025.jp2` | flown 2025-05-01, rectified on the image-based surface model (`dop_meta.zip`) | dl-de/zero-2-0 expected; **to confirm** |
| DVG1 Shape | Bonn's city boundary (municipality key 05314000, `dvg1gem_nw`) | `dvg1_EPSG25832_Shape.zip`, one statewide file | boundaries as of 2025-11-12 | dl-de/zero-2-0 expected; **to confirm** |
| ALKIS Grundrissdaten vereinfacht (GeoPackage) | Land use (layer `Nutzung`: road, path, rail, water, forest type, field, park, sports, cemetery). Street lamps are placed by rule along its road edges, since Bonn publishes no lamp positions that we found. For search, also the names of land uses, of the 21 Gemarkungen (`KatasterBezirk`) and of public buildings (`GebauedeBauwerk`; homes left out). The parcel layers and every address column are never read. | `gru_vereinf_05314000_Bonn_EPSG25832_GeoPackage.zip` | land use updated 2024-10-15 to 2026-06-30 | dl-de/zero-2-0 expected; **to confirm** |
| Basis-DLM Shape | Road axes with class, lanes and measured width; railway axes with the number of tracks; which of them run on bridges or in tunnels. Only Bonn's part is read, by byte ranges, and kept as `data/dlm/axes_bonn_v1.npz` (0.9 MB). | `basis-dlm_EPSG25832_Shape.zip`, one statewide file of 4.7 GB | file timestamp 2026-11-18 | dl-de/zero-2-0 expected; **to confirm** |

**To confirm:** the products' metadata files (`*_meta.zip`, read 2026-11-11) list owner, dates and
camera but carry no licence field. The licence for DGM1, nDOM50, DOP10, DVG1, the
Basis-DLM and the cadastre still needs a person to read it on the products' pages (the plan's Phase 0 task). The licence text:
[Datenlizenz Deutschland – Zero – Version 2.0](https://www.govdata.de/dl-de/zero-2-0). It sets no
conditions, so a credit is optional; the map credits Geobasis NRW anyway.

### The live weather comes from Deutscher Wetterdienst

The page reads one small file, `weather.json`, from the club's repository
[isometric-bonn-live](https://github.com/robonn-club/isometric-bonn-live), which renews it every
15 minutes. Visitors' browsers never contact DWD. No weather enters the rendered tiles.

| Product | What we take from it | File | New every | Licence |
| --- | --- | --- | --- | --- |
| Radar composite RY | Precipitation rate over Bonn's 156 cells of 1 km² each | `raa01-ry_10000-latest-dwd---bin.hdf5` | 5 minutes | CC BY 4.0 |
| Station report Köln/Bonn (10513) | Weather code, cloud cover, visibility, temperature, wind | `10513-BEOB.csv` | hour | CC BY 4.0 |

The licence asks for a credit, and for a note that we changed the data: "Based on data from
Deutscher Wetterdienst, averaged over Bonn". The menu and every saved picture that shows weather
carry the credit. DWD's terms: [legal notice](https://www.dwd.de/EN/service/legal_notice/legal_notice.html).

### A few roof corners are put right

In 15 buildings, the LoD2 data has a roof corner 5 to 68 m too high, and the walls follow it up.
The height model shows nothing there, so `mend.py` lowers those corners to the rest of the roof.

About one building in nine has no height in the data. `citygml.py` takes it from the building's own
model, as its highest minus its lowest corner. Published heights match that within 1 m for 99.9% of buildings.

### The Rhine shows the water level of the photo's day

The bank is the waterline in the aerial photo of 2025-05-01. The cadastre's river runs higher up
the bank and covers the gravel, so it only says where to look. Ships and landing stages are those
the photo shows; they are drawn as simple boats.

## Planned, not yet used

| Source | For | Note |
| --- | --- | --- |
| Bonn tree register (opendata.bonn.de, CC0) | Optional tree positions | Its endpoint returned 504 on 2026-11-07. |

## Not used

- **OpenStreetMap:** not needed for the picture, which avoids ODbL duties.
- **3D-Mesh NW:** kept for a possible AI upgrade only; its streaming host disallows robots.
- **Google 3D tiles:** their terms restrict caching, offline use and derived works.
- **Bonn in 3D ([3d.bonn.de](https://3d.bonn.de)):** the city's textured mesh (flight of
  2022-09-12) and oblique photos. The viewer only streams them. Neither is on opendata.bonn.de or
  open.nrw, and no licence is given beyond "© Bundesstadt Bonn" (checked 2026-12-02). So it is a
  reference for people (reviewing the map, drawing sprites by hand) and never an input. Its prints
  prompted the tree-colour, wall-colour and dormer round of 2026-12. A new flight was finished on
  2026-09-25; the city expects new aerial photos at the end of 2026 and a new model in Q1 2027.

## Automated access

The downloader reads each host's robots.txt before the first request and obeys it for its own
User-Agent and, when run from a Claude Code session, for Claude's agents too.
`www.opengeodata.nrw.de` serves an empty robots.txt (read 2026-11-11), so nothing is disallowed.
`opendata.dwd.de` has none (checked 2026-12-15); the weather script looks again before each download.
Downloads run one at a time.

## Credit

Reference for the idea: [Isometric NYC](https://isometric.nyc). No code, images
or tiles from it are used. The palette starts from the club's Rhein palette and the Industry
Map's Pixel view. Fonts: Outfit and Manrope, SIL Open Font License 1.1 (`viewer/fonts/`).
