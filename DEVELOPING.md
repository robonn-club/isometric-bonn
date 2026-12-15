# Developing Isometric Bonn

How to render the map, publish it and change its look. What the project is and where it
stands: [README](README.md) and [`building-plan.md`](building-plan.md).

## Run it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/). No GPU.

```sh
uv sync                              # once, creates .venv (and uv.lock)
uv run isobonn all poppelsdorf       # fetch, render, style, demo
xdg-open out/poppelsdorf/demo/index.html
```

`all` runs four steps, which also work one by one:

| Command | What it does | Time |
| --- | --- | --- |
| `isobonn fetch poppelsdorf` | Downloads the four 1 km tiles of each product (16 files, 350 MB) into `data/raw/`, after reading the host's robots.txt. Records each file in `data/manifest.json`. | under a minute |
| `isobonn render poppelsdorf` | Renders the data layers into `out/poppelsdorf/layers.npz`: material, building, normal, depth, world position, photo colour, sun shadow and wall position for every pixel. | about 40 s |
| `isobonn style poppelsdorf` | Colours the layers: `flat.png`, `ramp.png`, `photo.png`, half-size versions, and 512 px tiles in `tiles/`. | seconds |
| `isobonn demo poppelsdorf` | Builds the comparison page in `out/poppelsdorf/demo/`. | seconds |

`isobonn sun poppelsdorf` estimates the aerial photo's sun from its building shadows; its result
is already in `style/style.yaml`.

### All of Bonn

```sh
uv run isobonn city bonn --workers 2 --drop-layers
xdg-open out/bonn/viewer/index.html
```

This takes Bonn's boundary from DVG1, downloads the 1 km data tiles it needs (about 15 GB) and the
cadastre's land use (74 MB), reads Bonn's road and rail axes from the Basis-DLM, and renders 627
windows of 2048 × 1024 px, each with a 4 px overlap that is cropped so neighbours match exactly.
Ground, trees and buildings outside the boundary are left out; the boundary gets a dark line. Then
it builds the zoom levels and a viewer. Each worker needs about 2.5 GB of memory. The run can stop
at any time: `out/bonn/progress.json` records finished windows, and the same command continues.
LoD2 and the aerial photo are read through caches (`data/norm/`, `data/cache/`), so a later render
downloads only the tiles that have none: after the first render, about 4 GB of height models
instead of 15 GB. Without `--drop-layers` each window also keeps its layers (about 50 MB each), so
the whole city can be recoloured without rendering again.

The city page is the map on one canvas, filling the window. It carries one menu button in the
bottom-left corner and one small Impressum link in the bottom-right.

- **Move and zoom.** Drag, or press the arrow keys, to move. Scroll, pinch or press + and − to
  zoom; double-click zooms in, and 0 shows the whole city. Zoom glides through any scale and rests
  on a whole pixel scale, so pixels stay crisp.
- **Links.** At rest the address shows the view as `#e,n,scale`, in EPSG:25832 metres at 60 m
  above sea level, with `,day` or `,night` when the light is fixed and `,clear` when the weather
  is off. Opening such a link shows the same pixels. `&d=` at the end carries a drawing.
- **Menu.** It holds search, the light (auto, day or night), the weather (live or clear), "Save
  picture of this view" (a PNG with a credit line), a list of places by district for keyboard
  and screen-reader users, and the data credit.
- **Suggestions (switched off).** "Suggest a change" lets visitors draw on the map and write a
  comment, which opens as a prepared GitHub issue, "User Comment: …". It stays hidden while
  `ISSUES_URL` in `demo.py` is empty. A drawing is stored as points in EPSG:25832 metres, at most
  2,000 characters long, so it keeps its place after a new render.
- **Night.** On auto, the page computes the sun's height over Bonn and blends from day to night
  while the sun sinks from 6° above the horizon to 6° below. Night is a colour swap of the same
  tiles: `palette.json` gives each tile colour its night colour and the colour of its lit twin
  (`src/isometric_bonn/night.py`; settings under `look.night` in `style/style.yaml`).
- **Weather.** The page loads `weather.json` from this repository's branch `weather` when it opens
  and every 10 minutes. A scheduled job makes that file from DWD's radar and the station at
  Köln/Bonn airport ([`weather/README.md`](weather/README.md)). Without it the map is clear.

| Weather | Shown when | What the map draws |
|---|---|---|
| Rain, sleet, snow | a quarter of Bonn is wet on the radar, at most 2 hours old | streaks or flakes: the rate sets how many, the wind how slanted |
| Fog, mist | visibility under 1 km, under 3 km | a pale veil in three bands, darker at night |
| Clouds | 15 to 85% cover | soft shadows that cross the map with the measured wind, by day only |
| Overcast | 85% cover and more | nothing: the map stays bright |

The weather has its own canvas above the tiles, at half the screen's resolution. It paints 30
times a second for rain and snow, 10 times for clouds and fog, and never in clear weather or a
hidden tab. Visitors who ask for reduced motion get a still picture. Station values older than
3 hours are ignored.

Search reads `search.json`, which `src/isometric_bonn/search.py` builds next to the page from the
cadastre GeoPackage and the LoD2 cache. It holds districts, streets, named places and public
buildings: about 3,500 names in 190 KB, fetched only when the menu first opens.

## Publish on GitHub Pages

Tiles never enter git. They go into a GitHub Release as one archive, and a workflow you start by
hand deploys it ([`.github/workflows/pages.yml`](.github/workflows/pages.yml)).

```sh
uv run isobonn site bonn                       # out/site/ and out/site.tar.gz (about 290 MB)
python3 -m http.server -d out/site 8000        # optional: check it at http://localhost:8000
gh release create map-YYYY-MM-DD out/site.tar.gz --title "Map of Bonn, YYYY-MM-DD" --notes "What changed."
gh workflow run pages.yml                      # deploys the latest release; -f tag=... for another
```

`isobonn site` needs only what a render leaves behind: the tiles in `out/`, the LoD2 cache in
`data/norm/`, the cadastre GeoPackage in `data/gru/` (for search), the boundary in `data/dvg1/` and
the one DGM1 tile under the Markt, which places
the opening view (1.8 MB; fetched by itself if it is gone). So `data/raw/` (about 15 GB) can be
cleared after a render, and the page can still be changed and redeployed. Rendering again needs
the full download, which `isobonn city bonn` repeats by itself.

Once per repository: Settings → Pages → Build and deployment → Source: **GitHub Actions**. The
site then lives at https://robonn-club.github.io/isometric-bonn/: the map at the root and the
three-look comparison at `/poppelsdorf/`, which the map page does not link.
Apart from the weather file, which comes from `raw.githubusercontent.com`, it loads nothing from
other hosts. It stays below Pages' 1 GB limit (one render is about 290 MB).
To go back to an earlier render, run the workflow with that release's tag.

Keep at most one release per day. A second one on the same day gets the ending `-2` and notes for
the whole day. Once it is live, delete the first with
`gh release delete map-YYYY-MM-DD --cleanup-tag`.

## Change the look

Colours are in [`style/palette.yaml`](style/palette.yaml), rules and thresholds in
[`style/style.yaml`](style/style.yaml). After an edit, `uv run isobonn style poppelsdorf`
recolours the area in seconds. It needs only `out/poppelsdorf/layers.npz`, not the raw data, so
that one file is enough to experiment with. Fixes go in as rule changes, never as edits to
rendered images, so a re-render keeps them.

## How it works

1. **Fetch.** LoD2 buildings, DGM1 ground heights, nDOM50 heights above ground and the DOP10
   aerial photo from [OpenGeodata.NRW](https://www.opengeodata.nrw.de/produkte/geobasis/).
2. **Model.** Roofs and walls from LoD2. Where a roof corner stands more than 5 m above its own
   roof and above all the height model saw, it comes down (`mend.py`); masts and churches stay.
   A height the data leaves out comes from the building's own corners.
   The ground as a 0.5 m height mesh, classed by the
   cadastre's land use: road, path, square, car park, rail, water, forest (broadleaf, conifer,
   mixed), field, meadow, park, sports ground, cemetery. Trees are single crowns: tops are found in
   nDOM50 where the photo's infrared says plants, the canopy is split between them at its saddles,
   and each crown is rebuilt as a rounded crown (or a cone for conifers) on a trunk. Its colour
   comes from the crown's mean colour in the photo: red-leaved trees (copper beeches, blood plums)
   are copper, the rest light, middle or dark green by brightness. Car-sized
   blobs on roads and car parks become small cars in the photo's colour. Bridges and other raised
   structures LoD2 lacks become floating decks.

   The Rhine ends where the photo's infrared shows water to end (`shore.py`). Under bridges and in
   deep shade the terrain decides: ground 0.5 m above the river is bank. Ships in the photo become
   simple boats, and bridges without a motorway get lamps.

   Streets and railways follow surveyed axes (`ways.py`, `dlm.py`). Classified roads mostly have a
   measured width; local streets get 3.25 m per lane. The rest of the street area along its
   edge is pavement. The data holds main tracks only, so sidings stay plain ballast.

   LoD2 often ends a church at its nave roof, so where
   nDOM50 rises well above a church and above everything LoD2 has for it, a tower is added: a shaft
   to the measured top of its walls and a spire to the measured tip (the Münster's crossing tower,
   the Kreuzkirche, the twin towers of the Namen-Jesu-Kirche). LoD2 has no dormers either: where
   nDOM50 rises 0.8 to 3.5 m above a sloping roof face over 2 to 20 m², and the photo says it is
   not a plant, a dormer box is added with its front facing down the slope (`dormers.py`). The
   boxes are decided per 1 km LoD2 tile and cached in `data/norm/dormers/`, so every window
   draws the same ones.
3. **Render.** One fixed pixel grid for all of Bonn at 2.8 px per metre, camera at 30° looking
   north-east, rasterised in plain NumPy with exact integer edge tests, so a tile is the same
   bytes on any machine and in any window. Hard shadows use the photo's own sun.
4. **Style.** Every pixel picks a step on a palette ramp: the photo's brightness on ground and
   low roofs, the sun on walls, roof slopes and crowns, each roof's family from the photo, walls
   (mostly white or cream render, some clinker, a few pastel fronts) and windows (with sills)
   from the building's use; a dormer's front gets one window. Roads are clean asphalt that keeps only the
   photo's thin bright lines (markings, crossings); ridges get a highlight, solar panels
   show in rows. Churches (church, chapel, monastery and other religious buildings in the
   cadastre's use codes) get their own look so the eye finds them: pale stone walls, tall
   pointed windows, slate-blue roofs (copper stays copper) and a gold cross. Church buildings
   within 15 m of each other (a church and its bell tower, a monastery's wings) count as one
   complex with one cross, on its highest point; twin towers keep one each. Towers and crosses
   are decided once for the whole city, so neighbouring windows agree.
   Outlines on silhouettes and between crowns.
5. **Tiles.** 512 px lossless WebP, indexed from Bonn's corner; zoomed-out images keep the most
   common colour of each 2 × 2 block, so they stay on the palette.
   Church crosses, the Rhine's bank, the city limit and railway tracks win their blocks, so thin
   lines stay whole (`style.kept`).

## Layout

```
areas/          test areas (centre, size, labels): poppelsdorf, dottendorf, and bonn
style/          camera, sun, colour rules (style.yaml) and the palette (palette.yaml)
src/isometric_bonn/
  fetch.py      downloads with robots.txt, manifest       geo.py        lat/lon to EPSG:25832
  citygml.py    LoD2 to triangles, no addresses           rasters.py    DGM1, nDOM50, DOP10 grids
  mend.py       lowers roof corners at wrong heights
  projection.py camera and the global pixel grid          rasterize.py  the NumPy rasteriser
  scene.py      data layers, shadows, water               sun.py        sun from the photo's shadows
  trees.py      single crowns and their colours           churches.py   towers LoD2 lacks, crosses
  dormers.py    dormers LoD2 lacks                        cars.py       cars from the height model
  landuse.py    the cadastre's land use                   city.py       all of Bonn in windows
  shore.py      the Rhine's bank, boats, bridge lamps     dlm.py        road and rail axes (Basis-DLM)
  ways.py       carriageways, pavements, tracks
  style.py      the three looks                           tiles.py      tiles and zoom levels
  demo.py       the comparison page                       cli.py        `isobonn`
viewer/         page template and self-hosted fonts (SIL OFL)
weather/        fetches DWD's weather for the page, with its own tests
tests/          rasteriser, camera, CityGML, palette, and the seam test on real data
data/           downloads (ignored); manifest.json is tracked
out/            renders (ignored)
```

## Tests

```sh
uv run pytest
```

The seam test (`tests/test_seams_real_data.py`) renders one tile on its own and compares it with
the same tile in the full window, byte for byte. It needs the Poppelsdorf data and render, and
skips without them.
