"""Verify the photo-to-avatar export and default fallback without a live provider."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

from engineering_preferences.dashboard import ASSETS, build
from engineering_preferences.portrait import prepared_avatar


class PortraitTests(unittest.TestCase):
    def test_artwork_export_and_default_fallback(self):
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as db:
            root = Path(work)
            (root / "principles.json").write_text("[]")
            photo = root / "photo.jpg"
            photo.write_bytes(b"reference photo fixture")
            sprite = ASSETS / "icons" / "testing.png"
            adapter = root / "adapter.py"
            adapter.write_text(
                "import shutil, sys\n"
                "from pathlib import Path\n"
                "assert '16-bit' in sys.stdin.read()\n"
                "assert Path(sys.argv[2]).read_bytes() == b'reference photo fixture'\n"
                "shutil.copyfile(sys.argv[1], sys.argv[3])\n"
            )
            config = {"command": [sys.executable, str(adapter), str(sprite)]}
            with prepared_avatar(photo, None, config) as avatar:
                self.assertIsNotNone(avatar)
                build(db, None, root, "Engineer", header_theme="none", avatar=avatar)
            exported = root / "assets" / "profile-avatar.png"
            self.assertEqual(exported.read_bytes(), sprite.read_bytes())
            self.assertFalse((root / "assets" / "photo.jpg").exists())
            with redirect_stderr(StringIO()) as stderr, prepared_avatar(photo, None) as avatar:
                self.assertIsNone(avatar)
                build(db, None, root, "Engineer", header_theme="none", avatar=avatar)
            self.assertIn("no avatar generator", stderr.getvalue())
            self.assertFalse(exported.exists())
            self.assertIn("assets/icons/avatar.svg", (root / "index.html").read_text())
