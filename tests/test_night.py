"""Night: lit twins that vanish by day, keep their share when zoomed out, and swap to light."""

import numpy as np
import shapely
import yaml
from PIL import Image

from isometric_bonn import lamps, night
from isometric_bonn.cli import ROOT
from isometric_bonn.style import Palette, _lamp_glow, _lit_windows, _windows
from isometric_bonn.tiles import halve, save_tile

STYLE = yaml.safe_load((ROOT / "style" / "style.yaml").read_text())
RAMPS = yaml.safe_load((ROOT / "style" / "palette.yaml").read_text())["ramps"]
NIGHT = STYLE["look"]["night"]
LAMP_CFG = STYLE["render"]


def _luma(c):
    return 0.299 * ((c >> 16) & 255) + 0.587 * ((c >> 8) & 255) + 0.114 * (c & 255)


def test_palette_colours_are_even_and_apart():
    rgb = Palette.from_ramps(RAMPS).rgb
    assert not (rgb[:, 2] & night.LIT).any()  # odd blue is kept for lit twins
    assert len(np.unique(rgb, axis=0)) == len(rgb)  # so night can tell every colour apart


def test_a_lit_twin_is_one_step_of_blue():
    img = Palette.from_ramps(RAMPS).rgb[None].copy()
    lit = night.mark(img.copy(), np.ones(img.shape[:2], bool))
    assert (lit.astype(int) - img == [0, 0, 1]).all()
    assert night.is_lit(lit).all() and not night.is_lit(img).any()
    assert (night.base(lit) == img).all()


def test_lossless_webp_keeps_twins_exact(tmp_path):
    rgb = Palette.from_ramps(RAMPS).rgb
    rng = np.random.default_rng(1)
    img = rgb[rng.integers(0, len(rgb), (512, 512))]
    night.mark(img, rng.random((512, 512)) < 0.2)
    rgba = np.dstack([img, np.full((512, 512), 255, np.uint8)])
    save_tile(rgba, tmp_path / "t.webp")
    assert (np.asarray(Image.open(tmp_path / "t.webp").convert("RGBA")) == rgba).all()


def test_zooming_out_keeps_day_colours_and_the_share_of_lights():
    rgb = Palette.from_ramps(RAMPS).rgb
    rng = np.random.default_rng(2)
    img = rgb[rng.integers(0, 4, (1024, 1024))]
    lit = np.zeros((1024, 1024), bool)
    lit[:512] = rng.random((512, 1024)) < 0.3  # lights in the top half only
    twins = night.mark(img.copy(), lit)
    half = halve(twins)
    assert (night.base(half) == halve(img)).all()  # the day look ignores the lights
    quarter = halve(half)
    for out, k in ((half, 2), (quarter, 4)):
        share = night.is_lit(out[: 512 // k]).mean()
        assert abs(share - 0.3) < 0.02, (k, share)
        assert not night.is_lit(out[512 // k:]).any()
    # Transparent blocks stay dark.
    rgba = np.dstack([twins, np.zeros((1024, 1024), np.uint8)])
    assert not night.is_lit(halve(rgba)).any()


def test_night_palette_darkens_and_lights():
    pal = Palette.from_ramps(RAMPS)
    swap = night.palette(RAMPS, NIGHT)
    assert len(swap["day"]) == len(swap["night"]) == len(swap["lit"]) == len(pal.rgb)
    day, dark, lit = (np.array(swap[k]) for k in ("day", "night", "lit"))
    assert (_luma(dark) <= _luma(day) + 1).all()  # night is darker ...
    assert (_luma(lit) >= _luma(dark)).all()  # ... and light is brighter than night
    w = pal.offsets[pal.rid("window")]
    assert swap["lit"][w] == int(NIGHT["lit"]["window"][0][1:], 16)
    paving = pal.offsets[pal.rid("paving")] + 4
    assert _luma(lit[paving]) > _luma(dark[paving]) + 20  # the pavement under a lamp shows


def test_a_stable_share_of_windows_is_lit():
    # 300 buildings, each one wall of 4 storeys and 6 columns of home windows.
    nb = 300
    u = np.tile(np.linspace(0.2, 15.8, 160), (120, 1))
    hgt = np.repeat(np.linspace(0.1, 11.9, 120)[:, None], 160, 1)
    walls = np.ones(u.shape, bool)
    layers = {"wall_u": u, "wall_h": hgt, "wall_len": np.full(u.shape, 16.0),
              "bld_gmlid": np.array([f"DENW{i:06d}" for i in range(nb)])}
    win, _, row, col = _windows(layers, walls, np.full(u.shape, "home"))
    normal = np.zeros(u.shape + (3,), np.float32)
    normal[..., 1] = -1
    kinds = [("wall_plaster", "home")] * nb
    lit_by_building = []
    for b in range(nb):
        bw = np.full(u.shape, b)
        lit = _lit_windows(layers, normal, win, row, col, bw, kinds, NIGHT["lit_share"])
        assert (lit == _lit_windows(layers, normal, win, row, col, bw, kinds, NIGHT["lit_share"])).all()
        ids = row[win] * 100 + col[win]
        for i in np.unique(ids):  # a window is lit as a whole, or not at all
            assert len(np.unique(lit[win][ids == i])) == 1
        lit_by_building.append([lit[win][ids == i][0] for i in np.unique(ids)])
    share = np.mean(lit_by_building)
    assert abs(share - NIGHT["lit_share"]["home"]) < 0.03, share


def test_ground_glows_around_a_lamp():
    yy, xx = np.mgrid[0:61, 0:61]
    world = np.stack([(xx - 30) * 0.2, (yy - 30) * 0.2, np.zeros(xx.shape)], -1).astype(np.float32)
    layers = {"world": world, "lamp_world": np.array([[0.0, 0.0, 0.5]], np.float32)}
    where = np.ones(xx.shape, bool)
    out = _lamp_glow(layers, {"origin_px": [0, 0]}, where, NIGHT)
    d = np.hypot(world[..., 0], world[..., 1])
    near, far = NIGHT["lamp_glow_m"]
    assert out[d < near].all()
    ring = (d >= near) & (d < far)
    assert 0.4 < out[ring].mean() < 0.6  # every other pixel
    assert not out[d >= far].any()
    world[..., 2] = 8.0  # a bridge's deck high above the lamp's street
    assert not _lamp_glow(dict(layers, world=world), {"origin_px": [0, 0]}, where, NIGHT).any()


def test_lamps_stand_along_a_straight_road():
    road = shapely.box(-500, 100, 1500, 112)  # a 12 m street right across the tile
    box = shapely.box(0, 0, 1000, 1000)
    en = lamps.place([road], None, box, LAMP_CFG)
    spacing, inset = LAMP_CFG["lamp_spacing_m"], LAMP_CFG["lamp_inset_m"]
    for y in (100 + inset, 112 - inset):
        side = np.sort(en[np.isclose(en[:, 1], y), 0])
        assert abs(np.diff(side).mean() - spacing) < 1.5
        assert len(side) >= 1000 / spacing - 2
    assert len(en) == sum(np.isclose(en[:, 1], y).sum() for y in (100 + inset, 112 - inset))
    # A building standing in the road's land use (an arcade, a kiosk) has no lamp inside it.
    house = shapely.box(400, 105, 460, 130)
    kept = lamps.place([road], house, box, LAMP_CFG)
    assert not ((kept[:, 1] > 106) & (kept[:, 0] > 399) & (kept[:, 0] < 461)).any()
    assert len(kept) < len(en)


def test_lamp_geometry_is_a_pole_and_a_head():
    tri, sub = lamps.geometry([10.0], [20.0], [50.0], LAMP_CFG)
    assert tri.shape == (20, 3, 3) and (sub[:10] == lamps.POLE).all() and (sub[10:] == lamps.HEAD).all()
    assert tri[sub == lamps.HEAD][..., 2].min() >= 50 + LAMP_CFG["lamp_height_m"] - 1e-9
    assert np.ptp(tri[sub == lamps.POLE][..., 0]) <= LAMP_CFG["lamp_pole_m"] + 1e-9


def test_rendered_tiles_hold_palette_colours_only():
    """Lossless WebP must not drift: every pixel of a sample of real tiles, at full size and
    zoomed out, is a palette colour or its lit twin. Needs a city render in out/bonn."""
    import pytest

    from isometric_bonn.cli import OUT
    tiles = OUT / "bonn" / "tiles" / "ramp"
    if not (tiles / "0").exists():
        pytest.skip("needs a city render (isobonn city bonn)")
    pal = {tuple(c) for c in Palette.from_ramps(RAMPS).rgb}
    for level in ("0", "3"):
        files = sorted((tiles / level).glob("*.webp"))[::max(1, len(list((tiles / level).glob("*.webp"))) // 12)]
        for f in files:
            a = np.asarray(Image.open(f).convert("RGBA"))
            seen = {tuple(c) for c in night.base(a[a[..., 3] > 0][:, :3])}
            assert seen <= pal, (f, sorted(seen - pal)[:3])
