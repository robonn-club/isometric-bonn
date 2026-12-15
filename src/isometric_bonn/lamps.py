"""Street lamps, placed by rule along the edges of the cadastre's roads.

Bonn publishes no lamp positions that we found, so the map places them: one every
`lamp_spacing_m` along each edge of the road land use (ALKIS Nutzung "Straßenverkehr"), set
`lamp_inset_m` into the road from its edge, where the pavement is. A lamp that would stand
in or against a building is dropped, and motorways get none.

Lamps are decided once per 1 km tile and cached, like the dormers, so every window that
shows a lamp draws it in the same place. A lamp belongs to the tile it stands in; near a
tile's edge the spacing may be a little uneven, but no lamp is ever drawn twice.

Each lamp is a thin pole with a head on top. By day they are grey; the head and the ground
around the lamp carry the night's lit mark (night.py), so they glow after dark.
"""

from __future__ import annotations

import json
import os
import zlib
from pathlib import Path

import numpy as np
import shapely

from . import citygml, dlm, landuse
from .fetch import local_file

VERSION = 2      # bump when the placement changes, so cached tables are rebuilt
CFG_KEYS = ("lamp_spacing_m", "lamp_inset_m", "lamp_min_edge_m", "lamp_building_gap_m")
POLE, HEAD = 0, 1  # subtypes of the lamp triangles
REACH_M = 60.0     # roads this far beyond the tile still shape its edges


def place(roads, footprints, box, cfg) -> np.ndarray:
    """Lamp positions (k, 2) in `box` along the edges of the road polygons."""
    spacing, inset = float(cfg["lamp_spacing_m"]), float(cfg["lamp_inset_m"])
    area = box.buffer(REACH_M, join_style="mitre")
    roads = [g for g in roads if g.intersects(area)]
    if not roads:
        return np.zeros((0, 2))
    road = shapely.union_all(shapely.intersection(roads, area)).buffer(0)
    shapely.prepare(road)
    # The road's edges, without the cut along the reach box (that is no kerb).
    cut = area.exterior.buffer(0.05)
    edges = shapely.difference(road.boundary, cut)
    pts = []
    for line in shapely.get_parts(shapely.line_merge(edges) if not edges.is_empty else edges):
        length = line.length
        if length < float(cfg["lamp_min_edge_m"]):
            continue
        n = max(round(length / spacing), 1)
        for d in (np.arange(n) + 0.5) * length / n:
            a = line.interpolate(max(d - 0.5, 0))
            b = line.interpolate(min(d + 0.5, length))
            p = line.interpolate(d)
            tx, ty = b.x - a.x, b.y - a.y
            norm = np.hypot(tx, ty)
            if norm == 0:
                continue
            nx, ny = -ty / norm, tx / norm
            for side in (1, -1):  # step into the road, whichever side it lies on
                q = (p.x + side * inset * nx, p.y + side * inset * ny)
                if shapely.contains_xy(road, *q):
                    pts.append(q)
                    break
    if not pts:
        return np.zeros((0, 2))
    pts = np.array(pts)
    e0, n0, e1, n1 = box.bounds
    mine = (pts[:, 0] >= e0) & (pts[:, 0] < e1) & (pts[:, 1] >= n0) & (pts[:, 1] < n1)
    pts = pts[mine]
    if len(pts) and footprints is not None and not footprints.is_empty:
        near = shapely.dwithin(footprints, shapely.points(pts), float(cfg["lamp_building_gap_m"]))
        pts = pts[~near]
    return pts[np.lexsort((pts[:, 1], pts[:, 0]))] if len(pts) else pts


def tile_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """The lamps standing in one 1 km tile: {"en": (k, 2)} in EPSG:25832 metres."""
    polys, cls = landuse.load(data_dir)
    box = shapely.box(te * 1000.0, tn * 1000.0, te * 1000.0 + 1000, tn * 1000.0 + 1000)
    tree = shapely.STRtree(polys)
    idx = tree.query(box.buffer(REACH_M), predicate="intersects")
    roads = [polys[i] for i in idx if cls[i] in (landuse.ROAD, landuse.PEDESTRIAN)]
    en = place(roads, _footprints(data_dir, te, tn), box, cfg)
    return {"en": en[~on_motorway(dlm.load(data_dir), en)]}


def on_motorway(axes, en) -> np.ndarray:
    """Positions whose nearest road axis (within 25 m) is a motorway, which has no lamps."""
    if len(en) == 0:
        return np.zeros(0, dtype=bool)
    tree = shapely.STRtree(axes["road_lines"])
    (i, k), _ = tree.query_nearest(shapely.points(en), max_distance=25.0, return_distance=True, all_matches=False)
    out = np.zeros(len(en), dtype=bool)
    out[i] = axes["road_class"][k] == dlm.MOTORWAY
    return out


def _footprints(data_dir: Path, te: int, tn: int):
    """Building footprints of the tile and its neighbours (LoD2 ground surfaces)."""
    parts = []
    for de in (-1, 0, 1):
        for dn in (-1, 0, 1):
            try:
                t = citygml.load_tile(data_dir, local_file(data_dir, "lod2", te + de, tn + dn))
            except FileNotFoundError:
                continue
            g = t["tri"][t["tri_kind"] == citygml.KIND_GROUND]
            if len(g):
                parts.append(g[:, :, :2])
    if not parts:
        return None
    tri = np.concatenate(parts)
    box = shapely.box(te * 1000.0 - 5, tn * 1000.0 - 5, te * 1000.0 + 1005, tn * 1000.0 + 1005)
    polys = shapely.polygons(tri)
    polys = polys[shapely.intersects(polys, box)]
    return shapely.union_all(polys) if len(polys) else None


def _cfg_key(cfg) -> str:
    sub = {k: cfg[k] for k in CFG_KEYS}
    return f"{zlib.crc32(json.dumps([VERSION, sub], sort_keys=True).encode()):08x}"


def cached_table(data_dir: Path, cache_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """tile_table, kept in cache_dir under a name that changes with the settings."""
    path = cache_dir / f"lamps_{te}_{tn}_{_cfg_key(cfg)}.npz"
    if path.exists():
        with np.load(path) as z:
            return {k: z[k] for k in z.files}
    tab = tile_table(data_dir, te, tn, cfg)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez(tmp, **tab)
    tmp.replace(path)
    return tab


def _box(e, n, z0, z1, half):
    """The four sides and the top of square boxes around (e, n): (k, 10, 3, 3)."""
    corners = [(-half, -half), (half, -half), (half, half), (-half, half)]
    tris = []
    for i in range(4):
        (ax, ay), (bx, by) = corners[i], corners[(i + 1) % 4]
        p0 = np.stack([e + ax, n + ay, z0], -1)
        p1 = np.stack([e + bx, n + by, z0], -1)
        p2 = np.stack([e + bx, n + by, z1], -1)
        p3 = np.stack([e + ax, n + ay, z1], -1)
        tris += [np.stack([p0, p1, p2], 1), np.stack([p0, p2, p3], 1)]
    top = [np.stack([e + x, n + y, z1], -1) for x, y in corners]
    tris += [np.stack([top[0], top[1], top[2]], 1), np.stack([top[0], top[2], top[3]], 1)]
    return np.stack(tris, 1)


def geometry(e, n, z, cfg) -> tuple[np.ndarray, np.ndarray]:
    """Triangles of the lamps standing at (e, n) on ground height z, and a subtype per
    triangle (POLE or HEAD). The pole is about one pixel wide, the head about two."""
    e, n, z = (np.asarray(v, dtype=np.float64) for v in (e, n, z))
    if len(e) == 0:
        return np.zeros((0, 3, 3)), np.zeros(0, np.uint8)
    top = z + float(cfg["lamp_height_m"])
    pole = _box(e, n, z - 0.3, top, float(cfg["lamp_pole_m"]) / 2)
    head = _box(e, n, top, top + float(cfg["lamp_head_height_m"]), float(cfg["lamp_head_m"]) / 2)
    tri = np.concatenate([pole, head], 1).reshape(-1, 3, 3)
    sub = np.tile(np.r_[np.full(10, POLE), np.full(10, HEAD)], len(e)).astype(np.uint8)
    return tri, sub
