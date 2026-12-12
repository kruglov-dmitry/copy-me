"""Prepare the supplied transparent sprite sheets and render a contact sheet."""

import argparse
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont
import yaml

from engineering_preferences.dashboard import CARD_STYLES


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path(__file__).with_name("icons.yaml")
RESAMPLING = {"box": Image.Resampling.BOX, "nearest": Image.Resampling.NEAREST,
              "lanczos": Image.Resampling.LANCZOS}


def cell_objects(sheet, base):
    path = base / sheet["source"]
    with Image.open(path) as original:
        if original.format != "PNG":
            raise ValueError(f"{path}: expected a PNG source.")
        image = original.convert("RGBA")
    if image.getchannel("A").getextrema()[0] != 0:
        raise ValueError(f"{path}: no transparent pixels. Supply a reviewed alpha mask before export.")
    columns, rows = sheet["columns"], sheet["rows"]
    width, height = image.size
    if columns < 1 or rows < 1 or width % columns or height % rows or len(sheet["icons"]) != columns * rows:
        raise ValueError(f"{path}: grid does not match the image dimensions or icon count.")
    width, height = width // columns, height // rows

    for index, entry in enumerate(sheet["icons"]):
        icon = {"name": entry} if isinstance(entry, str) else entry
        name = icon["name"]
        x, y = index % columns * width, index // columns * height
        cell = image.crop((x, y, x + width, y + height))
        if "crop" in icon:
            left, top, right, bottom = icon["crop"]
            if not (0 <= left < right <= width and 0 <= top < bottom <= height):
                raise ValueError(f"{name}: crop must fit within its cell.")
            cell = cell.crop((left, top, right, bottom))
        alpha = cell.getchannel("A").point([0 if a < 16 else a for a in range(256)])
        bounds = alpha.getbbox()
        if not bounds or alpha.getextrema()[0] != 0:
            raise ValueError(f"{path}: {name} has no usable transparent silhouette.")
        if bounds[0] == 0 or bounds[1] == 0 or bounds[2] == cell.width or bounds[3] == cell.height:
            raise ValueError(f"{path}: {name} touches its crop boundary. Check the grid or crop.")
        cell.putalpha(alpha)
        yield name, cell.crop(bounds), icon


def compose(image, icon, canvas_size, padding, resample):
    available = canvas_size - 2 * padding
    ratio = available * icon.get("scale", 1) / max(image.size)
    size = tuple(max(1, round(d * ratio)) for d in image.size)
    dx, dy = icon.get("offset", [0, 0])
    x, y = (canvas_size - size[0]) // 2 + dx, (canvas_size - size[1]) // 2 + dy
    if not (padding <= x <= canvas_size - padding - size[0]
            and padding <= y <= canvas_size - padding - size[1]):
        raise ValueError(f"{icon['name']}: scale or offset exceeds the padded canvas.")
    result = Image.new("RGBA", (canvas_size, canvas_size))
    result.paste(image.resize(size, resample), (x, y))
    return result


def preview(path, outputs, comparisons, method):
    sizes = [32, 48, 64, 48, 48]
    labels = [f"{method} 32 px", f"{method} 48 px", f"{method} 64 px", "Nearest 48 px", "Box 48 px"]
    sheet = Image.new("RGB", (630, 48 + 84 * len(outputs)), "#211c19")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=13)
    for column, label in enumerate(labels):
        draw.text((138 + 96 * column, 17), label, font=font, fill="#f0ddc4")
    for row, (name, image) in enumerate(outputs.items()):
        y = 42 + 84 * row
        draw.text((16, y + 29), name, font=font, fill="#a8cea4")
        variants = [image] * 3 + list(comparisons[name])
        for column, (size, variant) in enumerate(zip(sizes, variants)):
            x = 138 + 96 * column
            draw.rectangle((x, y, x + 75, y + 75), fill="#251e1a", outline="#513f34")
            rendered = variant.resize((size, size), Image.Resampling.NEAREST)
            inset = (76 - size) // 2
            sheet.paste(rendered, (x + inset, y + inset), rendered)
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)


def generate(manifest):
    config = yaml.safe_load(manifest.read_text())
    output = config["output"]
    canvas, padding = output["canvas_size"], output["padding"]
    if output["format"] != "png" or not 1 <= padding < canvas // 2:
        raise ValueError("Output must be PNG with positive padding and a usable canvas.")
    method = output["resampling"]
    resampling = RESAMPLING[method]
    outputs, comparisons = {}, {}
    for sheet in config["sheets"]:
        for name, image, icon in cell_objects(sheet, manifest.parent):
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", name) or name in outputs:
                raise ValueError(f"Invalid or duplicate icon mapping: {name}")
            outputs[name] = compose(image, icon, canvas, padding, resampling)
            comparisons[name] = tuple(
                compose(image, icon, canvas, padding, RESAMPLING[key])
                for key in ("nearest", "box")
            )
    expected = {icon for _, icon in CARD_STYLES.values()} | {"default"}
    if outputs.keys() != expected:
        raise ValueError(f"Missing icons: {sorted(expected - outputs.keys())}. "
                         f"Unexpected icons: {sorted(outputs.keys() - expected)}.")
    directory = ROOT / output["directory"]
    directory.mkdir(parents=True, exist_ok=True)
    for name, image in outputs.items():
        image.save(directory / f"{name}.png")
    preview(manifest.parent / config["preview"], outputs, comparisons, method)
    print(f"Generated {len(outputs)} {canvas}×{canvas} icons and a comparison sheet.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    try:
        generate(args.manifest.resolve())
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        parser.exit(1, f"Icon generation failed: {error}\n")


if __name__ == "__main__":
    main()
