"""Regression tests for the P0 annotation workspace."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from engineering_preferences import annotation_store as store, records
from engineering_preferences.evidence import connect


class ReviewSaveTests(unittest.TestCase):
    def test_receipt_and_revision_survive_retries_and_block_conflicting_tabs(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "evidence.db")) as db:
            change = records.change_record("github", "github.com", "team/app", 3, {
                "pull": {"number": 7, "title": "Retry policy"},
            })
            key = change["id"]
            with db:
                records.save_change(db, change)
            initial = store.review_revision([], None)
            request_id = "12345678-1234-1234-1234-123456789abc"
            for _ in range(2):
                store.save_review_action(db, "engineer", key, key, ["dry"], status="complete",
                                         expected_revision=initial, request_id=request_id)
            self.assertEqual(db.execute("SELECT count(*) FROM annotation_actions").fetchone()[0], 1)
            with self.assertRaisesRegex(store.ReviewConflict, "another tab"):
                store.save_review_action(db, "engineer", key, key, ["kiss"], expected_revision=initial)
            self.assertEqual([item["category_key"] for item in store.get_annotations(db, "engineer", key)], ["dry"])
            self.assertEqual(store.undo_review(db, "engineer"), [key, key])
            self.assertFalse(list(store.get_annotations(db, "engineer", key)))
