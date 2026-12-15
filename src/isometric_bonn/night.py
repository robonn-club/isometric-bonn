"""Night: one tile set for day and night, through twin colours.

Every palette colour has an even blue value (style.Palette makes sure). A pixel whose blue
is one step higher, odd, is that colour's lit twin. By day nobody can tell one step of blue
apart, so the tiles look the same as before. At night the viewer swaps colours: a plain
colour turns into its moonlit version, a lit twin into its lamp-lit one. So a lit window
glows warm, a lamp head shines, and the pavement around a lamp turns golden.

What is lit is decided in the render (style.py): a stable share of real windows, every lamp
head, and the ground around each lamp. The zoomed-out levels keep the same share of lit
pixels (tiles.halve), so the city still sparkles from afar.

`palette` writes the colour swap for the viewer: for each palette colour its night colour
and its lit colour, from the rules in style.yaml (look.night).
"""

from __future__ import annotations

import numpy as np

LIT = 1  # blue's lowest bit


def is_lit(img: np.ndarray) -> np.ndarray:
    """True where a pixel (..., 3 or 4) is a lit twin."""
    return (img[..., 2] & LIT).astype(bool)


def base(img: np.ndarray) -> np.ndarray:
    """The day colours: lit twins back to their palette colour."""
    out = img.copy()
    out[..., 2] &= 0xFF ^ LIT
    return out


def mark(img: np.ndarray, lit: np.ndarray) -> np.ndarray:
    """Turn the pixels in `lit` into their lit twins (in place) and return the image."""
    img[..., 2] |= lit.astype(img.dtype) * LIT
    return img


def _hex(c: str) -> np.ndarray:
    return np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], dtype=np.float64)


def _lin(rgb):
    return (np.asarray(rgb, dtype=np.float64) / 255.0) ** 2.2


def _srgb(lin):
    return np.clip(np.round(np.clip(lin, 0, 1) ** (1 / 2.2) * 255), 0, 255).astype(np.uint8)


def moonlit(rgb: np.ndarray, cfg: dict) -> np.ndarray:
    """(k, 3) day colours as they look by night: darker, bluer and greyer."""
    lin = _lin(rgb)
    grey = lin @ np.array([0.2126, 0.7152, 0.0722])
    lin = lin + (grey[:, None] - lin) * float(cfg["desaturate"])
    return _srgb(lin * np.array(cfg["moonlight"], dtype=np.float64))


def lamplit(rgb: np.ndarray, cfg: dict) -> np.ndarray:
    """(k, 3) day colours lit by a street lamp at night: their moonlit colour plus warm light."""
    lin = _lin(rgb)
    moon = _lin(moonlit(rgb, cfg))
    light = _lin(_hex(cfg["lamp_light"])) * float(cfg["lamp_strength"])
    return _srgb(moon + lin * light)


def palette(ramps: dict, cfg: dict) -> dict:
    """The colour swap the viewer applies at night.

    Returns {"day", "night", "lit"}: three lists of 0xRRGGBB integers in palette order. A day
    colour turns into its night colour; its lit twin (blue + 1) into its lit colour. Ramps
    named in cfg["lit"] (windows, lamp heads) have their own lit colours, one per step;
    every other colour is lamp-lit.
    """
    from .style import Palette  # style imports this module

    pal = Palette.from_ramps(ramps)
    night = moonlit(pal.rgb, cfg)
    lit = lamplit(pal.rgb, cfg)
    for name, colours in cfg.get("lit", {}).items():
        r = pal.rid(name)
        for step in range(int(pal.lengths[r])):
            lit[pal.offsets[r] + step] = _hex(colours[min(step, len(colours) - 1)])

    def ints(a):
        a = np.asarray(a, dtype=np.int64)
        return ((a[:, 0] << 16) | (a[:, 1] << 8) | a[:, 2]).tolist()

    return {"day": ints(pal.rgb), "night": ints(night), "lit": ints(lit)}
