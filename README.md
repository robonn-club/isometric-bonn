# Isometric Bonn

All of Bonn as isometric pixel art, drawn by fixed rules from the state's open 3D data on one
laptop. A project of [Robonn](https://robonn.de).

## [Open the map →](https://robonn-club.github.io/isometric-bonn/)

Drag to move, scroll or pinch to zoom, and press 0 to see the whole city: 141 km² at 2.8 pixels per
metre, with buildings, trees and church towers placed from measured data. Rain, snow, fog and
cloud shadows show the weather over Bonn now.

## Run it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/), no GPU. This renders a 0.5 km² test area:

```sh
uv sync
uv run isobonn all poppelsdorf
```

Rendering the whole city, publishing and changing the look: [DEVELOPING.md](DEVELOPING.md). Plan
and status: [building-plan.md](building-plan.md).

## Credits and licences

The map's menu carries a short credit; the full credits are here. Data: Geobasis NRW, under Datenlizenz
Deutschland Zero 2.0 ([sources and licence status](SOURCES.md)). Weather: based on data from
Deutscher Wetterdienst, averaged over Bonn (CC BY 4.0). The idea follows Isometric NYC.
Code: [MIT](LICENSE). Map images and sprites: [CC BY 4.0](LICENSE-ART).
