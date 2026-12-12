"""Convert original header artwork and optionally compare its profile layouts."""

import argparse
from html import escape
import json
import os
from pathlib import Path

from PIL import Image
import yaml

from engineering_preferences.dashboard import ASSETS, evidence_reference, profile_heading, profile_summary


DIRECTORY = Path(__file__).resolve().parent


def render_preview(themes, report, person):
    principles = json.loads((report / "principles.json").read_text(encoding="utf-8"))
    repositories = {evidence_reference(ref, None)[0] for item in principles for ref in item["evidence"]}
    summary = profile_summary(len(principles), len(repositories))
    output = DIRECTORY / "previews" / "headers"
    output.mkdir(parents=True, exist_ok=True)
    assets = Path(os.path.relpath(ASSETS, output)).as_posix() + "/"
    comparisons = []
    for theme in themes:
        heading = profile_heading(person, summary, f"{assets}headers/{theme}.webp", assets)
        comparisons.append(f"<section><h2>{escape(theme)}</h2>{heading}</section>")
    (output / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Header scene comparison</title>'
        f'<link rel="stylesheet" href="{assets}profile.css">'
        f'<main class="wrap"><h1>Header scene comparison</h1>{"".join(comparisons)}</main></html>',
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Curated report folder for the five-scene preview")
    parser.add_argument("--person", help="Display name to use in the preview")
    args = parser.parse_args()
    if bool(args.report) != bool(args.person):
        parser.error("--report and --person must be supplied together")
    themes = yaml.safe_load((DIRECTORY / "headers.yaml").read_text())["themes"]
    output = ASSETS / "headers"
    output.mkdir(exist_ok=True)
    for name in themes:
        original = DIRECTORY / "sources" / "headers" / f"{name}.png"
        with Image.open(original) as image:
            if image.format != "PNG" or image.width <= image.height:
                raise ValueError(f"{original}: expected a wide PNG.")
            image.save(output / f"{name}.webp", lossless=True, method=6, exact=True)
    (output / "themes.json").write_text(json.dumps(themes, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {len(themes)} lossless WebP header scenes at their original dimensions.")
    if args.report:
        render_preview(themes, args.report, args.person)


if __name__ == "__main__":
    main()
