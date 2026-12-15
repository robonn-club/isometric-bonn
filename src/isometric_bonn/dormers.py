"""Dormers: the small roof boxes LoD2 leaves out.

NRW's LoD2 gives each roof its standard shape (gable, hip, mansard) but no dormers, and
Bonn's pitched roofs are full of them. The height model (nDOM50) still shows them: a small
rise above the LoD2 roof face under it. Where such a rise is dormer-sized, is not a plant and
sits on a sloping roof face, a box is added to the building: a front wall facing down the
slope (with a window, drawn by style.py like any wall), slate cheeks and a shallow shed roof.

Chimneys are too small to count and solar panels too low; trees over a roof are plants; flat
roofs are skipped, so stairwells and machinery stay as LoD2 has them. Churches are skipped
too, since churches.py restores what their roofs lack.

Dormers are decided per 1 km LoD2 tile from that tile's own buildings and the rasters around
them, so every window draws the same boxes (a building listed in two tiles comes out the
same from both, and joins once).
"""

from __future__ import annotations

import json
import os
import zlib
from pathlib import Path

import numpy as np
import shapely
from scipy import ndimage

from . import churches, citygml, mend
from .fetch import local_file
from .projection import SUBPIXEL
from .rasterize import rasterize
from .rasters import mosaic

TRIS = 10       # triangles per dormer (_dormer_mesh)
FACES = 5       # front wall, roof, two cheeks, back
PAD_M = 3.0     # raster margin around a tile's buildings
INSET_M = 0.3   # a dormer stays this far inside its roof face's edges
RIDGE_GAP_M = 0.4  # and its top this far below the face's highest point
CFG_KEYS = ("dormer_min_excess", "dormer_max_excess", "dormer_min_area", "dormer_max_area",
            "dormer_max_ndvi", "dormer_min_slope", "dormer_min_front", "dormer_max_per_face")
POLY_TOP = -(1 << 40)  # every dormer polygon id is at or below this
VERSION = 3     # bump when the detection changes, so cached tables are rebuilt


def eligible(function: str) -> bool:
    """Buildings that can carry dormers: ALKIS buildings (31001_*) other than churches,
    garages and car parks."""
    n = churches.function_number(function)
    return n > 0 and not churches.is_church(function) and not 2460 <= n <= 2465


def find(tri, tri_bld, tri_kind, tri_poly, tri_normal, nd, dg, dop, cfg):
    """Dormers on the given roofs. tri_* describe the roof triangles of some buildings (their
    building index, LoD2 polygon id and unit normal); nd, dg and dop are the height model,
    terrain and photo (rasters.Grid) around them.

    Returns per dormer: building index, (10, 3, 3) triangles, kinds and normals, and a face
    number (0-4) per triangle.
    """
    rows, cols = nd.data.shape
    res = nd.res
    roof = tri_kind == citygml.KIND_ROOF
    rt, rb, rp, rn = tri[roof], tri_bld[roof], tri_poly[roof], tri_normal[roof].astype(np.float64)
    empty = (np.zeros(0, np.int64), np.zeros((0, TRIS, 3, 3)), np.zeros((0, TRIS), np.uint8),
             np.zeros((0, TRIS, 3)), np.zeros((0, TRIS), np.int64))
    if len(rt) == 0:
        return empty
    x = np.rint((rt[:, :, 0] - nd.e0) / res * SUBPIXEL).astype(np.int64)
    y = np.rint((nd.n0 - rt[:, :, 1]) / res * SUBPIXEL).astype(np.int64)
    t_roof, d_roof = rasterize(x, y, -rt[:, :, 2], cols, rows)  # the topmost roof wins
    on = t_roof >= 0
    tr = np.where(on, t_roof, 0)
    roof_z = np.where(on, -d_roof, np.nan)

    # Cells inside one roof face: no neighbour on another face of LoD2. This keeps ridges,
    # hips and the steps between roof parts out, where the height model's smoothing makes
    # false rises; the eaves stay in, since dormers often stand right above them.
    face = np.where(on, rp[tr].astype(np.int64), np.iinfo(np.int64).min)
    inner = on.copy()
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                nb = np.roll(np.roll(face, dr, 0), dc, 1)
                inner &= (nb == face) | (np.roll(np.roll(on, dr, 0), dc, 1) == 0)
    inner[[0, -1], :] = False
    inner[:, [0, -1]] = False

    rr, cc = np.mgrid[0:rows, 0:cols]
    ce, cn = nd.e0 + (cc + 0.5) * res, nd.n0 - (rr + 0.5) * res
    dsm = dg.bilinear(ce, cn) + nd.data
    px = dop.nearest(ce, cn).astype(np.float64)
    ndvi = (px[..., 3] - px[..., 0]) / (px[..., 3] + px[..., 0] + 1e-6)
    nz = np.abs(rn[tr, 2])
    sloped = nz < np.cos(np.radians(cfg["dormer_min_slope"]))
    with np.errstate(invalid="ignore"):
        excess = np.where(inner, dsm - roof_z, -np.inf)
    ok = inner & sloped & (ndvi < cfg["dormer_max_ndvi"])
    # Hysteresis: a dormer has a core clearly above the roof, and its extent reaches out to
    # where the (smoothed) height model is half that high.
    core = ok & (excess > cfg["dormer_min_excess"])
    grown = ok & (excess > cfg["dormer_min_excess"] / 2)
    lab, n = ndimage.label(grown, structure=np.ones((3, 3), bool))
    if n == 0:
        return empty
    idx = np.arange(1, n + 1)
    has_core = np.asarray(ndimage.maximum(core, lab, idx)) > 0
    cells = ndimage.sum(np.ones_like(lab), lab, idx)
    area = cells * res * res
    top = np.asarray(ndimage.maximum(np.where(grown, excess, -np.inf), lab, idx))
    slices = ndimage.find_objects(lab)
    out_b, out_t, out_k, out_n, out_f = [], [], [], [], []
    per_face: dict[int, list] = {}
    for k in np.flatnonzero(has_core & (area >= cfg["dormer_min_area"]) & (area <= cfg["dormer_max_area"])
                            & (top <= cfg["dormer_max_excess"])):
        sl = slices[k]
        m = lab[sl] == k + 1
        # The face under the blob: the triangle under most of its cells (ties: the first).
        ts = tr[sl][m]
        vals, counts = np.unique(ts, return_counts=True)
        t0 = int(vals[np.argmax(counts)])
        face_tris = rt[rp == rp[t0]]
        box = _box(ce[sl][m], cn[sl][m], dsm[sl][m], face_tris, rn[t0], res, cfg)
        if box is None:
            continue
        per_face.setdefault(int(rp[t0]), []).append((float(area[k]), int(rb[t0]), box))
    for fid in sorted(per_face):
        # A face with more boxes than any real roof has is a misfit between LoD2 and the
        # height model (a roof rebuilt since); keep none of them.
        items = per_face[fid]
        if len(items) > cfg["dormer_max_per_face"]:
            continue
        for _, b, (t, kd, nrm, fc) in items:
            out_b.append(b)
            out_t.append(t)
            out_k.append(kd)
            out_n.append(nrm)
            out_f.append(fc)
    if not out_b:
        return empty
    return (np.asarray(out_b, np.int64), np.stack(out_t), np.stack(out_k), np.stack(out_n),
            np.stack(out_f))


def _box(e, n, z, face_tris, roof_normal, res, cfg):
    """The dormer box over one blob of cells (world positions e, n and surface heights z),
    on the roof face made of face_tris with the given normal; None if it is too low or too
    small. The box is shrunk until it stands on the face, at least INSET_M inside its edges,
    so it never hangs over the eaves."""
    nrm = np.asarray(roof_normal, np.float64)
    if nrm[2] < 0:
        nrm = -nrm
    down = nrm[:2] / (np.linalg.norm(nrm[:2]) + 1e-12)  # horizontal, down the slope
    side = np.array([-down[1], down[0]])
    p0 = np.asarray(face_tris[0][0], np.float64)

    def roof_z(pe, pn):  # the roof face's plane
        return p0[2] - (nrm[0] * (pe - p0[0]) + nrm[1] * (pn - p0[1])) / nrm[2]

    def world(uu, vv):
        return uu * down[0] + vv * side[0], uu * down[1] + vv * side[1]

    u = e * down[0] + n * down[1]
    v = e * side[0] + n * side[1]
    half = res / 2  # cell centres to cell edges
    lim = [u.min() - half, u.max() + half, v.min() - half, v.max() + half]  # u0 u1 v0 v1
    face = shapely.union_all(shapely.polygons(np.asarray(face_tris)[:, :, :2])).buffer(-INSET_M)
    if face.is_empty:
        return None
    shapely.prepare(face)
    corner_of = ((0, 2), (1, 2), (1, 3), (0, 3))  # back-left, front-left, front-right, back-right
    step = 0.25
    for _ in range(80):
        pts = [world(lim[a], lim[b]) for a, b in corner_of]
        inside = shapely.contains_xy(face, [q[0] for q in pts], [q[1] for q in pts])
        if inside.all():
            break
        k = int(np.flatnonzero(~inside)[0])
        a, b = corner_of[k]
        # Move whichever of the corner's two edges brings it closer to the face.
        best = None
        for edge in (a, b):
            trial = list(lim)
            trial[edge] += step if edge in (0, 2) else -step
            q = world(trial[a], trial[b])
            d = face.distance(shapely.Point(q))
            if best is None or d < best[0]:
                best = (d, trial)
        lim = best[1]
        if lim[1] - lim[0] < 0.8 or lim[3] - lim[2] < 1.0:
            return None
    else:
        return None
    u0, u1, v0, v1 = lim
    c_u, c_v = (u0 + u1) / 2, (v0 + v1) / 2
    z_front = float(roof_z(*world(u1, c_v)))
    # The top: the measured height, but below the face's own top, so a dormer on the far
    # slope never shows above the ridge (the height model rounds ridges off upwards).
    z_top = min(float(np.percentile(z, 90)), float(np.asarray(face_tris)[:, :, 2].max()) - RIDGE_GAP_M)
    if z_top - z_front < cfg["dormer_min_front"]:
        return None  # a bump on the roof, not a box with a front
    corners = [np.array(world(lim[a], lim[b])) for a, b in corner_of]
    z_low = min(float(roof_z(*c)) for c in corners) - 0.5
    z_tf = z_top - 0.12 * (u1 - u0)  # a shallow shed roof, falling to the front
    centre = np.array(world(c_u, c_v))
    tris, kinds, faces = _dormer_mesh(corners, z_low, z_front - 0.6, z_top, z_tf)
    return tris, kinds, _normals(tris, centre), faces


def _dormer_mesh(c, z_low, z_wall, z_back, z_front_top):
    """Triangles of a dormer over the corners c (back-left, front-left, front-right,
    back-right in plan): the front wall from z_wall up, the roof from z_back at the back
    to z_front_top at the front, cheeks and back down to z_low (inside the main roof)."""
    bl, fl, fr, br = (np.asarray(p, np.float64) for p in c)

    def p(xy, z):
        return np.r_[xy, z]

    W, R = citygml.KIND_WALL, citygml.KIND_ROOF
    quads = [  # (four points, kind, face)
        ((p(fl, z_wall), p(fr, z_wall), p(fr, z_front_top), p(fl, z_front_top)), W, 0),
        ((p(bl, z_back), p(fl, z_front_top), p(fr, z_front_top), p(br, z_back)), R, 1),
        ((p(bl, z_low), p(fl, z_low), p(fl, z_front_top), p(bl, z_back)), R, 2),
        ((p(fr, z_low), p(br, z_low), p(br, z_back), p(fr, z_front_top)), R, 3),
        ((p(br, z_low), p(bl, z_low), p(bl, z_back), p(br, z_back)), R, 4),
    ]
    tris, kinds, faces = [], [], []
    for (a, b, cc, d), kd, f in quads:
        tris += [[a, b, cc], [a, cc, d]]
        kinds += [kd, kd]
        faces += [f, f]
    return np.asarray(tris, np.float64), np.asarray(kinds, np.uint8), np.asarray(faces, np.int64)


def _normals(tris, centre):
    """Outward unit normals: the roof points up, the other faces away from the box's axis."""
    nrm = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
    out = tris.mean(1)[:, :2] - np.asarray(centre)[None, :2]
    flip = np.where(np.abs(nrm[:, 2]) > 0.5, nrm[:, 2] < 0, (nrm[:, :2] * out).sum(1) < 0)
    nrm[flip] *= -1
    return nrm


# --- one table per LoD2 tile ---------------------------------------------------------------

def _cfg_key(cfg) -> str:
    sub = {k: cfg[k] for k in CFG_KEYS}
    return f"{zlib.crc32(json.dumps([VERSION, mend.VERSION, sub], sort_keys=True).encode()):08x}"


def tile_table(data_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """The dormers of the buildings in one LoD2 tile: owner building ids and flat triangle
    arrays (triangles, kinds, normals, faces), TRIS triangles per dormer."""
    t = citygml.load_tile(data_dir, local_file(data_dir, "lod2", te, tn))
    ok_b = np.array([eligible(f) for f in t["bld_function"]], dtype=bool)
    keep = ok_b[t["tri_bld"]] & (t["tri_kind"] == citygml.KIND_ROOF) if len(ok_b) else np.zeros(0, bool)
    empty = {"gid": np.zeros(0, str), "tri": np.zeros((0, 3, 3)), "kind": np.zeros(0, np.uint8),
             "normal": np.zeros((0, 3)), "face": np.zeros(0, np.int64)}
    if not keep.any():
        return empty
    tri = t["tri"][keep]
    e_min, n_min = tri[..., 0].min() - PAD_M, tri[..., 1].min() - PAD_M
    e_max, n_max = tri[..., 0].max() + PAD_M, tri[..., 1].max() + PAD_M
    try:
        nd, dg, dop = _rasters(data_dir, e_min, n_min, e_max, n_max)
    except FileNotFoundError:
        # At the edge of what was fetched: this tile's own square, which every caller has.
        e_min, n_min = max(e_min, te * 1000.0), max(n_min, tn * 1000.0)
        e_max, n_max = min(e_max, te * 1000.0 + 1000), min(n_max, tn * 1000.0 + 1000)
        try:
            nd, dg, dop = _rasters(data_dir, e_min, n_min, e_max, n_max)
        except FileNotFoundError:
            return empty  # no height model here (beyond the state border): no dormers
    normal = t["poly_normal"][t["tri_poly"][keep]]
    b, tris, kinds, normals, faces = find(tri, t["tri_bld"][keep], t["tri_kind"][keep], t["tri_poly"][keep],
                                         normal, nd, dg, dop, cfg)
    if len(b) == 0:
        return empty
    return {"gid": np.repeat(np.asarray(t["bld_gmlid"])[b].astype(str), TRIS),
            "tri": tris.reshape(-1, 3, 3), "kind": kinds.reshape(-1), "normal": normals.reshape(-1, 3),
            "face": faces.reshape(-1)}


def _rasters(data_dir, e_min, n_min, e_max, n_max):
    nd = mosaic("ndom50", data_dir, e_min, n_min, e_max, n_max)
    dg = mosaic("dgm1", data_dir, max(e_min - 2, e_min // 1000 * 1000), max(n_min - 2, n_min // 1000 * 1000),
                min(e_max + 2, -(-e_max // 1000) * 1000), min(n_max + 2, -(-n_max // 1000) * 1000))
    dop = mosaic("dop10", data_dir, e_min, n_min, e_max, n_max)
    return nd, dg, dop


def cached_table(data_dir: Path, cache_dir: Path, te: int, tn: int, cfg: dict) -> dict[str, np.ndarray]:
    """tile_table, kept in cache_dir under a name that changes with the settings."""
    path = cache_dir / f"dormers_{te}_{tn}_{_cfg_key(cfg)}.npz"
    if path.exists():
        with np.load(path) as z:
            return {k: z[k] for k in z.files}
    tab = tile_table(data_dir, te, tn, cfg)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez(tmp, **tab)
    tmp.replace(path)
    return tab


def apply(b: dict, tabs: list[tuple[tuple[int, int], dict]]) -> dict:
    """The buildings `b` (as scene.load_buildings gives them) with the dormers of the tile
    tables added to their owners. A building listed in two tiles takes its dormers from the
    first tile only (both tables agree). Polygon ids are fixed by tile and position in its
    table, below anything LoD2 (positive) or churches.py (small negative) uses."""
    index = {str(g): i for i, g in enumerate(b["bld_gmlid"])}
    seen: set[str] = set()
    add = {k: [] for k in ("tri", "tri_bld", "tri_kind", "tri_normal", "tri_poly")}
    for (te, tn), tab in tabs:
        if len(tab["gid"]) == 0:
            continue
        gids = tab["gid"].astype(str)
        owner = np.array([index.get(g, -1) for g in gids], np.int64)
        fresh = np.array([g not in seen for g in gids], bool)
        keep = (owner >= 0) & fresh
        seen.update(set(gids.tolist()))
        if not keep.any():
            continue
        dormer = np.arange(len(gids)) // TRIS
        base = POLY_TOP - (((te % 1000) * 1000 + tn % 1000) << 20)
        add["tri"].append(tab["tri"][keep])
        add["tri_bld"].append(owner[keep])
        add["tri_kind"].append(tab["kind"][keep])
        add["tri_normal"].append(tab["normal"][keep])
        add["tri_poly"].append(base - dormer[keep] * FACES - tab["face"][keep])
    if not add["tri"]:
        return b
    out = dict(b)
    for k, parts in add.items():
        out[k] = np.concatenate([b[k]] + [p.astype(b[k].dtype) for p in parts])
    return out
