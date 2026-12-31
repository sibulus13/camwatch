"""Paper-towel wetness: split each towel into sections and mark each section dry, partly wet or wet.

  python towels.py <picture.jpg> <out.jpg>     one-picture proof

A wet towel turns grey; a dry one stays near white. Each towel is a hand-marked zone in
config.json (`leak_watch.zones`). watch.py reuses these pieces to follow the towels over time.

shortcut: zones are fixed pixel corners for the current camera position and towel layout;
re-mark them (or detect towels automatically) when the camera or the towels move.
"""
from __future__ import annotations

import argparse

import numpy as np
from PIL import Image, ImageDraw

from config import CONFIG, ConfigError, printable

if "leak_watch" not in CONFIG:  # watch.py and view.py import this module before they read the key
    raise SystemExit("config problem: leak_watch is missing from the config")

Point = tuple[float, float]

# towel name -> its corners in picture pixels, slightly inside the towel's edge,
# ordered top-left, top-right, bottom-right, bottom-left
ZONES: dict[str, list[Point]] = {
    name: [tuple(corner) for corner in corners] for name, corners in CONFIG["leak_watch"]["zones"].items()
}
WALL_PATCH: list[Point] = [tuple(corner) for corner in CONFIG["leak_watch"]["reference_patch"]]  # never gets wet
SECTIONS = 4  # sections per towel side
DRY_PERCENTILE = 95  # a towel's brightest pixels stand for "dry paper"
WET_RATIO = 0.86  # darker than this share of dry brightness counts as wet
SECTION_WET = 0.50  # a section with more wet area than this is wet
SECTION_DAMP = 0.15  # ... more than this is partly wet
RED, AMBER, GREEN, YELLOW = (230, 30, 30), (255, 170, 0), (30, 200, 60), (255, 255, 0)


def quad_point(corners: list[Point], u: float, v: float) -> Point:
    """Point at share u across and v down a four-corner zone."""
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = corners
    return (
        (1 - u) * (1 - v) * ax + u * (1 - v) * bx + u * v * cx + (1 - u) * v * dx,
        (1 - u) * (1 - v) * ay + u * (1 - v) * by + u * v * cy + (1 - u) * v * dy,
    )


def sections(corners: list[Point]) -> list[list[list[Point]]]:
    """The zone cut into SECTIONS x SECTIONS four-corner pieces, by row then column."""
    step = 1 / SECTIONS
    return [
        [
            [quad_point(corners, c * step, r * step), quad_point(corners, (c + 1) * step, r * step),
             quad_point(corners, (c + 1) * step, (r + 1) * step), quad_point(corners, c * step, (r + 1) * step)]
            for c in range(SECTIONS)
        ]
        for r in range(SECTIONS)
    ]


def polygon_mask(shape: tuple[int, int], corners: list[Point]) -> np.ndarray:
    mask = Image.new("1", (shape[1], shape[0]))
    ImageDraw.Draw(mask).polygon(corners, fill=1)
    return np.asarray(mask, dtype=bool)


def checked_mask(shape: tuple[int, int], corners: list[Point], name: str) -> np.ndarray:
    """polygon_mask, refused when it would be clipped or empty: either gives a wrong wet share without a word."""
    height, width = shape
    if not all(0 <= x <= width and 0 <= y <= height for x, y in corners):
        raise ConfigError(f"{name} has a corner outside the {width}x{height} picture")
    mask = polygon_mask(shape, corners)
    if not mask.any():
        raise ConfigError(f"{name} holds no pixel of the {width}x{height} picture")
    return mask


def zone_masks(shape: tuple[int, int]) -> dict[str, np.ndarray]:
    """One mask per zone, in config order, for a (height, width) picture. ConfigError when a zone or
    the reference patch does not fit it."""
    checked_mask(shape, WALL_PATCH, "reference_patch")
    return {name: checked_mask(shape, corners, f"zone {name!r}") for name, corners in ZONES.items()}


def wet_pixels(grey: np.ndarray, mask: np.ndarray, dry_level: float | np.ndarray) -> np.ndarray:
    """Pixels of the zone darker than WET_RATIO of dry paper (one level, or a dry picture)."""
    return mask & (grey < WET_RATIO * dry_level)


def wet_in_one_picture(grey: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Wet pixels judged against the towel's own brightest paper, because the light is uneven.

    Limit: an evenly soaked towel has no dry paper left and reads dry; only a comparison with
    its own dry picture (watch.py) catches that.
    """
    return wet_pixels(grey, mask, float(np.percentile(grey[mask], DRY_PERCENTILE)))


def section_shares(wet: np.ndarray, corners: list[Point]) -> list[list[float]]:
    """Wet share of each section of a zone, by row then column."""
    return [
        [float((wet & m).sum() / max(m.sum(), 1)) for m in (polygon_mask(wet.shape, piece) for piece in row)]
        for row in sections(corners)
    ]


def render(picture: Image.Image, wet_by_zone: dict[str, np.ndarray], caption: str = "",
           first_wet: dict[str, tuple[int, int]] | None = None) -> Image.Image:
    """The picture with wet paper tinted red, every section outlined by state, and each towel labelled.

    first_wet marks, per towel, the section that turned wet first (thick yellow outline).
    """
    rgb = np.asarray(picture.convert("RGB"), dtype=np.float32)
    for wet in wet_by_zone.values():
        rgb[wet] = rgb[wet] * 0.6 + np.array(RED) * 0.4
    out = Image.fromarray(rgb.astype(np.uint8))
    draw = ImageDraw.Draw(out)
    for name, wet in wet_by_zone.items():
        corners = ZONES[name]
        pieces, shares = sections(corners), section_shares(wet, corners)
        for row_pieces, row_shares in zip(pieces, shares):
            for piece, share in zip(row_pieces, row_shares):
                colour = RED if share > SECTION_WET else AMBER if share > SECTION_DAMP else GREEN
                draw.polygon(piece, outline=colour, width=2)
        if first_wet and name in first_wet:
            r, c = first_wet[name]
            draw.polygon(pieces[r][c], outline=YELLOW, width=5)
        label = f"{name[0]}: {wet.sum() / polygon_mask(wet.shape, corners).sum():.0%} wet"
        x, y = corners[0][0], corners[0][1] - 22
        draw.rectangle([x - 2, y - 2, x + 7 * len(label), y + 14], fill=(0, 0, 0))
        draw.text((x, y), label, fill=YELLOW)
    if caption:
        draw.rectangle([8, 8, 16 + 7 * len(caption), 30], fill=(0, 0, 0))
        draw.text((12, 12), caption, fill=YELLOW)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("picture", help="the picture to judge")
    ap.add_argument("out", help="where to save the marked picture")
    args = ap.parse_args()
    try:
        picture = Image.open(args.picture)
        grey = np.asarray(picture.convert("L"), dtype=np.float32)  # reads the pixels: a cut-off file fails here
    except OSError as e:
        raise SystemExit(f"cannot read the picture {printable(args.picture)} ({type(e).__name__})") from None
    try:
        masks = zone_masks(grey.shape)
    except ConfigError as e:
        raise SystemExit(f"config problem: {e}") from None
    wet_by_zone = {name: wet_in_one_picture(grey, mask) for name, mask in masks.items()}
    for name, wet in wet_by_zone.items():
        print(printable(name))
        for row in section_shares(wet, ZONES[name]):
            print("   " + " ".join(f"{s:4.0%}" for s in row))
    render(picture, wet_by_zone).save(args.out)


if __name__ == "__main__":
    main()
