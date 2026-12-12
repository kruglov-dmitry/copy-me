"""Check the production sprite set and asset paths in static exports."""

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from engineering_preferences.dashboard import ASSETS, CARD_STYLES, build
from engineering_preferences.universe import export


class IconTests(unittest.TestCase):
    def test_production_set(self):
        names = {name for _, name in CARD_STYLES.values()} | {"default"}
        icons = ASSETS / "icons"
        self.assertEqual(len(names), 12)
        self.assertEqual({path.stem for path in icons.glob("*.png")}, names)
        self.assertEqual({path.name for path in icons.glob("*.svg")}, {"avatar.svg"})
        for name in sorted(names):
            with self.subTest(name=name), Image.open(icons / f"{name}.png") as image:
                self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGBA", (64, 64)))
                alpha = image.getchannel("A")
                self.assertEqual(alpha.getextrema()[0], 0)
                self.assertIsNotNone(alpha.getbbox())
                left, top, right, bottom = alpha.getbbox()
                self.assertTrue(4 <= left < right <= 60 and 4 <= top < bottom <= 60)

    def test_profile_and_universe_export(self):
        principles = [
            {"title": title, "classification": "Draft", "principle": "Description",
             "rationale": "Rationale", "applicability": "When", "exceptions": "None",
             "guidance": "Guidance", "evidence": []}
            for title in ("Test the behavior changed by the PR", "An unmapped principle")
        ]
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as database:
            root = Path(work)
            (root / "principles.json").write_text(json.dumps(principles))
            build(database, None, root, "Example")
            export(database, root, "Example")
            for number, name in enumerate(("testing", "default"), 1):
                relative = f"assets/icons/{name}.png"
                self.assertIn(relative, (root / "index.html").read_text())
                detail = root / "principles" / f"principle-{number}.html"
                self.assertIn(f"../{relative}", detail.read_text())
                self.assertTrue((root / relative).is_file())
            data = json.loads((root / "universe/data.json").read_text())
            self.assertEqual([item["icon"] for item in data["categories"]],
                             ["../assets/icons/testing.png", "../assets/icons/default.png"])
            self.assertFalse((root / "asset_generation").exists())
            self.assertEqual({p.name for p in (root / "assets/icons").glob("*.svg")}, {"avatar.svg"})


if __name__ == "__main__":
    unittest.main()
