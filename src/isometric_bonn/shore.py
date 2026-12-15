"""The Rhine's banks: where the water really ends, and what floats on it or crosses it.

The cadastre's river reaches up the bank to its legal line, so drawn as it is, the water
climbs the slope and covers the gravel banks. This module finds the waterline instead:

- The photo decides. Water is near black in infrared, gravel, stone and grass are not.
- The terrain helps where the photo can't see: under bridges, and in deep shadow. Ground
  clearly above the river's level is bank, whatever the photo shows.
- Only land joined to the bank counts, so a ship or a wave in mid-river stays out.

The same pass sorts what rises above the water: the bridges (surveyed, from LoD2), the
boats (compact, with water beside them) and plants without any ground under them, which are
buoys or errors and are dropped.

Everything is decided once per 1 km tile and cached, like the lamps, so all windows draw
the same bank. Only the river itself (Fließgewässer, "Fluss") is handled; ponds and streams
keep the cadastre's edge.
"""

from __future__ import annotations

import functools
import json
import os
import sqlite3
import zlib
from pathlib import Path

import numpy as np
import shapely
from scipy import ndimage

from . import cars, citygml, dlm, landuse, rasters
from .fetch import local_file

VERSION = 2  # bump when the rules change, so cached tables are rebuilt
CFG_KEYS = ("tree_ndvi", "tree_min_height", "lamp_spacing_m", "shore_max_infrared", "shore_max_m",
            "shore_min_rise_m", "shore_smooth_m", "shore_shallow_m", "bridge_lamp_inset_m",
            "boat_min_height_m", "boat_min_area_m2", "boat_max_area_m2")

RES = 0.5         # metres per cell, the height model's grid
SIZE = 2000       # cells along a tile
MARGIN = 300      # cells read around a tile (150 m), so its edges know their surroundings
LAND, OPEN, SHALLOW, SHORE = 0, 1, 2, 3  # codes: outside the river, open water, water by the bank, dry bank
CODE, BRIDGE, LONE = 3, 4, 8  # bits of a cell: its code, "under a bridge", "a plant standing in the water"

BOAT = np.dtype([("e", "f8"), ("n", "f8"), ("z", "f8"), ("heading", "f8"), ("length", "f8"), ("width", "f8"),
                 ("hull", "f8"), ("cabin_at", "f8"), ("cabin_length", "f8"), ("cabin_height", "f8"),
                 ("colour", "u1")])
BOAT_TRIS = 24  # triangles of one boat


@functools.lru_cache(maxsize=2)
def rivers(data_dir: Path, key: str = "05314000"):
    """The cadastre's river area as one shape, a hand's breadth wider than drawn, so that it
    covers every cell the land-use raster calls water there."""
    con = sqlite3.connect(f"file:{landuse._gpkg_path(data_dir, key)}?mode=ro", uri=True)
    rows = con.execute("SELECT geometrie FROM Nutzung WHERE nutzart = 'Fließgewässer' AND bez = 'Fluss'")
    parts = [shapely.from_wkb(landuse._gpkg_wkb(blob)) for blob, in rows if blob is not None]
    con.close()
    river = shapely.union_all(parts).buffer(0.3) if parts else shapely.Polygon()
    shapely.prepare(river)
    return river


# --- the waterline -----------------------------------------------------------------------------

def disc(r: float) -> np.ndarray:
    k = int(np.ceil(r))
    y, x = np.mgrid[-k:k + 1, -k:k + 1]
    return x * x + y * y <= r * r


def wet_cells(nir, cfg) -> np.ndarray:
    """Water in the photo: near black in infrared, without single odd cells."""
    return ndimage.median_filter((nir < cfg["shore_max_infrared"]).astype(np.uint8), size=5) > 0


def risen(river, wet, z, hag, cfg, res: float = RES) -> np.ndarray:
    """Ground clearly above the river's level: bank, whatever the photo shows.

    The level is the highest smoothed water surface within 30 m. The terrain was surveyed on
    days with different water, so the level has steps; the highest one near by never takes the
    higher water for a bank. Only level ground counts as water surface: gravel in the shade of
    trees is as dark as water, but it slopes.
    """
    dy, dx = np.gradient(ndimage.gaussian_filter(z, 1.0 / res), res)
    calm = river & wet & (hag < 1.0) & (np.hypot(dx, dy) < 0.05)
    share = ndimage.uniform_filter(calm.astype(np.float64), 9)
    level = ndimage.uniform_filter(np.where(calm, z, 0.0), 9) / np.maximum(share, 1e-9)
    level = ndimage.maximum_filter(np.where(share > 0.5, level, -np.inf), size=int(60 / res) + 1)
    return np.isfinite(level) & (z > level + cfg["shore_min_rise_m"])


def waterline(river, wet, bank, plant, bridge, boat, isle, cfg, res: float = RES) -> np.ndarray:
    """Codes (LAND, OPEN, SHALLOW, SHORE) of a north-up grid.

    river: cells of the cadastre's river; wet: water in the photo; bank: ground above the
    river's level (risen); plant, bridge, boat: what stands on the cells; isle: gravel islands.
    """
    dry = ((~wet | plant) & ~bridge & ~boat) | bank
    # Joined to the bank, and near it. Gangways and cables are too thin to count.
    near = ndimage.distance_transform_edt(river) * res <= cfg["shore_max_m"]
    dry = ndimage.binary_opening((dry & near) | ~river, structure=disc(2.0 / res)) | ~river
    lab, _ = ndimage.label(dry)
    size = np.bincount(lab[~river], minlength=lab.max() + 1)
    size[0] = 0
    land = (size > 0)[lab] | isle
    # A clean line: the majority within the smoothing width.
    k = 2 * int(round(cfg["shore_smooth_m"] / res / 2)) + 1
    land = ndimage.uniform_filter(land.astype(np.float64), k) > 0.5
    water = river & ~land
    # Puddles behind the line belong to the bank.
    lab, n = ndimage.label(water)
    if n:
        size = np.bincount(lab.ravel()) * res * res
        size[0] = 0
        water = (size >= 400)[lab]
    code = np.where(river, np.where(water, OPEN, SHORE), LAND).astype(np.uint8)
    if water.any() and not water.all():
        deep = ndimage.distance_transform_edt(water) * res
        code[water & (deep <= cfg["shore_shallow_m"])] = SHALLOW
    return code


# --- what rises above the water ------------------------------------------------------------------

def boats(river, nir, wet, bank, rise, z, plant, taken, ndvi, px, e0, n0, cfg, res: float = RES):
    """What floats on the river: (BOAT records, their cells, cells of gravel islands).

    Boats are blobs the photo shows as not water, of a boat's size and shape. One that lies
    free in the water counts as it is, because the height model misses ships that moved. One
    along the bank must be a ship's size and rise above the water, or a stone bank would do.

    rise: height above the water of the photo's day; taken: cells of bridges and buildings.
    """
    # In mid-river nothing but a ship is brighter than water, so its dark parts count too.
    far = ndimage.distance_transform_edt(river) * res > 25
    solid = river & (~wet | (far & (nir > 45))) & ~bank & ~plant & ~taken
    thick = disc(1.5 / res)  # opening with it cuts gangways and ropes off
    core = ndimage.binary_opening(ndimage.binary_closing(solid, iterations=3), structure=thick) & river
    lab, n = ndimage.label(core)
    ashore = np.zeros(n + 1, dtype=bool)
    ashore[np.unique(lab[ndimage.binary_dilation(~river | bank | taken, iterations=4)])] = True
    ashore[0] = False
    high = solid & (rise > cfg["boat_min_height_m"])
    high = ndimage.binary_closing(high, iterations=4) & river & ~taken & ~bank
    moored = ndimage.binary_opening(high, structure=thick) & (ashore[lab] | (lab == 0))
    cells, isle = np.zeros(river.shape, dtype=bool), np.zeros(river.shape, dtype=bool)
    found = []
    for mask, free in ((core & ~ashore[lab], True), (moored, False)):
        blob, _ = ndimage.label(mask)
        for i, sl in enumerate(ndimage.find_objects(blob), 1):
            sl = tuple(slice(max(s.start - 6, 0), s.stop + 6) for s in sl)
            m = blob[sl] == i
            area = m.sum() * res * res
            if not cfg["boat_min_area_m2"] <= area <= cfg["boat_max_area_m2"]:
                continue
            ring = ndimage.binary_dilation(m, iterations=5) & ~ndimage.binary_dilation(m, iterations=2)
            afloat = (wet[sl] & river[sl])[ring].mean()
            if afloat < (0.7 if free else 0.4) or np.median(ndvi[sl][m]) > 0.05:
                continue  # ashore, a part of the quay, or bushes in the shade
            if np.median(nir[sl][m]) < 70 and np.median(rise[sl][m]) < 0.6:
                continue  # shallow water over gravel, or waves
            r_, _, b_ = (np.median(px[sl][m][:, k]) for k in range(3))
            if free and r_ - b_ > 10 and np.median(rise[sl][m]) < 0.6:
                if area >= 150:
                    isle[sl] |= m  # warm and flat: gravel
                continue
            # A landing stage beside a ship is cut off when the ship is most of the blob.
            hull = ndimage.binary_opening(m, structure=disc(3.0 / res))
            part, k = ndimage.label(hull)
            if k:
                size = np.bincount(part.ravel())[1:]
                if size.max() > 0.55 * m.sum():
                    m = part == size.argmax() + 1
            r, c = np.nonzero(m)
            e = e0 + (c + sl[1].start + 0.5) * res
            nn = n0 - (r + sl[0].start + 0.5) * res
            box = _fit(e, nn, rise[sl][m], res)
            if box is None or (not free and (box[3] < 50 or box[4] < 7)):
                continue
            rgb = np.array([[np.median(px[sl][m][:, k]) for k in range(3)]])
            found.append((*box[:2], float(np.median(z[sl][m])), *box[2:], cars.colour_of(rgb)[0]))
            cells[sl] |= ndimage.binary_dilation(blob[sl] == i, iterations=4)
    return np.array(found, dtype=BOAT), cells & river, isle


def _fit(e, n, h, res):
    """A boat's centre, heading, length, width, hull height and cabin from its cells, or None
    when the blob is not boat-shaped. The bow points away from the cabin."""
    ce, cn = e.mean(), n.mean()
    x = np.stack([e - ce, n - cn], 1)
    val, vec = np.linalg.eigh(x.T @ x)
    axis = vec[:, 1] if vec[0, 1] >= 0 else -vec[:, 1]
    u, v = x @ axis, x @ np.array([-axis[1], axis[0]])
    u0, u1 = np.percentile(u, [1, 99])
    v0, v1 = np.percentile(v, [4, 96])
    length, width = u1 - u0 + res, v1 - v0 + res
    if length < 8 or width < 2.5 or length < 1.6 * width or len(u) * res * res < 0.6 * length * width:
        return None
    um, vm = (u0 + u1) / 2, (v0 + v1) / 2
    # Without a measured height, a plain deck: low for a launch, higher for a ship.
    hull = float(np.clip(np.percentile(h, 30), 1.0 if length < 25 else 1.8, 3.0))
    tall = h > hull + 1.2
    at, cab, cab_h = (-0.2 * length, 0.35 * length, 1.8) if length < 25 else (-0.1 * length, 0.6 * length, 2.6)
    if tall.sum() * res * res > 6:
        t0, t1 = np.percentile(u[tall], [5, 95])
        at = (t0 + t1) / 2 - um
        cab = float(np.clip(t1 - t0, 0.15 * length, 0.75 * length))
        cab_h = float(np.clip(np.percentile(h[tall], 70) - hull, 1.8, 6.0))
    heading = np.arctan2(axis[1], axis[0])
    if at > 0:
        heading, at = heading + np.pi, -at
    at = max(at, -0.48 * length + cab / 2)  # the cabin stays on the deck, aft of the bow
    centre = (ce + um * axis[0] - vm * axis[1], cn + um * axis[1] + vm * axis[0])
    return (*centre, heading, length, width, hull, at, cab, cab_h)


def boat_geometry(b) -> tuple[np.ndarray, np.ndarray]:
    """Triangles of all boats and a subtype each, in the cars' colours: a dark hull with a
    pointed bow from below the water to the deck, the deck in the photo's colour, and a white
    cabin with windows. BOAT_TRIS triangles per boat."""
    if len(b) == 0:
        return np.zeros((0, 3, 3)), np.zeros(0, np.uint8)
    cos, sin = np.cos(b["heading"]), np.sin(b["heading"])
    hl, hw = b["length"] / 2, b["width"] / 2
    shoulder = hl - np.minimum(b["width"] * 1.1, b["length"] * 0.35)  # where the bow starts
    plan = [(-hl, -hw), (shoulder, -hw), (hl, 0 * hw), (shoulder, hw), (-hl, hw)]

    def at(x, y, z):
        return np.stack([b["e"] + x * cos - y * sin, b["n"] + x * sin + y * cos, z], -1)

    lo = [at(x, y, b["z"] - 0.5) for x, y in plan]
    hi = [at(x, y, b["z"] + b["hull"]) for x, y in plan]
    tris, subs = [], []
    for j in range(1, 4):  # the deck, a fan over five corners
        tris.append(np.stack([hi[0], hi[j], hi[j + 1]], 1))
        subs.append(b["colour"])
    for j in range(5):
        k = (j + 1) % 5
        tris += [np.stack([lo[j], lo[k], hi[k]], 1), np.stack([lo[j], hi[k], hi[j]], 1)]
        subs += [np.full(len(b), cars.BLACK)] * 2
    tris.append(np.stack([lo[0], lo[2], lo[4]], 1))  # most of the bottom, under water
    subs.append(np.full(len(b), cars.BLACK))
    deck = b["z"] + b["hull"]
    cx, cy = b["e"] + b["cabin_at"] * cos, b["n"] + b["cabin_at"] * sin
    cabin = cars._box(cx, cy, deck, deck + b["cabin_height"], b["cabin_length"] / 2, hw * 0.75, cos, sin)
    tri = np.concatenate([np.stack(tris, 1), cabin], 1)
    sub = np.concatenate([np.stack(subs, 1), np.full((len(b), 2), cars.WHITE), np.full((len(b), 8), cars.GLASS)], 1)
    return tri.reshape(-1, 3, 3), sub.reshape(-1).astype(np.uint8)


def bridge_lamps(bridge, river, skip, e0, n0, cfg, res: float = RES) -> np.ndarray:
    """Lamp positions (k, 2) along both long edges of every bridge, over the river only.

    skip: cells of bridges that carry a motorway, which has no street lamps.
    """
    lab, n = ndimage.label(bridge & ndimage.binary_dilation(river, iterations=20))
    spacing, inset = float(cfg["lamp_spacing_m"]), float(cfg["bridge_lamp_inset_m"])
    out = []
    for i in range(1, n + 1):
        r, c = np.nonzero(lab == i)
        if len(r) < 1000 or skip[r, c].any():
            continue
        x = np.stack([e0 + (c + 0.5) * res, n0 - (r + 0.5) * res], 1)
        vec = np.linalg.eigh(np.cov((x - x.mean(0)).T))[1]
        a = vec[:, 1] if vec[0, 1] >= 0 else -vec[:, 1]
        b = np.array([-a[1], a[0]])
        u, v = x @ a, x @ b
        # Stations count from the grid's origin, so the next tile goes on in step.
        for s in np.arange(np.ceil(u.min() / spacing), np.floor(u.max() / spacing) + 1) * spacing:
            near = np.abs(u - s) < 1.0
            if near.sum() < 10:
                continue
            for side in (v[near].min() + inset, v[near].max() - inset):
                out.append(s * a + side * b)
    if not out:
        return np.zeros((0, 2))
    out = np.array(out)
    ci = np.clip(((out[:, 0] - e0) / res).astype(int), 0, river.shape[1] - 1)
    ri = np.clip(((n0 - out[:, 1]) / res).astype(int), 0, river.shape[0] - 1)
    return out[river[ri, ci] & bridge[ri, ci]]


# --- one table per tile ----------------------------------------------------------------------------

def is_bridge(function) -> np.ndarray:
    """Whether LoD2 functions (ALKIS codes) are bridges or elevated ways, not tunnels."""
    return np.array([f.startswith("53001_18") and f[8:10] < "70" for f in np.asarray(function).astype(str)], dtype=bool)


def structures(data_dir: Path, te: int, tn: int):
    """Footprints of (buildings, bridges) in a tile and its neighbours, as shapes."""
    parts = {False: [], True: []}
    for de in (-1, 0, 1):
        for dn in (-1, 0, 1):
            try:
                t = citygml.load_tile(data_dir, local_file(data_dir, "lod2", te + de, tn + dn))
            except FileNotFoundError:
                continue
            ground = t["tri_kind"] == citygml.KIND_GROUND
            br = is_bridge(t["bld_function"])[t["tri_bld"][ground]]
            tri = t["tri"][ground][:, :, :2]
            parts[True].append(tri[br])
            parts[False].append(tri[~br])
    box = shapely.box(te * 1000.0 - 160, tn * 1000.0 - 160, te * 1000.0 + 1160, tn * 1000.0 + 1160)
    out = []
    for key in (False, True):
        g = shapely.polygons(np.concatenate(parts[key])) if parts[key] else np.zeros(0, object)
        g = g[shapely.intersects(g, box)] if len(g) else g
        out.append(shapely.union_all(g) if len(g) else shapely.Polygon())
    return tuple(out)


def _read_box(key: str, data_dir: Path, te: int, tn: int, fill):
    """One product on the 0.5 m grid of a tile and its margin; missing neighbours get `fill`."""
    n = SIZE + 2 * MARGIN
    centre = (np.arange(n) - MARGIN + 0.5) * RES
    first = None
    for de in (-1, 0, 1):
        for dn in (-1, 0, 1):
            cols = np.flatnonzero((centre >= de * 1000) & (centre < (de + 1) * 1000))
            # Rows run south from the tile's north edge.
            rows = np.flatnonzero((centre >= -dn * 1000) & (centre < (1 - dn) * 1000))
            try:
                a = rasters._read(key, local_file(data_dir, key, te + de, tn + dn))
            except FileNotFoundError:
                continue
            r = 1000.0 / a.shape[1]
            ci = ((centre[cols] - de * 1000) / r).astype(int)
            ri = ((centre[rows] + dn * 1000) / r).astype(int)
            if first is None:
                first = np.full((n, n) + a.shape[2:], fill, dtype=np.float32)
            first[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1] = np.asarray(a[ri[0]:ri[-1] + 1])[ri - ri[0]][:, ci]
    return first


def tile_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """Cells, boats and bridge lamps of one 1 km tile. A tile without river has no cells."""
    empty = {"cells": np.zeros((0, 0), np.uint8), "boats": np.zeros(0, BOAT), "lamps": np.zeros((0, 3))}
    river_shape = rivers(data_dir)
    e0, n0 = te * 1000.0 - MARGIN * RES, (tn + 1) * 1000.0 + MARGIN * RES
    tile = shapely.box(te * 1000.0, tn * 1000.0, te * 1000.0 + 1000, tn * 1000.0 + 1000)
    if not river_shape.intersects(tile):
        return empty
    n = SIZE + 2 * MARGIN
    c = (np.arange(n) + 0.5) * RES
    ee, nn = np.meshgrid(e0 + c, n0 - c)
    river = shapely.contains_xy(river_shape, ee, nn)
    px = _read_box("dop10", data_dir, te, tn, 0)
    z = _read_box("dgm1", data_dir, te, tn, 0).astype(np.float64)
    hag = _read_box("ndom50", data_dir, te, tn, 0)
    nir = px[..., 3]
    ndvi = (nir - px[..., 0]) / (nir + px[..., 0] + 1e-6)

    def on(shape):
        shapely.prepare(shape)
        return shapely.contains_xy(shape, ee, nn)

    houses, spans = structures(data_dir, te, tn)
    house, bridge = on(houses.buffer(1.0)), on(spans.buffer(0.5))
    axes = dlm.load(data_dir)
    fast = axes["road_lines"][(axes["road_class"] == dlm.MOTORWAY) & (axes["road_where"] == dlm.ON_BRIDGE)]
    motorway = on(shapely.union_all(fast).buffer(3.0)) if len(fast) else np.zeros_like(river)
    plant = (ndvi > cfg["tree_ndvi"]) & (hag > cfg["tree_min_height"]) & ~house & ~bridge
    plant = ndimage.binary_closing(ndimage.binary_opening(plant, iterations=1), iterations=1)
    wet = wet_cells(nir, cfg)
    bank = risen(river, wet, z, hag, cfg)
    # Heights above the water of the photo's day, which may be metres below the terrain's.
    seen = river & wet & (z > 1)
    today = np.median((z + hag)[seen]) if seen.any() else np.inf
    fleet, boat, isle = boats(river, nir, wet, bank, z + hag - today, z, plant, house | bridge, ndvi, px, e0, n0, cfg)
    code = waterline(river, wet, bank, plant, bridge, boat, isle, cfg)
    # Plants that touch no ground stand in the river: buoys, signs and matching errors.
    lab, _ = ndimage.label(plant)
    ground = np.isin(code, (LAND, SHORE))
    rooted = np.isin(lab, np.unique(lab[ground & plant]))
    lone = ndimage.binary_dilation(plant & ~rooted, iterations=2) & ~ground

    cells = code | np.where(bridge & river, BRIDGE, 0).astype(np.uint8) | np.where(lone, LONE, 0).astype(np.uint8)
    inner = slice(MARGIN, MARGIN + SIZE)
    lamp = bridge_lamps(bridge, river, bridge & motorway, e0, n0, cfg)
    ci = np.clip(((lamp[:, 0] - e0) / RES).astype(int), 0, n - 1)
    ri = np.clip(((n0 - lamp[:, 1]) / RES).astype(int), 0, n - 1)
    lamp = np.column_stack([lamp, ndimage.median_filter(z + hag, size=5)[ri, ci]])  # standing on the deck
    mine = lambda e, n: (e >= te * 1000) & (e < te * 1000 + 1000) & (n >= tn * 1000) & (n < tn * 1000 + 1000)  # noqa: E731
    return {"cells": cells[inner, inner], "boats": fleet[mine(fleet["e"], fleet["n"])],
            "lamps": lamp[mine(lamp[:, 0], lamp[:, 1])]}


def shore_dir(data_dir: Path) -> Path:
    """Where the per-tile tables are kept (derived from the cadastre, photo and heights)."""
    return data_dir / "norm" / "shore"


def cached_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """tile_table, kept under a name that changes with the settings."""
    key = zlib.crc32(json.dumps([VERSION, {k: cfg[k] for k in CFG_KEYS}], sort_keys=True).encode())
    path = shore_dir(data_dir) / f"shore_{te}_{tn}_{key:08x}.npz"
    if path.exists():
        with np.load(path) as f:
            return {k: f[k] for k in f.files}
    tab = tile_table(data_dir, te, tn, cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez_compressed(tmp, **tab)
    tmp.replace(path)
    return tab


def window(data_dir: Path, tiles, cfg, e0: float, n0: float, shape, clip=None):
    """Cells of a north-up 0.5 m grid (its north-west corner at e0, n0), with the boats and
    the bridge lamps around it, from the tables of `tiles`."""
    cells = np.zeros(shape, dtype=np.uint8)
    fleet, lamp = [np.zeros(0, BOAT)], [np.zeros((0, 3))]
    for te, tn in tiles:
        tab = cached_table(data_dir, te, tn, cfg)
        if tab["cells"].size == 0:
            continue
        c = int(round((te * 1000 - e0) / RES))
        r = int(round((n0 - (tn + 1) * 1000) / RES))
        r0, r1, c0, c1 = max(r, 0), min(r + SIZE, shape[0]), max(c, 0), min(c + SIZE, shape[1])
        if r0 < r1 and c0 < c1:
            cells[r0:r1, c0:c1] = tab["cells"][r0 - r:r1 - r, c0 - c:c1 - c]
        fleet.append(tab["boats"])
        lamp.append(tab["lamps"])
    fleet, lamp = np.concatenate(fleet), np.concatenate(lamp)
    e1, s1 = e0 + shape[1] * RES, n0 - shape[0] * RES

    def inside(e, n):
        ok = (e > e0) & (e < e1) & (n > s1) & (n < n0)
        return ok & shapely.contains_xy(clip, e, n) if clip is not None else ok

    return cells, fleet[inside(fleet["e"], fleet["n"])], lamp[inside(lamp[:, 0], lamp[:, 1])]
