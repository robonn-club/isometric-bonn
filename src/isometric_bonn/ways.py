"""Roads and railways, drawn from surveyed lines and edges.

Roads. The cadastre's road area is the whole street between the plots, measured. The
Basis-DLM (dlm.py) gives its middle line, and for classified roads the measured width of the
carriageway; for local streets it gives the lanes, counted at `lane_m` each. What lies
outside the carriageway and along the street's edge is pavement. Planted strips the photo
shows inside the road area stay green.

Tracks. Every railway line has a surveyed axis and its number of tracks. A single track runs
on the axis, a double one at the standard distance on both sides of it. Lines in tunnels are
left out; lines on bridges are drawn on the bridge.

The road cells are decided once per 1 km tile and cached, like the lamps. Tracks are not
cached: each pixel looks up its place on the nearest line, which is the same in every window.
"""

from __future__ import annotations

import functools
import json
import os
import zlib
from pathlib import Path

import numpy as np
import shapely
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely.ops import substring

from . import dlm, landuse, shore

VERSION = 1  # bump when the rules change, so cached tables are rebuilt
CFG_KEYS = ("lane_m", "pavement_max_m", "pavement_min_m", "road_green_min_m2", "tree_ndvi")
NONE, CARRIAGE, PAVEMENT, GREEN = 0, 1, 2, 3  # codes of the road cells
BED, SLEEPER, RAIL = 1, 2, 3  # codes of the track pixels
RES, SIZE, MARGIN = shore.RES, shore.SIZE, 120
BRIDGE_TOP = 9  # tracks on a surveyed bridge, with their run past its ends (see on_bridges)
BRIDGE_RUN_M = 60.0  # how far past its surveyed bridge an axis still lies on the bridge's slab


# --- points along lines ---------------------------------------------------------------------------

def along(lines, step: float):
    """Points every `step` metres along the lines: positions (k, 2), unit directions (k, 2),
    distance from the line's start, and the line each belongs to."""
    pos, ahead, dist, which = [], [], [], []
    for i, line in enumerate(lines):
        n = max(int(np.ceil(line.length / step)), 1)
        d = np.linspace(0, line.length, n + 1)
        a = shapely.get_coordinates(shapely.line_interpolate_point(line, np.maximum(d - 0.5, 0)))
        b = shapely.get_coordinates(shapely.line_interpolate_point(line, np.minimum(d + 0.5, line.length)))
        t = b - a
        pos.append(shapely.get_coordinates(shapely.line_interpolate_point(line, d)))
        ahead.append(t / (np.hypot(t[:, 0], t[:, 1])[:, None] + 1e-12))
        dist.append(d)
        which.append(np.full(len(d), i))
    if not pos:
        return np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0), np.zeros(0, int)
    return np.concatenate(pos), np.concatenate(ahead), np.concatenate(dist), np.concatenate(which)


def carriageway(width, lanes, lane_m: float) -> np.ndarray:
    """Metres of carriageway: the measured width, or the lanes where none is recorded."""
    lanes = np.where(lanes > 0, lanes, 2)
    return np.where(width > 0, width, np.where(lanes == 1, lane_m + 0.5, lanes * lane_m))


# --- roads ------------------------------------------------------------------------------------------

def classify(road, axis_m, half, street, ndvi, hag, cfg, res: float = RES) -> np.ndarray:
    """Codes (NONE, CARRIAGE, PAVEMENT, GREEN) of the road's cells.

    axis_m: distance to the nearest axis; half: half that axis's carriageway; street: whether
    that road has pavements at all (a motorway has none).
    """
    edge = ndimage.distance_transform_edt(road) * res - res / 2
    spare = axis_m + edge - half  # between the kerb and the plots, on this side of the axis
    walk = road & street & (axis_m > half) & (edge < cfg["pavement_max_m"]) & (spare >= cfg["pavement_min_m"])
    walk = ndimage.binary_opening(walk, iterations=1)
    green = road & (ndvi > 0.2) & (hag < 1.5)  # low plants; leaves over the road are higher
    lab, n = ndimage.label(ndimage.binary_opening(green, iterations=2))
    if n:
        size = np.bincount(lab.ravel()) * res * res
        size[0] = 0
        green = (size >= cfg["road_green_min_m2"])[lab]
    else:
        green = np.zeros_like(road)
    return np.where(road, np.where(green, GREEN, np.where(walk, PAVEMENT, CARRIAGE)), NONE).astype(np.uint8)


def tile_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """The road cells of one 1 km tile."""
    n = SIZE + 2 * MARGIN
    e0, n0 = te * 1000.0 - MARGIN * RES, (tn + 1) * 1000.0 + MARGIN * RES
    polys, cls = landuse.load(data_dir)
    road = landuse.raster(polys, cls, e0, n0, RES, (n, n)) == landuse.ROAD
    inner = slice(MARGIN, MARGIN + SIZE)
    if not road[inner, inner].any():
        return {"cells": np.zeros((0, 0), np.uint8)}
    c = (np.arange(n) + 0.5) * RES
    ax = dlm.load(data_dir)
    box = shapely.box(e0, n0 - n * RES, e0 + n * RES, n0)
    use = np.flatnonzero((ax["road_where"] != dlm.IN_TUNNEL) & shapely.intersects(ax["road_lines"], box))
    r, k = np.nonzero(road)
    axis_m = np.full(road.shape, np.inf)
    half, street = np.zeros(road.shape), np.zeros(road.shape, bool)
    if len(use):
        pos, _, _, which = along(ax["road_lines"][use], 1.0)
        d, i = cKDTree(pos).query(np.stack([e0 + c[k], n0 - c[r]], 1), distance_upper_bound=40)
        ok = np.isfinite(d)
        line = use[which[np.minimum(i, len(pos) - 1)]]
        wide = carriageway(ax["road_width"], ax["road_lanes"], cfg["lane_m"])
        axis_m[r, k] = d
        half[r, k] = wide[line] / 2
        street[r, k] = ok & (ax["road_class"][line] != dlm.MOTORWAY)
    cut = slice(shore.MARGIN - MARGIN, shore.MARGIN + SIZE + MARGIN)
    px = shore._read_box("dop10", data_dir, te, tn, 0)[cut, cut]
    hag = shore._read_box("ndom50", data_dir, te, tn, 0)[cut, cut]
    ndvi = (px[..., 3] - px[..., 0]) / (px[..., 3] + px[..., 0] + 1e-6)
    return {"cells": classify(road, axis_m, half, street, ndvi, hag, cfg)[inner, inner]}


def cached_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """tile_table, kept in data/norm/ways under a name that changes with the settings."""
    key = zlib.crc32(json.dumps([VERSION, {k: cfg[k] for k in CFG_KEYS}], sort_keys=True).encode())
    path = data_dir / "norm" / "ways" / f"ways_{te}_{tn}_{key:08x}.npz"
    if path.exists():
        with np.load(path) as f:
            return {k: f[k] for k in f.files}
    tab = tile_table(data_dir, te, tn, cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez_compressed(tmp, **tab)
    tmp.replace(path)
    return tab


def window(data_dir: Path, tiles, cfg, e0: float, n0: float, shape) -> np.ndarray:
    """Road cells of a north-up 0.5 m grid (its north-west corner at e0, n0)."""
    cells = np.zeros(shape, dtype=np.uint8)
    for te, tn in tiles:
        part = cached_table(data_dir, te, tn, cfg)["cells"]
        if part.size == 0:
            continue
        c, r = int(round((te * 1000 - e0) / RES)), int(round((n0 - (tn + 1) * 1000) / RES))
        r0, r1, c0, c1 = max(r, 0), min(r + SIZE, shape[0]), max(c, 0), min(c + SIZE, shape[1])
        if r0 < r1 and c0 < c1:
            cells[r0:r1, c0:c1] = part[r0 - r:r1 - r, c0 - c:c1 - c]
    return cells


def _ends(lines, reach: float):
    """The first and last `reach` metres of each line, from each end: (end point, part) pairs."""
    for line in lines:
        m = min(reach, line.length)
        a, b = line.coords[0], line.coords[-1]
        yield a, substring(line, 0, m)
        yield b, substring(line, line.length - m, line.length)


def on_bridges(lines, where, decks, reach: float = BRIDGE_RUN_M):
    """Axes that run on bridges, and a run of each line that goes on from their ends: (lines,
    the row each came from). The surveyed axis often leaves the bridge before its slab ends.

    decks: every road and railway on a bridge. A run that crosses one passes below it, so it
    is left out."""
    tree = shapely.STRtree(decks)
    up = np.flatnonzero(where == dlm.ON_BRIDGE)
    key = lambda p: (round(p[0], 1), round(p[1], 1))  # noqa: E731
    tips = {key(p) for line in lines[up] for p in (line.coords[0], line.coords[-1])}
    out, row = list(lines[up]), list(up)
    for i in np.flatnonzero(where == dlm.ON_GROUND):
        for p, part in _ends([lines[i]], reach):
            if key(p) not in tips:
                continue
            past = substring(part, 1, part.length) if key(part.coords[0]) == key(p) else substring(part, 0, part.length - 1)
            if len(tree.query(past, predicate="intersects")) == 0:
                out.append(part)
                row.append(i)
    return np.array(out, dtype=object), np.array(row, dtype=int)


def _decks(ax) -> np.ndarray:
    """Every surveyed axis on a bridge, of roads and railways."""
    return np.concatenate([ax[f"{k}_lines"][ax[f"{k}_where"] == dlm.ON_BRIDGE] for k in ("road", "rail")])


@functools.lru_cache(maxsize=2)
def _bridge_tree(data_dir: Path):
    """A tree of points along the roads on bridges, and the road each belongs to."""
    ax = dlm.load(data_dir)
    lines, row = on_bridges(ax["road_lines"], ax["road_where"], _decks(ax))
    pos, _, _, which = along(lines, 1.0)
    return cKDTree(pos), row[which]


def bridge_floor(data_dir: Path, e, n, cfg) -> np.ndarray:
    """What lies on a bridge at the points (e, n): the land-use class of a carriageway, a
    pavement or a railway, from the axes that run on bridges."""
    ax = dlm.load(data_dir)
    out = np.full(len(e), landuse.PAVEMENT, dtype=np.uint8)
    tree, row = _bridge_tree(data_dir)
    d, i = tree.query(np.stack([e, n], 1), distance_upper_bound=20)
    far = ~np.isfinite(d)
    line = row[np.minimum(i, len(row) - 1)]
    half = carriageway(ax["road_width"], ax["road_lanes"], cfg["lane_m"])[line] / 2
    fast = ax["road_class"][line] == dlm.MOTORWAY
    out[~far & ((d <= half) | fast)] = landuse.ROAD
    rails = _track_tree(data_dir, float(cfg["track_spacing_m"]), float(cfg["tram_spacing_m"]), (BRIDGE_TOP,))[0]
    if far.any() and rails is not None:  # a railway bridge is ballast from edge to edge
        out[far & np.isfinite(rails.query(np.stack([e, n], 1), distance_upper_bound=12)[0])] = landuse.RAIL
    return out


# --- tracks ---------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=4)
def _track_tree(data_dir: Path, spacing: float, tram_spacing: float, where: tuple[int, ...]):
    """A tree of points along every track's own middle line, with directions and stations."""
    ax = dlm.load(data_dir)
    if where == (BRIDGE_TOP,):
        axes, row = on_bridges(ax["rail_lines"], ax["rail_where"], _decks(ax))
    else:
        row = np.flatnonzero(np.isin(ax["rail_where"], where))
        axes = ax["rail_lines"][row]
    lines = []
    for line, i in zip(axes, row):
        if ax["rail_tracks"][i] < 2:
            lines.append(line)
            continue
        off = (tram_spacing if ax["rail_tram"][i] else spacing) / 2
        for side in (off, -off):
            lines += [g for g in shapely.get_parts(shapely.offset_curve(line, side)) if g.length > 1]
    pos, ahead, dist, _ = along(lines, 0.5)
    return (cKDTree(pos) if len(pos) else None), ahead, dist


def nearest_track(data_dir: Path, e, n, cfg, where):
    """For points (e, n): metres beside and along the nearest track, and the distance to it
    (infinite beyond 3 m)."""
    tree, ahead, dist = _track_tree(data_dir, float(cfg["track_spacing_m"]), float(cfg["tram_spacing_m"]), tuple(where))
    side, station, d = np.zeros(len(e)), np.zeros(len(e)), np.full(len(e), np.inf)
    if tree is None or len(e) == 0:
        return side, station, d
    p = np.stack([e, n], 1)
    d, i = tree.query(p, distance_upper_bound=3.0)
    ok = np.isfinite(d)
    v = p[ok] - tree.data[i[ok]]
    a = ahead[i[ok]]
    side[ok] = v[:, 1] * a[:, 0] - v[:, 0] * a[:, 1]
    station[ok] = dist[i[ok]] + (v * a).sum(1)
    d[ok] = np.hypot(v[:, 0], v[:, 1])
    return side, station, d


def track_code(side, station, d, cfg) -> np.ndarray:
    """BED, SLEEPER or RAIL (0 beside a track) for points placed by nearest_track."""
    off = np.abs(side)
    out = np.zeros(len(side), dtype=np.uint8)
    near = np.isfinite(d) & (d <= 1.6)
    out[near & (off <= 1.3)] = BED
    out[near & (off <= 1.3) & (np.mod(station, cfg["sleeper_spacing_m"]) < cfg["sleeper_spacing_m"] * 0.45)] = SLEEPER
    out[near & (np.abs(off - 0.72) <= cfg["rail_width_m"] / 2)] = RAIL
    return out
