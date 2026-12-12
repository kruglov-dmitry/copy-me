"""Check repository aliases and omission of original evidence in static exports."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from engineering_preferences.dashboard import build


class AnonymizedDashboardTests(unittest.TestCase):
    def test_aliases_and_raw_evidence_omission(self):
        with TemporaryDirectory() as work, closing(sqlite3.connect(":memory:")) as db:
            root = Path(work)
            db.execute("CREATE TABLE pulls(repository TEXT, number INTEGER, payload TEXT)")
            for repo, number in (("internal/secret-backend", 42), ("internal/secret-client", 42)):
                payload = {"inline": [{"id": number, "body": "Original confidential review",
                                       "created_at": "2023-02-01T10:00:00Z"}],
                           "reviews": [], "discussion": []}
                db.execute("INSERT INTO pulls VALUES (?,?,?)", (repo, number, json.dumps(payload)))
            items = [{
                "title": "Check secret-backend behavior",
                "principle": "Validate internal/secret-client inputs.",
                "classification": "Inferred",
                "rationale": "See https://github.com/internal/secret-backend/pull/42.",
                "applicability": "When secret-backend changes.", "exceptions": "None.",
                "guidance": "Add a test.",
                "evidence": [["internal/secret-backend", 42, 42, "Private note"],
                             ["internal/secret-client", 42, 42, "Private note"]],
            }]
            (root / "principles.json").write_text(json.dumps(items))
            output = root / "export"
            build(db, None, output, "Engineer", header_theme="none",
                  source_folder=root, anonymize_repos=True)
            index = (output / "index.html").read_text()
            self.assertIn("Repository 01", index)
            self.assertIn("Repository 02", index)
            self.assertIn("2 cited changes", index)
            self.assertIn("2 cited discussions", index)
            self.assertFalse((output / "principles.json").exists())
            self.assertFalse((output / "evidence").exists())
            for path in output.rglob("*"):
                if path.suffix not in {".html", ".json"}:
                    continue
                text = path.read_text()
                for secret in ("internal/", "secret-backend", "secret-client",
                               "Original confidential review", "Private note", "/pull/42"):
                    self.assertNotIn(secret, text, path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pulls").fetchone()[0], 2)
            with self.assertRaisesRegex(ValueError, "new or empty"):
                build(db, None, output, "Engineer", source_folder=root, anonymize_repos=True)
