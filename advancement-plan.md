# Advancement plan: five rule-based stages bring Bonn level with Zürich

Isometric Bonn beats the best comparable map, Zürich, on area, accuracy and cost. Stages 1 to 3
are live since 2026-12-15 and brought it level on zoom, search, night and weather. Stages 4 and 5
add finer detail and four viewing directions, for €0.

Status: stages 1 to 3 done, stages 4 and 5 open. Proposed 2026-12-14, after a review of
[Zürich, isometrisch](https://zurich.isomap.app/info/) and its sister map
[Basel, isometrisch](https://basel.isomap.app/info/). Background and history:
[`building-plan.md`](building-plan.md).

## Zürich sets the new bar, and Bonn must answer it without AI

**Situation.** Bonn has been live since 2026-11-12. It covers the whole city, 141 km²,
drawn from measured data with no cost.

**Complication.** In December 2026 Zürich and Basel showed what visitors now expect from such a
map. Their pictures are painted by an image model, and their pages move with the sun, the weather
and the timetable.

**Question.** How does Bonn reach that level while staying at €0, CC BY 4.0 and true to the data?

**Answer.** Kaya decided on 2026-12-14 to keep the map free of AI. The plan improves the viewer
first, then adds night and weather, then paints more detail by rule. One final render then turns
the city in 4 directions.

## Bonn leads on coverage, truth and cost, and trails on resolution and directions

Zürich and Basel render each city's open textured 3D mesh, orthographic at 30°. A GPT Image model
draws about 400 sample tiles, and automatic checks accept 62% of them. A small Qwen-Image LoRA
learns the style from those samples in about 2 hours, then draws the whole city in overlapping
blocks.

| | Zürich | Basel | Bonn | Bonn is |
|---|---|---|---|---|
| Area | 36 km², the centre | 23.9 km² | 141 km², the whole city | ahead |
| Ground per pixel | 12.5 cm | 25 cm (12.5 cm centre) | 36 cm (2.8 px/m) | behind |
| Directions | 4 | 8 | 1 | behind |
| Look | painted by an image model | painted by an image model | drawn by fixed rules | by choice |
| Truth | "details may differ" | "details may differ" | every building measured | ahead |
| Zoom | smooth | smooth | smooth | even |
| Search, deep links, share | yes | yes | yes | even |
| Night | yes, windows guessed | yes | yes, real windows | even |
| Weather | live | live | live, renewed every hour | even |
| Trams, people, sound | simulated | simulated | no | by choice |
| Cost | $88 | $118 | €0 | ahead |
| Licence | non-commercial | non-commercial | CC BY 4.0 | ahead |
| Hosting | Cloudflare, free | Cloudflare, free | GitHub Pages, free | even |

Two gaps remain. Stage 5 closes the one in viewing directions. This plan does not chase ground
resolution, because every doubling multiplies the tiles by 4.

## Five stages close the gap, with the one large render last

Each stage ships on its own. Only stage 2 needs a city re-render in today's single direction,
about 1.5 hours; stage 4 is tested on small areas and ships with stage 5. Stage 5 renders the
city once in four directions, following Basel's lesson: fix the camera before the large render.

| Stage | What visitors get | Effort or state |
|---|---|---|
| 1. Viewer | smooth zoom, search, deep links, share | live since 2026-12-15 |
| 2. Night | the city at night, with real windows lit | live since 2026-12-15 |
| 3. Weather | rain, fog, cloud shadows and snow from DWD | live since 2026-12-15 |
| 4. Detail | shading, roof rows, hedges, window styles, ripples | about 3 weeks |
| 5. Four directions | a compass that turns the city | 2 to 3 weeks |

### Stage 1: the viewer feels like a map app

A canvas renderer replaced the first page of `<img>` tiles (`viewer/city.html`, built by
`demo.build_city_viewer`). Zoom runs smoothly through fractional scales and snaps to a whole
pixel scale at rest, so pixels stay crisp.

- **Deep links.** The address carries the view as `#e,n,zoom` in metres (EPSG:25832).
  The page converts it with the formulas of `Camera.screen` and `Camera.world` in
  `projection.py`, at 60 m above sea level.
- **One small menu.** An icon button opens search, night (auto, day or night) and share. The map
  stays first: no other control sits on it.
- **Search.** A new `src/isometric_bonn/search.py` builds one static JSON file offline. It holds
  the 21 districts, the street and place names of the cadastre's land-use layer, its named public
  buildings and the labels in `areas/bonn.yaml`. Addresses and parcels are never read, and search
  sends no request anywhere.
- **Share.** The menu saves the current view as a PNG, with a small credit line burned in.
- **Accessibility.** The menu also holds the plain list of places that Phase 3 asks for.

### Stage 2: the night shows real windows, at no extra download

The tiles use about 170 exact colours in lossless WebP, so night can be a palette swap in the
browser. One tile set serves day and night. Zürich guesses its lit windows from the painting;
Bonn knows where every window is.

- **Twin colours.** Every palette colour has an even blue value; one step more blue marks its
  lit twin, which is invisible by day. A stable share of real windows is lit: 35% of homes and
  10% of offices and public buildings. The twins add no bytes at full size and about 8% at
  half size.
- **Street lamps.** Bonn publishes no lamp positions that we found. A rule places lamps every
  30 m along the road edges of the cadastre's land use. Lamp heads and the ground within 3 to
  4.5 m of each lamp are lit twins too.
- **Dusk.** The viewer computes the sun's height from the date and time with an inline formula.
  It blends from day through dusk to night, and the menu can fix either.
- **Zoomed out.** `tiles.halve` counts colours without the lit mark, so the day look stays. A block
  is lit with the share of its lit pixels, by an ordered dither, so the city keeps its lights
  when zoomed out.

### Stage 3: weather comes from DWD, and visitors still talk only to GitHub

A browser request to a weather API would hand each visitor's address to a third party. Instead, a
scheduled GitHub Action runs every hour. It reads robots.txt, then two DWD files (CC BY
4.0), and puts `weather.json` on this repository's branch `weather`.

- **Two sources, because one is too slow.** The station at Köln/Bonn (10513) reports hourly and
  40 minutes late, so it gives fog, clouds, wind and temperature. Rain and snow come from the
  radar composite RY, which is new every 5 minutes.
- **Why a branch.** Publishing the file inside the map's site would redeploy 294 MB every
  hour. The branch holds one file in one commit, and one repository holds everything.
- **Each run starts the next.** GitHub started the hourly schedule only every 3 to 11 hours, so
  the map often had no current weather. Since 2026-12-24 each run waits 55 minutes and starts the
  next one, and the schedule only restarts a broken chain.
- **Effects.** A canvas layer draws rain, fog, drifting cloud shadows and snow. The menu
  switches between "live" and "clear".
- **Two choices (Kaya, 2026-12-15).** An overcast sky leaves the map as bright as before. Snow
  means falling flakes, and the ground stays green.
- **Credit and privacy.** The credits name DWD. The privacy page gains one line, since visitors
  fetch only from two GitHub addresses.

### Later: visitors say what comes next

"Suggest a change" lets visitors draw on the map and write a comment. It is built but switched off
(Kaya, 2026-12-15), because sending a comment needs a GitHub account today. A later version may
use Supabase and Cloudflare, so that visitors need no account.

### Stage 4: rules paint more detail where the eye looks first

These five rules add the most visible richness for their cost. Each one is tested on Poppelsdorf
and Dottendorf, with a before-and-after crop, before any city render.

- **Contact shadows.** Ground darkens for 1 to 2 px at wall bases and under eaves, from the depth
  layer.
- **Roof rows.** Pitched roofs get thin rows of tiles or slate along the slope.
- **Hedges and shrubs.** Plants 0.5 to 2 m high in nDOM50 become low green masses. Today they are
  flat ground.
- **Window styles.** Windows follow building type and storey height, for example tall, arched
  windows in dense Gründerzeit blocks.
- **Rhine ripples.** Open water gets a quiet pattern instead of one flat colour.

### Stage 5: one final render turns the city in four directions

`Camera` in `projection.py` gains an azimuth, and `scene.py`, `city.py` and `tiles.py` write
`tiles/<direction>/…`. The sun stays the aerial photo's sun, so shadows agree in every view. A
compass in the menu, and the R key, turn the view around its current centre.

- **Render.** Four directions take about 12 CPU hours, about 6 hours on 2 workers.

### Four directions fit on GitHub Pages if fields and forests drop their finest level

The hosting test of 2026-12-14 found that bytes are the limit, not files. GitHub Pages caps a site
at 1 GB, and four directions of today's site make about 1.15 GB. Dropping the finest level of
tiles that show almost only plants brings them to about 0.91 GB.

- **Range requests work.** The live site answered a byte range of a tile with `206 Partial
  Content` and `Access-Control-Allow-Origin: *`. Archives read by range would therefore work.
- **Archives don't help here.** GitHub Pages limits the site's size, not its number of files, so
  the 24,000 files are no problem. Archives matter only on hosts with a file cap, such as
  Cloudflare's 20,000.
- **Re-encoding doesn't help.** Tiles are already lossless WebP at the slowest, smallest
  setting: a fresh encode saves 3%, and indexed PNG is 21% larger.
- **Thinning the finest level does.** Today's finest level holds 180 MB in 4,405 tiles. Of
  these, 1,486 tiles (60 MB, 33%) are at least 90% trees, grass, fields or forest floor.
- **The cost of thinning.** Zoomed fully in over the Kottenforst or a field, the viewer would
  enlarge the next level twice. Buildings, streets and gardens keep full detail.
- **Recommendation.** Render four directions and drop the finest level only where a tile is at
  least 90% plants, for about 0.91 GB. If a direction grows past about 240 MB, Kaya chooses
  between three directions and another free host.

## The plan keeps what makes Bonn trustworthy

- **Measured geometry.** No building, tree or window is invented by a model.
- **Reproducible renders.** The same inputs give the same tiles, byte for byte.
- **€0 and CC BY 4.0.** Anyone may reuse the map, including commercially.
- **No request leaves GitHub.** Weather arrives from the club's own repository.
- **The whole city.** All 141 km², not only the centre.

## Four risks have early checks

| Risk | Check | Response |
|---|---|---|
| The palette swap misses colours | compare decoded tiles with the palette in a test | store tiles as indexed PNG |
| Four directions outgrow 1 GB | measured 2026-12-14: about 1.15 GB, 0.91 GB thinned | thin plant-only tiles, then a host decision |
| DWD changes its file format | the script refuses the file, the last good values stay, and a daily check fails | fix the parser |
| GitHub drops scheduled weather runs | a daily check fails when the map could not show the weather | each run starts the next one |
| A stage grows the site past 1 GB | measure the site size after each stage | drop zoom levels, or stop the stage |

## Sources

- [Zürich, isometrisch: info](https://zurich.isomap.app/info/) and
  [credits](https://zurich.isomap.app/info/credits.html), read 2026-12-14.
- [Basel, isometrisch: info](https://basel.isomap.app/info/) and
  [credits](https://basel.isomap.app/info/credits.html), read 2026-12-14.
- [DWD legal notice](https://www.dwd.de/EN/service/legal_notice/legal_notice.html): open data
  under CC BY 4.0.
- [VRS GTFS timetable](https://www.opendata-oepnv.de/ht/de/organisation/verkehrsverbuende/vrs/startseite),
  CC BY: recorded for later, not in this plan.
