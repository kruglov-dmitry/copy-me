# Icon asset workflow

Run `uv run python asset_generation/generate_icons.py` from the repository root.
Pillow is a development dependency. From another directory, use the absolute
script path and point `uv --project` at this project.

The source sheets in `sources/icons/` are the original PNGs. The generator
reads them without modifying them. The original prompts were unavailable.
The files in `prompts/` record the batch contents for identification.

Source and preview paths in `icons.yaml` are relative to the manifest. The
output directory is relative to the repository root. Read each grid in row-major
order. An icon entry can be a name or a mapping with `name`, a cell-relative
`crop: [left, top, right, bottom]`, proportional `scale` (default 1), and
`offset: [x, y]` in output pixels. Reduce scale before applying an offset
when the sprite would otherwise leave its padding.

The three sheets have genuine alpha. The generator trims stray alpha below
16/255 before cropping and preserves the remaining RGB values and alpha. A
sheet without transparent pixels fails with a diagnostic. For future opaque
sheets, create a reviewed alpha mask separately and keep the original in
`sources/`. Preserve dark outlines and interior details.

Inspect `previews/icon-collection.png` on the inventory-slot background.
It shows the production sprites at 32, 48 and 64 pixels and compares nearest
neighbor with box downsampling at 48 pixels. Only the production PNGs and
the existing avatar are needed by the site.

The contact sheet favors box downsampling for this collection. It preserves
fine details at 64 pixels while avoiding the sharper aliasing visible in the
nearest-neighbor samples. Run the lightweight checks with
`uv run python -m unittest discover -s asset_generation -p 'test_*.py'`.
