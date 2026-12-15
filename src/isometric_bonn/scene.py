"""Render the data layers of one window of the map.

A window is a rectangle of the global pixel grid, snapped to 512 px tiles. Rendering it
records, per pixel: material, building, surface normal, depth, world position, the aerial
photo's colour and infrared there, sun shadow, and position on a wall. Styling then works
on these layers alone (style.py), so the look can change without the raw data.

Geometry:
- LoD2 roofs and walls. Wall bottoms are pushed 3 m into the ground so buildings on slopes
  never float above the terrain mesh.
- One height mesh at 0.5 m: bare ground (DGM1) plus trees, where trees are nDOM50 heights
  kept only where the photo's infrared says plants and no LoD2 footprint lies. Cars, signs
  and roof edges in nDOM50 are therefore dropped.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import shapely
from scipy import ndimage

from . import cars as carsmod
from . import churches, citygml, dlm, dormers, lamps, landuse, shore, trees, ways
from .fetch import local_file
from .projection import SUBPIXEL, Camera, sun_vector, tile_window
from .rasterize import rasterize
from .rasters import mosaic

# Materials in the `mat` layer.
EMPTY, GROUND, TREE, ROOF, WALL, WATER, DECK, TRUNK, CAR, LAMP = 0, 1, 2, 3, 4, 5, 6, 7, 8, 9
MATERIALS = {"empty": EMPTY, "ground": GROUND, "tree": TREE, "roof": ROOF, "wall": WALL, "water": WATER,
             "deck": DECK, "trunk": TRUNK, "car": CAR, "lamp": LAMP}

_ZK = math.sqrt(6) / 2


def ground_bounds(cam: Camera, ox: int, oy: int, w: int, h: int, zlo: float, zhi: float, margin: float):
    """Box of ground (E, N) whose points between heights zlo and zhi can appear in the window."""
    p = cam.px_per_m
    es, ns = [], []
    for sx in (ox, ox + w):
        for sy in (oy, oy + h):
            for z in (zlo, zhi):
                v = sx / p
                u = -(2 / p) * (sy + _ZK * p * z)
                es.append((u + v) / 2)
                ns.append((u - v) / 2)
    return min(es) - margin, min(ns) - margin, max(es) + margin, max(ns) + margin


def window_for(area: dict, style: dict, data_dir: Path | None = None):
    """Camera and window origin for an area; the centre height comes from DGM1 if present."""
    cam = Camera(float(style["camera"]["px_per_m"]))
    w, h = area["size_px"]
    ce, cn = area["center"]
    zc = float(area.get("center_height", 60.0))
    if data_dir is not None:
        g = mosaic("dgm1", data_dir, ce - 2, cn - 2, ce + 2, cn + 2)
        zc = float(g.bilinear(ce, cn))
    ox, oy = tile_window(cam, ce, cn, zc, w, h)
    if "origin_px" in area:  # an explicit window, e.g. one tile for the seam test
        ox, oy = (int(v) for v in area["origin_px"])
    return cam, ox, oy, w, h


def tiles_needed(area: dict, style: dict) -> list[tuple[int, int]]:
    """The 1 km data tiles a window needs, from a generous height range for Bonn."""
    cam, ox, oy, w, h = window_for(area, style)
    # A superset of what build_layers can ask for: it first reads heights 40-220 m with this
    # margin plus 2 m, then the real terrain range plus 80 m (at most about 275 m in Bonn).
    margin = float(style["render"].get("shadow_margin_m", 40)) + 22
    e0, n0, e1, n1 = ground_bounds(cam, ox, oy, w, h, 30.0, 300.0, margin)
    return [(e, n) for e in range(math.floor(e0 / 1000), math.floor(e1 / 1000) + 1)
            for n in range(math.floor(n0 / 1000), math.floor(n1 / 1000) + 1)]


# --- buildings ---------------------------------------------------------------------------

def load_buildings(data_dir: Path, tiles) -> dict[str, np.ndarray]:
    """Normalised LoD2 for several tiles, merged; a building listed in two tiles counts once."""
    parts, seen = [], set()
    offset = 0
    for te, tn in tiles:
        t = citygml.load_tile(data_dir, local_file(data_dir, "lod2", te, tn))
        keep_b = np.array([g not in seen for g in t["bld_gmlid"]], dtype=bool)
        seen.update(t["bld_gmlid"][keep_b].tolist())
        new_index = np.cumsum(keep_b) - 1 + offset
        keep_t = keep_b[t["tri_bld"]]
        parts.append({
            "tri": t["tri"][keep_t],
            "tri_bld": new_index[t["tri_bld"][keep_t]].astype(np.int32),
            "tri_kind": t["tri_kind"][keep_t],
            "tri_normal": t["poly_normal"][t["tri_poly"][keep_t]],
            "tri_poly": t["tri_poly"][keep_t].astype(np.int64) + (offset << 24),
            "bld_gmlid": t["bld_gmlid"][keep_b],
            "bld_function": t["bld_function"][keep_b],
            "bld_rooftype": t["bld_rooftype"][keep_b],
            "bld_height": t["bld_height"][keep_b],
        })
        offset += int(keep_b.sum())
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}


def _sink_wall_bottoms(tri, kind, poly, depth=3.0):
    """Lower the bottom vertices of each wall polygon, staying in the wall's plane."""
    walls = np.nonzero(kind == citygml.KIND_WALL)[0]
    if len(walls) == 0:
        return tri
    tri = tri.copy()
    pid = poly[walls]
    zmin_tri = tri[walls, :, 2].min(1)
    order = np.argsort(pid, kind="stable")
    uniq, start = np.unique(pid[order], return_index=True)
    zmin_poly = np.minimum.reduceat(zmin_tri[order], start)
    zmin = zmin_poly[np.searchsorted(uniq, pid)]
    bottom = tri[walls, :, 2] <= zmin[:, None] + 0.01
    z = tri[walls, :, 2]
    z[bottom] -= depth
    tri[walls, :, 2] = z
    return tri


# --- height mesh ---------------------------------------------------------------------------

def footprint_mask(tri_ground: np.ndarray, e0: float, n0: float, res: float, shape) -> np.ndarray:
    """Rasterise building ground triangles onto a north-up grid (True inside a footprint)."""
    if len(tri_ground) == 0:
        return np.zeros(shape, dtype=bool)
    x = np.rint((tri_ground[:, :, 0] - e0) / res * SUBPIXEL).astype(np.int64)
    y = np.rint((n0 - tri_ground[:, :, 1]) / res * SUBPIXEL).astype(np.int64)
    t, _ = rasterize(x, y, np.zeros(x.shape), shape[1], shape[0])
    return t >= 0


def height_mesh(ndom, dgm, dop, foot, cfg):
    """Vertex heights, tree height above ground, and the vegetation mask on the nDOM grid."""
    rows, cols = ndom.data.shape
    e = ndom.e0 + (np.arange(cols) + 0.5) * ndom.res
    n = ndom.n0 - (np.arange(rows) + 0.5) * ndom.res
    ee, nn = np.meshgrid(e, n)
    ground = dgm.bilinear(ee, nn)
    px = dop.nearest(ee, nn).astype(np.float32)
    ndvi = (px[..., 3] - px[..., 0]) / (px[..., 3] + px[..., 0] + 1e-6)
    hag = ndom.data
    veg = (ndvi > cfg["tree_ndvi"]) & (hag > cfg["tree_min_height"]) & ~foot
    veg = ndimage.binary_opening(veg, iterations=1)
    veg = ndimage.binary_closing(veg, iterations=1) & ~foot
    tree_h = np.where(veg, np.maximum(hag, 0), 0.0)
    tree_h = np.where(veg, ndimage.median_filter(tree_h, size=3), 0.0)
    # Open water is near black in infrared, darker than any shadow. A stand-in for the
    # plan's Basis-DLM water polygons, on the same global grid so tiles still match.
    # Bridges and other raised structures LoD2 lacks: tall, not plants, not a building, and
    # wider than a bus, so vehicles, signs and noise barriers drop out.
    k = int(cfg["deck_min_width_cells"])
    # A deck is flat (a bridge, a platform roof); a tree crown in shade is rough.
    mean = ndimage.uniform_filter(hag, 3)
    rough = np.sqrt(np.maximum(ndimage.uniform_filter(hag * hag, 3) - mean * mean, 0))
    deck = (hag > cfg["deck_min_height"]) & (ndvi < cfg["deck_max_ndvi"]) & (rough < cfg["deck_max_rough"]) & ~foot
    deck = ndimage.binary_opening(deck, structure=np.ones((k, k), bool))
    deck = ndimage.binary_closing(deck, iterations=2) & ~foot
    deck_h = np.where(deck, ndimage.median_filter(np.where(deck, hag, 0.0), size=5), 0.0)
    water = (px[..., 3] < cfg["water_max_infrared"]) & (ndvi < cfg["water_max_ndvi"]) & ~foot & ~veg & ~deck
    water = ndimage.binary_opening(water, iterations=2)
    water = ndimage.binary_closing(water, iterations=2) & ~foot
    return ee, nn, ground, tree_h.astype(np.float64), veg, water, deck_h.astype(np.float64), px


def mesh_triangles(z, cells):
    """Two triangles for each selected grid cell.

    Cell (r, c) spans the vertices (r, c), (r, c+1), (r+1, c+1), (r+1, c). It is split
    along the diagonal that best follows the surface.
    """
    cols = z.shape[1]
    r, c = np.nonzero(cells)
    a = r * cols + c
    b, cc, d = a + 1, a + cols + 1, a + cols
    zf = z.ravel()
    use_ac = (np.abs(zf[a] - zf[cc]) <= np.abs(zf[b] - zf[d]))[:, None]
    t1 = np.where(use_ac, np.stack([a, b, cc], 1), np.stack([a, b, d], 1))
    t2 = np.where(use_ac, np.stack([a, cc, d], 1), np.stack([b, cc, d], 1))
    return np.concatenate([t1, t2])


def deck_surface(deck_h, cfg):
    """Raised decks as slabs of fixed thickness, floating like the tree crowns, so a bridge
    keeps the river visible under it instead of becoming a dam."""
    is_d = deck_h > 0.5
    rim = ndimage.binary_dilation(is_d, structure=np.ones((3, 3), bool)) & ~is_d
    near = ndimage.maximum_filter(deck_h, size=3)
    h = np.where(is_d, deck_h, np.where(rim, np.maximum(near - cfg["deck_thickness"], 0.3), 0.0))
    t = is_d.astype(np.int8)
    cells = (t[:-1, :-1] + t[:-1, 1:] + t[1:, 1:] + t[1:, :-1]) >= 1
    return h, cells


def _side_normals(tri):
    """Normals of trunk and car faces, which are vertical sides as well as tops."""
    if len(tri) == 0:
        return np.zeros((0, 3))
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)


def markings(dop, lu, ndom, cfg, span=None):
    """Road markings, crossings and rails: bright lines thinner than about a metre, on the
    photo's own grid, on carriageways, bridges (`span`), squares, car parks and sports
    grounds. A white car is a wide blob and drops out."""
    a = dop.data.astype(np.float32)
    luma = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    rows, cols = luma.shape
    e = dop.e0 + (np.arange(cols) + 0.5) * dop.res
    n = dop.n0 - (np.arange(rows) + 0.5) * dop.res
    ri = np.clip(np.floor((ndom.n0 - n) / ndom.res).astype(np.int64), 0, lu.shape[0] - 1)
    ci = np.clip(np.floor((e - ndom.e0) / ndom.res).astype(np.int64), 0, lu.shape[1] - 1)
    cls = lu[ri[:, None], ci[None, :]]
    paved = np.isin(cls, [landuse.ROAD, landuse.PARKING, landuse.SQUARE, landuse.SPORTS])
    if span is not None:
        paved |= span[ri[:, None], ci[None, :]]
    bright = (luma > cfg["mark_luma"]) & paved
    thin = bright & ~ndimage.binary_opening(bright, structure=np.ones((3, 3), bool))
    lab, n_ = ndimage.label(thin, structure=np.ones((3, 3), bool))
    if n_ == 0:
        return thin
    size = np.bincount(lab.ravel())
    keep = size >= int(cfg["mark_min_cells"])
    keep[0] = False
    return keep[lab]


def _normals(tri):
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    n[n[:, 2] < 0] *= -1
    return n


def cells_in_window(vx, vy, ox, oy, w, h, pad=2):
    """Cells whose projected bounding box touches the window."""
    corners_x = (vx[:-1, :-1], vx[:-1, 1:], vx[1:, 1:], vx[1:, :-1])
    corners_y = (vy[:-1, :-1], vy[:-1, 1:], vy[1:, 1:], vy[1:, :-1])
    x0 = np.minimum.reduce(corners_x)
    x1 = np.maximum.reduce(corners_x)
    y0 = np.minimum.reduce(corners_y)
    y1 = np.maximum.reduce(corners_y)
    return (x1 >= ox - pad) & (x0 <= ox + w + pad) & (y1 >= oy - pad) & (y0 <= oy + h + pad)


# --- the render ------------------------------------------------------------------------------

def dormer_dir(data_dir: Path) -> Path:
    """Where the per-tile dormer tables are kept (derived from data/raw, like data/norm)."""
    return data_dir / "norm" / "dormers"


def lamp_dir(data_dir: Path) -> Path:
    """Where the per-tile lamp tables are kept (derived from the cadastre and LoD2)."""
    return data_dir / "norm" / "lamps"


def lamp_positions(data_dir: Path, tiles, cfg, box, clip=None) -> np.ndarray:
    """Lamps (k, 2) from the per-tile tables, inside the ground box (and the clip polygon)."""
    en = np.concatenate([np.zeros((0, 2))] + [lamps.cached_table(data_dir, lamp_dir(data_dir), te, tn, cfg)["en"]
                                              for te, tn in tiles])
    e0, n0, e1, n1 = box
    en = en[(en[:, 0] > e0) & (en[:, 0] < e1) & (en[:, 1] > n0) & (en[:, 1] < n1)]
    if clip is not None and len(en):
        en = en[shapely.contains_xy(clip, en[:, 0], en[:, 1])]
    return en


def build_layers(area: dict, style: dict, data_dir: Path, out_dir: Path, log=print, clip=None) -> Path:
    """Render one window's data layers to out_dir/<area name>/layers.npz.

    With `clip` (a shapely polygon, e.g. the city boundary), only ground, trees and buildings
    inside it are drawn; everything still casts shadows. Decisions use world positions only,
    so neighbouring windows agree.
    """
    t_start = time.time()
    cam, ox, oy, w, h = window_for(area, style, data_dir)
    cfg = style["render"]
    tiles = tiles_needed(area, style)
    log(f"window {w}x{h} px at ({ox}, {oy}); data tiles {tiles}")

    # Ground box with the real height range.
    e0, n0, e1, n1 = ground_bounds(cam, ox, oy, w, h, 40.0, 220.0, 60.0)
    dgm = mosaic("dgm1", data_dir, e0 - 2, n0 - 2, e1 + 2, n1 + 2)
    zlo, zhi = float(dgm.data.min()) - 5, float(dgm.data.max()) + 80
    e0, n0, e1, n1 = ground_bounds(cam, ox, oy, w, h, zlo, zhi, float(cfg.get("shadow_margin_m", 40)))
    ndom = mosaic("ndom50", data_dir, e0, n0, e1, n1)
    dop = mosaic("dop10", data_dir, e0, n0, e1, n1)
    log(f"rasters loaded ({time.time() - t_start:.0f} s)")

    # Buildings near the box, with the church towers LoD2 lacks and the crosses. Both come
    # from one table per render (city.run builds it for all windows), so windows agree.
    b = load_buildings(data_dir, tiles)
    tab = churches.load(Path(area["churches"])) if area.get("churches") else churches.table(data_dir, tiles, cfg)
    b, crosses = churches.apply(b, tab)
    # Dormers LoD2 lacks, one table per LoD2 tile (cached, so windows and areas share them).
    b = dormers.apply(b, [(t, dormers.cached_table(data_dir, dormer_dir(data_dir), *t, cfg)) for t in tiles])
    cen = b["tri"].mean(1)
    near = (cen[:, 0] > e0) & (cen[:, 0] < e1) & (cen[:, 1] > n0) & (cen[:, 1] < n1)
    for k in ("tri", "tri_bld", "tri_kind", "tri_normal", "tri_poly"):
        b[k] = b[k][near]
    b["tri"] = _sink_wall_bottoms(b["tri"], b["tri_kind"], b["tri_poly"])
    ground_tris = b["tri"][b["tri_kind"] == citygml.KIND_GROUND]
    foot = footprint_mask(ground_tris, ndom.e0, ndom.n0, ndom.res, ndom.data.shape)
    keep_bld = None
    if clip is not None:
        # A building belongs to the area when its footprint's centre does.
        nbt = len(b["bld_gmlid"])
        gmask = b["tri_kind"] == citygml.KIND_GROUND
        gc = b["tri"][gmask].mean(1)
        cnt = np.bincount(b["tri_bld"][gmask], minlength=nbt)
        ce_ = np.bincount(b["tri_bld"][gmask], weights=gc[:, 0], minlength=nbt) / np.maximum(cnt, 1)
        cn_ = np.bincount(b["tri_bld"][gmask], weights=gc[:, 1], minlength=nbt) / np.maximum(cnt, 1)
        keep_bld = np.zeros(nbt, dtype=bool)
        has = cnt > 0
        keep_bld[has] = shapely.contains_xy(clip, ce_[has], cn_[has])
    log(f"{len(np.unique(b['tri_bld']))} buildings, {len(b['tri'])} triangles "
        f"({time.time() - t_start:.0f} s)")

    # Height meshes: the ground everywhere, tree crowns and decks floating above it.
    ee, nn, ground, tree_h, veg, water_ir, deck_h, gpx = height_mesh(ndom, dgm, dop, foot, cfg)
    lu_polys, lu_cls = landuse.load(data_dir)
    lu = landuse.raster(lu_polys, lu_cls, ndom.e0, ndom.n0, ndom.res, ndom.data.shape)
    # The Rhine: its waterline, boats and bridge lamps; plants standing in the water go.
    river, fleet, bridge_lamp = shore.window(data_dir, tiles, cfg, ndom.e0, ndom.n0, ndom.data.shape, clip)
    code = river & shore.CODE
    lone = (river & shore.LONE) > 0
    veg = veg & ~lone
    tree_h = np.where(lone, 0.0, tree_h)
    hint = trees.conifer_hint(lu, gpx, landuse.FOREST_CLASSES, landuse.CONIFER, landuse.MIXED)
    crown_h, crown_lab, crown_info = trees.crowns(tree_h, veg, hint, ndom.e0, ndom.n0, ndom.res, cfg, photo=gpx)
    ch, c_cells, c_sub = trees.canopy_surface(crown_h, crown_lab, crown_info)
    zc = ground + ch
    deck_h = np.where(np.isin(lu, [landuse.ROAD, landuse.RAIL, landuse.WATER, landuse.VERGE, landuse.PATH,
                                    landuse.SQUARE, landuse.PARKING, landuse.PEDESTRIAN]) & (code == shore.LAND),
                      deck_h, 0.0)  # over the Rhine, LoD2 has the bridges and the rest are ships
    dh, d_cells = deck_surface(deck_h, cfg)
    zd = ground + dh
    e_flat, n_flat = ee.ravel(), nn.ravel()
    allowed = [landuse.ROAD, landuse.PARKING, landuse.SQUARE, landuse.BUILT, landuse.VERGE]
    found = carsmod.detect(ndom.data, veg, foot, deck_h, lu, allowed, gpx, ee, nn, ndom.res, cfg)
    car_tri, car_sub = carsmod.geometry(found, dgm.bilinear(found["e"], found["n"]) if len(found) else 0.0)
    boat_tri, boat_sub = shore.boat_geometry(fleet)
    trunk_tri = trees.trunks(crown_info, ee, nn, ground, cfg)
    # Street lamps, standing on the ground, or on a bridge's deck where one spans the road.
    lamp_en = lamp_positions(data_dir, tiles, cfg, (e0, n0, e1, n1), clip)
    lr = np.clip(np.floor((ndom.n0 - lamp_en[:, 1]) / ndom.res).astype(np.int64), 0, deck_h.shape[0] - 1)
    lc = np.clip(np.floor((lamp_en[:, 0] - ndom.e0) / ndom.res).astype(np.int64), 0, deck_h.shape[1] - 1)
    lamp_z = dgm.bilinear(lamp_en[:, 0], lamp_en[:, 1]) + deck_h[lr, lc] if len(lamp_en) else np.zeros(0)
    lamp_en = np.concatenate([lamp_en, bridge_lamp[:, :2]])
    lamp_z = np.concatenate([lamp_z, bridge_lamp[:, 2]])
    lamp_tri, lamp_sub = lamps.geometry(lamp_en[:, 0], lamp_en[:, 1], lamp_z, cfg)
    log(f"{len(crown_info['top'])} tree crowns, {len(found)} cars, {len(lamp_en)} lamps "
        f"({time.time() - t_start:.0f} s)")

    def verts(tris, z):
        """(n, 3, 3) vertex positions of grid triangles, built only for the triangles used."""
        return np.stack([e_flat[tris], n_flat[tris], z.ravel()[tris]], -1)

    # Sun shadows. Casters include everything near the window, not only what is visible
    # in it, so a pixel's shadow does not depend on where the window's edge is.
    sun = sun_vector(style["sun"]["azimuth"], style["sun"]["elevation"])
    cast_b = b["tri_kind"] != citygml.KIND_GROUND
    tree_tris = mesh_triangles(zc, c_cells)
    deck_tris = mesh_triangles(zd, d_cells)
    smap = ShadowMap(
        np.concatenate([b["tri"][cast_b], verts(tree_tris, zc), verts(deck_tris, zd), trunk_tri, car_tri,
                        boat_tri]),
        np.concatenate([b["tri_bld"][cast_b], np.full(len(tree_tris), -2), np.full(len(deck_tris), -3),
                        np.full(len(trunk_tri), -2), np.full(len(car_tri), -4), np.full(len(boat_tri), -4)]),
        sun, bounds_points(e0, n0, e1, n1, zlo, zhi), cfg["shadow_texel_m"])
    del tree_tris, deck_tris
    # Water: the cadastre's water bodies, plus small ponds the infrared finds in parks and
    # gardens (deep shadow on asphalt is as dark as water, so those must lie in the sun).
    ir_ok = np.isin(lu, [landuse.PARK, landuse.CEMETERY, landuse.MEADOW, landuse.BUILT, landuse.BARE])
    water_ir = water_ir & ir_ok
    cand = np.flatnonzero(water_ir)
    pts = np.stack([e_flat[cand], n_flat[cand], ground.ravel()[cand]], 1)
    water_ir = water_ir.copy()
    water_ir.ravel()[cand[smap.query(pts, -1, cfg["shadow_bias_m"], cfg["shadow_bias_m"])]] = False
    still = ((lu == landuse.WATER) & (code == shore.LAND)) | finish_water(water_ir, ndom.res, cfg["water_min_area_m2"])
    afloat = np.isin(code, (shore.OPEN, shore.SHALLOW)) & (lu == landuse.WATER)
    water = (still & (deck_h <= 0)) | afloat
    # The finer ground classes, from the measured banks and streets.
    lu = np.where((lu == landuse.WATER) & (code == shore.SHORE), landuse.SHORE, lu)
    street = ways.window(data_dir, tiles, cfg, ndom.e0, ndom.n0, ndom.data.shape)
    lu = np.where((lu == landuse.ROAD) & (street == ways.PAVEMENT), landuse.PAVEMENT, lu)
    lu = np.where((lu == landuse.ROAD) & (street == ways.GREEN), landuse.VERGE, lu).astype(np.uint8)
    del pts, cand
    log(f"shadow map and water ({time.time() - t_start:.0f} s)")

    def keep_inside(cells):
        if clip is not None:
            r_, c_ = np.nonzero(cells)
            ce_ = (ee[r_, c_] + ee[r_, c_ + 1]) / 2
            cn_ = (nn[r_, c_] + nn[r_ + 1, c_]) / 2
            cells[r_, c_] = shapely.contains_xy(clip, ce_, cn_)
        return cells

    vx, vy = cam.screen(ee, nn, ground)
    g_cells = keep_inside(cells_in_window(vx, vy, ox, oy, w, h))
    g_tris = mesh_triangles(ground, g_cells)
    wv = water.astype(np.int8)
    water_cell = (wv[:-1, :-1] + wv[:-1, 1:] + wv[1:, 1:] + wv[1:, :-1]) >= 3
    g_water = np.tile(water_cell[g_cells], 2)
    corners = lambda a: (a[:-1, :-1], a[:-1, 1:], a[1:, 1:], a[1:, :-1])  # noqa: E731
    in_river = np.logical_or.reduce(corners(afloat))
    deep = np.logical_and.reduce(corners(afloat & (code == shore.OPEN)))
    w_sub = np.where(in_river, np.where(deep, landuse.RIVER, landuse.SHALLOW), landuse.WATER)
    g_class = lu[:-1, :-1]
    g_class = np.where(in_river & (g_class == landuse.WATER), landuse.SHORE, g_class)  # half a cell of bank
    g_sub = np.tile(np.where(water_cell, w_sub, g_class)[g_cells], 2)
    vx, vy = cam.screen(ee, nn, zc)
    c_in = keep_inside(c_cells & cells_in_window(vx, vy, ox, oy, w, h))
    c_tris = mesh_triangles(zc, c_in)
    c_tri_sub = np.tile(c_sub[c_in], 2)
    vx, vy = cam.screen(ee, nn, zd)
    d_in = keep_inside(d_cells & cells_in_window(vx, vy, ox, oy, w, h))
    d_tris = mesh_triangles(zd, d_in)
    del vx, vy
    if clip is not None and len(found):
        inside_car = np.repeat(shapely.contains_xy(clip, found["e"], found["n"]), 20)  # 20 triangles a car
        car_tri, car_sub = car_tri[inside_car], car_sub[inside_car]
    car_tri, car_sub = np.concatenate([car_tri, boat_tri]), np.concatenate([car_sub, boat_sub])
    if clip is not None and len(trunk_tri):
        tc = trunk_tri.mean(1)
        inside_t = shapely.contains_xy(clip, tc[:, 0], tc[:, 1])
        trunk_tri = trunk_tri[inside_t]

    # Assemble the main render: buildings (roof, wall), ground, canopy, decks, trunks, cars, lamps.
    show = b["tri_kind"] != citygml.KIND_GROUND
    if keep_bld is not None:
        show &= keep_bld[b["tri_bld"]]
    btri = b["tri"][show]
    bsx, bsy = cam.screen(btri[..., 0], btri[..., 1], btri[..., 2])
    bin_ = ((bsx.max(1) >= ox - 2) & (bsx.min(1) <= ox + w + 2) &
            (bsy.max(1) >= oy - 2) & (bsy.min(1) <= oy + h + 2))
    btri = btri[bin_]
    bkind = b["tri_kind"][show][bin_]
    bbld = b["tri_bld"][show][bin_]
    bnorm = b["tri_normal"][show][bin_].astype(np.float64)
    bpoly = b["tri_poly"][show][bin_]

    gtri = verts(g_tris, ground)
    ctri = verts(c_tris, zc)
    dtri = verts(d_tris, zd)
    tri = np.concatenate([btri, gtri, ctri, dtri, trunk_tri, car_tri, lamp_tri])
    mat = np.concatenate([np.where(bkind == citygml.KIND_ROOF, ROOF, WALL),
                          np.where(g_water, WATER, GROUND), np.full(len(ctri), TREE),
                          np.full(len(dtri), DECK), np.full(len(trunk_tri), TRUNK),
                          np.full(len(car_tri), CAR), np.full(len(lamp_tri), LAMP)]).astype(np.uint8)
    sub = np.concatenate([np.zeros(len(btri), np.uint8), g_sub,
                          c_tri_sub, np.zeros(len(dtri) + len(trunk_tri), np.uint8), car_sub,
                          lamp_sub]).astype(np.uint8)
    n_mesh = len(tri) - len(btri)
    bld = np.concatenate([bbld, np.full(n_mesh, -1)]).astype(np.int32)
    # Crowns are shaded from slightly smoothed heights, so their sides don't flicker column by column.
    smooth_c = ground + ndimage.gaussian_filter(ch, cfg["crown_shade_smooth"])
    normal = np.concatenate([bnorm, _normals(gtri), _normals(verts(c_tris, smooth_c)), _normals(dtri),
                             _side_normals(trunk_tri), _side_normals(car_tri), _side_normals(lamp_tri)])
    poly = np.concatenate([bpoly, np.full(n_mesh, -1)])
    if len(tri) == 0:  # nothing of the area falls in this window (a corner at a city's edge)
        mat, bld, sub = np.zeros(1, np.uint8), np.full(1, -1, np.int32), np.zeros(1, np.uint8)
        normal, poly = np.zeros((1, 3)), np.full(1, -1)
    log(f"main pass: {len(tri)} triangles ({len(btri)} building, {len(gtri)} ground, {len(ctri)} canopy, "
        f"{len(car_tri)} car, {len(lamp_tri)} lamp)")

    x, y = cam.snap(tri[..., 0], tri[..., 1], tri[..., 2], (ox, oy))
    dep = cam.depth(tri[..., 0], tri[..., 1], tri[..., 2])
    t_r = time.time()
    tri_id, depth = rasterize(x, y, dep, w, h)
    log(f"rasterised in {time.time() - t_r:.0f} s")

    hit = tri_id >= 0
    tid = np.where(hit, tri_id, 0)
    px_mat = np.where(hit, mat[tid], EMPTY).astype(np.uint8)
    px_bld = np.where(hit, bld[tid], -1).astype(np.int32)
    px_sub = np.where(hit, sub[tid], 0).astype(np.uint8)
    px_facet = np.where(hit, poly[tid] & 0x7FFFFFFF, -1).astype(np.int32)
    px_n = normal[tid]
    view = cam.view_dir()
    facing_away = (px_n @ view) > 0
    px_n[facing_away] *= -1  # we always see the outside of a closed surface
    gx = ox + np.arange(w) + 0.5
    gy = oy + np.arange(h) + 0.5
    sxg, syg = np.meshgrid(gx, gy)
    we, wn, wz = cam.world(sxg, syg, np.where(hit, depth, 0.0))
    photo = dop.nearest(we, wn)
    photo[~hit] = 0
    agl = wz - dgm.bilinear(we, wn)

    me = np.where((px_mat == TREE) | (px_mat == TRUNK), -2,
                  np.where(px_mat == DECK, -3, np.where(px_mat == CAR, -4, px_bld)))
    shadow = np.zeros(hit.shape, dtype=bool)
    shadow[hit] = smap.query(np.stack([we[hit], wn[hit], wz[hit]], 1), me[hit],
                             cfg["shadow_bias_m"], cfg["shadow_self_bias_m"])
    log(f"shadows done ({time.time() - t_start:.0f} s)")

    # Position on walls, for windows: metres along the wall and above its bottom.
    wall_u, wall_h, wall_len = wall_coords(b, poly, tid, hit & (px_mat == WALL), we, wn, wz)

    roof_rgb, roof_luma, roof_ndvi, roof_cells = roof_stats(b, dop, smap, cfg)
    # Bridges (LoD2 has them as structures): what lies on top, and the tracks, pixel by pixel.
    is_span = np.append(shore.is_bridge(b["bld_function"]), False)
    span = hit & (px_mat == ROOF) & is_span[px_bld] & (np.abs(px_n[..., 2]) > 0.6)
    if span.any():
        px_sub[span] = ways.bridge_floor(data_dir, we[span], wn[span], cfg)
    deck = hit & (px_mat == DECK) & (np.abs(px_n[..., 2]) > 0.6)
    flat = hit & (px_mat == GROUND)
    track = np.zeros(hit.shape, dtype=np.uint8)
    for where, level in ((span, (ways.BRIDGE_TOP,)), (deck, (dlm.ON_BRIDGE,)), (flat, (dlm.ON_GROUND,)),
                         (flat & (px_sub == landuse.RAIL), (dlm.ON_BRIDGE,))):
        if where.any():
            got = ways.track_code(*ways.nearest_track(data_dir, we[where], wn[where], cfg, level), cfg)
            track[where] = np.maximum(track[where], got)
    ground_tri = b["tri"][b["tri_kind"] == citygml.KIND_GROUND]
    spans = footprint_mask(ground_tri[is_span[b["tri_bld"][b["tri_kind"] == citygml.KIND_GROUND]]],
                           ndom.e0, ndom.n0, ndom.res, ndom.data.shape)
    mark = markings(dop, lu, ndom, cfg, spans)
    on_ground = flat | (span & (px_sub == landuse.ROAD))
    px_mark = np.zeros(hit.shape, dtype=bool)
    px_mark[on_ground] = mark[dop.index(we[on_ground], wn[on_ground])]

    # Crosses on church tops that land in this window (style.py draws them), with their
    # depth so that anything in front still hides them.
    e_ref, n_ref = float(area["center"][0]), float(area["center"][1])
    cross_ok = np.ones(len(crosses["bld"]), dtype=bool)
    if keep_bld is not None:
        cross_ok &= keep_bld[crosses["bld"]]
    cxyz = crosses["xyz"][cross_ok]
    csx, csy = cam.screen(cxyz[:, 0], cxyz[:, 1], cxyz[:, 2])
    cpx, cpy = np.rint(csx).astype(np.int64) - ox, np.floor(csy).astype(np.int64) - oy
    vis = (cpx >= -8) & (cpx < w + 8) & (cpy >= -2) & (cpy < h + 16)
    cross_xy = np.stack([cpx[vis], cpy[vis]], 1).astype(np.int32)
    # A spire's last metres are thinner than a pixel and drop out of the render, so a thin
    # rod joins the cross to the visible tip: half a pixel's width over the spire's flare.
    with np.errstate(divide="ignore"):
        rod = np.clip(np.rint(0.5 / crosses["slope"][cross_ok][vis]), 0, 10).astype(np.int32)
    cross_rod = np.stack([np.floor(csx[vis]).astype(np.int64) - ox, rod], 1).astype(np.int32)
    cross_depth = (cam.depth(cxyz[vis, 0], cxyz[vis, 1], cxyz[vis, 2]) - cam.depth(e_ref, n_ref, 0.0)).astype(np.float32)

    out = out_dir / area["name"]
    out.mkdir(parents=True, exist_ok=True)
    used = np.unique(px_bld[px_bld >= 0])
    remap = np.full(len(b["bld_gmlid"]), -1, dtype=np.int32)
    remap[used] = np.arange(len(used), dtype=np.int32)
    px_bld = np.where(px_bld >= 0, remap[np.maximum(px_bld, 0)], -1).astype(np.int32)
    np.savez_compressed(
        out / "layers.npz",
        mat=px_mat, bld=px_bld, sub=px_sub, mark=px_mark, span=span, track=track, facet=px_facet, normal=px_n.astype(np.float32),
        depth=np.where(hit, depth - cam.depth(e_ref, n_ref, 0.0), np.inf).astype(np.float32),
        world=np.stack([we - e_ref, wn - n_ref, wz], -1).astype(np.float32),
        photo=photo.astype(np.uint8), shadow=shadow, agl=agl.astype(np.float32),
        wall_u=wall_u.astype(np.float32), wall_h=wall_h.astype(np.float32),
        wall_len=wall_len.astype(np.float32),
        bld_function=b["bld_function"][used], bld_height=b["bld_height"][used],
        bld_gmlid=b["bld_gmlid"][used],
        bld_roof_rgb=roof_rgb[used].astype(np.float32), bld_roof_luma=roof_luma[used].astype(np.float32),
        bld_roof_ndvi=roof_ndvi[used].astype(np.float32), bld_roof_cells=roof_cells[used],
        bld_rooftype=b["bld_rooftype"][used], cross_xy=cross_xy, cross_depth=cross_depth,
        cross_rod=cross_rod,
        lamp_world=np.stack([lamp_en[:, 0] - e_ref, lamp_en[:, 1] - n_ref, lamp_z], -1).astype(np.float32),
    )
    meta = {
        "area": area["name"], "title": area.get("title", area["name"]),
        "origin_px": [ox, oy], "size_px": [w, h], "px_per_m": cam.px_per_m, "tile_px": 512,
        "center": area["center"], "sun": style["sun"], "buildings": int(len(used)),
        "triangles": int(len(tri)), "render_seconds": round(time.time() - t_start, 1),
    }
    (out / "layers.json").write_text(json.dumps(meta, indent=2) + "\n")
    log(f"layers saved to {out} ({time.time() - t_start:.0f} s)")
    return out


class ShadowMap:
    """Depth seen from the sun, on a global texel grid, so a point's shadow does not
    depend on which window asks."""

    def __init__(self, casters, owner, sun, bounds_pts, texel_m):
        self.sun, self.res, self.owner = sun, float(texel_m), owner
        ax = np.cross(sun, [0.0, 0.0, 1.0])
        self.ax = ax / np.linalg.norm(ax)
        self.ay = np.cross(self.ax, sun)
        bx, by = self._xy(bounds_pts)
        self.x0 = math.floor(bx.min()) - 2
        self.y1 = math.ceil(by.max()) + 2  # light space is y-down, like the screen
        self.w = math.ceil(bx.max()) - self.x0 + 3
        self.h = self.y1 - math.floor(by.min()) + 3
        cx, cy = self._xy(casters)
        self.tri, self.d = rasterize(np.rint((cx - self.x0) * SUBPIXEL).astype(np.int64),
                                     np.rint((self.y1 - cy) * SUBPIXEL).astype(np.int64),
                                     -(casters @ sun), self.w, self.h)

    def _xy(self, p):
        return (p @ self.ax) / self.res, (p @ self.ay) / self.res

    def query(self, pts, me, bias, self_bias):
        """True where something of another owner (or the same one, past self_bias) lies
        between the point and the sun."""
        rx, ry = self._xy(pts)
        col = np.clip(np.floor(rx - self.x0).astype(np.int64), 0, self.w - 1)
        row = np.clip(np.floor(self.y1 - ry).astype(np.int64), 0, self.h - 1)
        occ = self.tri[row, col]
        occ_owner = np.where(occ >= 0, self.owner[np.maximum(occ, 0)], -9)
        b = np.where(occ_owner == me, self_bias, bias)
        return (occ >= 0) & (self.d[row, col] < -(pts @ self.sun) - b)


def bounds_points(e0, n0, e1, n1, zlo, zhi):
    return np.array([[e, n, z] for e in (e0, e1) for n in (n0, n1) for z in (zlo, zhi)])


def finish_water(water, res, min_area):
    """Keep water bodies of at least `min_area` square metres."""
    lab, n = ndimage.label(water)
    if n == 0:
        return water
    sizes = np.bincount(lab.ravel()) * res * res
    keep = sizes >= min_area
    keep[0] = False
    return keep[lab]


def roof_stats(b, dop, smap, cfg):
    """Photo colour of every building's sunlit roof, measured on the photo's own grid.

    Done in world space, not from rendered pixels, so a building gets the same roof colour
    in every tile, however much of it a tile shows. Returns per-building means of red,
    green, blue (over the brighter half), brightness and infrared vegetation index.
    """
    nb = len(b["bld_gmlid"])
    roofs = b["tri_kind"] == citygml.KIND_ROOF
    rt, rb = b["tri"][roofs], b["tri_bld"][roofs]
    rows, cols = dop.data.shape[:2]
    x = np.rint((rt[:, :, 0] - dop.e0) / dop.res * SUBPIXEL).astype(np.int64)
    y = np.rint((dop.n0 - rt[:, :, 1]) / dop.res * SUBPIXEL).astype(np.int64)
    tri, dep = rasterize(x, y, -rt[:, :, 2], cols, rows)  # the topmost roof wins
    cell = tri >= 0
    r_i, c_i = np.nonzero(cell)
    owner = rb[tri[cell]]
    pts = np.stack([dop.e0 + (c_i + 0.5) * dop.res, dop.n0 - (r_i + 0.5) * dop.res, -dep[cell]], 1)
    lit = ~smap.query(pts, owner, cfg["shadow_bias_m"], cfg["shadow_self_bias_m"])
    px = dop.data[r_i, c_i].astype(np.float64)[lit]
    owner = owner[lit]
    luma = 0.299 * px[:, 0] + 0.587 * px[:, 1] + 0.114 * px[:, 2]
    ndvi = (px[:, 3] - px[:, 0]) / (px[:, 3] + px[:, 0] + 1e-6)

    def mean(groups, v):
        return np.bincount(groups, weights=v, minlength=nb) / np.maximum(np.bincount(groups, minlength=nb), 1)

    m_luma = mean(owner, luma)
    upper = luma >= m_luma[owner]
    rgb = np.stack([mean(owner[upper], px[upper, k]) for k in range(3)], 1)
    count = np.bincount(owner, minlength=nb)
    return rgb, m_luma, mean(owner, ndvi), count


def wall_coords(b, poly, tid, is_wall, we, wn, wz):
    """Metres along each wall polygon (from its left end), above its original bottom, and
    the polygon's length (negated for a dormer's front wall)."""
    wall_u = np.full(we.shape, np.nan)
    wall_h = np.full(we.shape, np.nan)
    wall_len = np.full(we.shape, np.nan)
    if not is_wall.any():
        return wall_u, wall_h, wall_len
    walls = b["tri_kind"] == citygml.KIND_WALL
    wp = b["tri_poly"][walls]
    wt = b["tri"][walls]
    wn_ = b["tri_normal"][walls].astype(np.float64)
    uniq, inv = np.unique(wp, return_inverse=True)
    horiz = np.stack([-wn_[:, 1], wn_[:, 0]], 1)
    horiz /= np.linalg.norm(horiz, axis=1, keepdims=True) + 1e-12
    proj = np.einsum("tvk,tk->tv", wt[:, :, :2], horiz)
    u0 = np.full(len(uniq), np.inf)
    np.minimum.at(u0, inv, proj.min(1))
    u1 = np.full(len(uniq), -np.inf)
    np.maximum.at(u1, inv, proj.max(1))
    zb = np.full(len(uniq), np.inf)
    np.minimum.at(zb, inv, wt[:, :, 2].min(1) + 3.0)  # undo the 3 m sink
    dir_ = np.zeros((len(uniq), 2))
    dir_[inv] = horiz
    pid = poly[tid[is_wall]]
    k = np.searchsorted(uniq, pid)
    k = np.clip(k, 0, len(uniq) - 1)
    ok = uniq[k] == pid
    pe, pn, pz = we[is_wall], wn[is_wall], wz[is_wall]
    u = pe * dir_[k, 0] + pn * dir_[k, 1] - u0[k]
    hh = pz - zb[k]
    wall_u[is_wall] = np.where(ok, u, np.nan)
    wall_h[is_wall] = np.where(ok, hh, np.nan)
    # A dormer's front wall reports its length negated, so style.py gives it one window.
    sign = np.where(uniq <= dormers.POLY_TOP, -1.0, 1.0)
    wall_len[is_wall] = np.where(ok, ((u1 - u0) * sign)[k], np.nan)
    return wall_u, wall_h, wall_len
