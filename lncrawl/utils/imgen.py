# https://github.com/alexwlchan/specktre

from pathlib import Path
import random

from PIL import Image, ImageDraw

from .material_colors import ColorName, ColorWeight, generate_colors
from .tilings import generate_tiles

good_color_names = set(ColorName).difference(
    [
        ColorName.black,
        ColorName.white,
        ColorName.light_blue,
        ColorName.light_green,
    ]
)
good_color_weights = set(ColorWeight).difference(
    [
        ColorWeight.main,
        ColorWeight.w50,
        ColorWeight.w100,
        ColorWeight.w200,
        ColorWeight.w800,
        ColorWeight.w900,
        ColorWeight.a100,
        ColorWeight.a200,
    ]
)


def generate_image(
    width: int = 512,
    height: int = 512,
    side_length: int = 50,
    color_names: set[ColorName] | None = None,
    color_weights: set[ColorWeight] | None = None,
):
    tiles = generate_tiles(
        width,
        height,
        side_length,
    )
    colors = generate_colors(
        color_names,
        color_weights,
    )
    im = Image.new(
        mode="RGB",
        size=(width, height),
    )
    for tile, color in zip(tiles, colors, strict=False):
        ImageDraw.Draw(im).polygon(tile, fill=color)

    return im


#: Written into a generated cover as its JPEG comment, to tell it from a downloaded one.
GENERATED_COVER_MARK = b"lncrawl:generated-cover"

_COVER_SIZE = (800, 1032)


def is_generated_cover(file: Path) -> bool:
    """Whether *file* is a cover made by `generate_cover_image` and not one from a site.

    One made before the mark existed is known by its size alone. A real cover of exactly that
    size is taken for one too, which costs a download and nothing else.
    """
    try:
        with Image.open(file) as img:
            return img.info.get("comment") == GENERATED_COVER_MARK or (
                img.format == "JPEG" and img.size == _COVER_SIZE
            )
    except (OSError, ValueError):
        return False


def generate_cover_image(
    width: int = _COVER_SIZE[0],
    height: int = _COVER_SIZE[1],
):
    return generate_image(
        width=width,
        height=height,
        color_names=good_color_names,
        color_weights=good_color_weights,
        side_length=random.randint(300, 750),
    )
