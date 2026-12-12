"""Check deterministic header selection and profile asset exports."""

from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageChops

from engineering_preferences.dashboard import ASSETS, build, header_themes, select_header_theme


class HeaderTests(unittest.TestCase):
    def test_selection_and_tie(self):
        testing = {"title": "Test the behavior changed by the PR"}
        performance = {"title": "Optimize according to where work is repeated"}
        self.assertEqual(select_header_theme([testing]), "laboratory")
        self.assertEqual(select_header_theme([performance]), "control-room")
        self.assertEqual(select_header_theme([performance, testing]), "laboratory")
        self.assertEqual(select_header_theme([]), "workstation")
        self.assertEqual(select_header_theme([testing], "observatory"), "observatory")
        self.assertIsNone(select_header_theme([testing], "none"))
        with self.assertRaises(ValueError):
            select_header_theme([testing], "unknown")

    def test_assets_preserve_source_pixels(self):
        directory = Path(__file__).resolve().parent
        for theme in header_themes():
            with self.subTest(theme=theme):
                source = directory / "sources" / "headers" / f"{theme}.png"
                runtime = ASSETS / "headers" / f"{theme}.webp"
                with Image.open(source) as original, Image.open(BytesIO(runtime.read_bytes())) as exported:
                    self.assertEqual(original.size, exported.size)
                    self.assertIsNone(ImageChops.difference(
                        original.convert("RGBA"), exported.convert("RGBA")
                    ).getbbox(alpha_only=False))

    def test_custom_avatar_copied_with_stable_asset_name(self):
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as database:
            root = Path(work)
            (root / "principles.json").write_text(json.dumps([]))
            avatar = ASSETS / "icons" / "avatar.svg"
            build(database, None, root, "Engineer", header_theme="none", avatar=avatar)
            path = root / "assets" / "profile-avatar.svg"
            self.assertEqual(path.read_bytes(), avatar.read_bytes())
            self.assertIn('src="assets/profile-avatar.svg"', (root / "index.html").read_text())
            with self.assertRaisesRegex(ValueError, "does not exist"):
                build(database, None, root, "Engineer", avatar=root / "missing.png")

    def test_export_copies_selected_scene_and_none_clears_it(self):
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as database:
            root = Path(work)
            (root / "principles.json").write_text(json.dumps([]))
            build(database, None, root, "Engineer", header_theme="architect")
            header = root / "assets/profile-header.webp"
            self.assertEqual(header.read_bytes(), (ASSETS / "headers/architect.webp").read_bytes())
            self.assertFalse((root / "assets/headers").exists())
            build(database, None, root, "Engineer", header_theme="none")
            self.assertFalse(header.exists())
            self.assertNotIn("profile-with-art", (root / "index.html").read_text())
