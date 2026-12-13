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


class FrozenWorkspaceTests(unittest.TestCase):
    def test_routine_focus_and_full_view_keep_the_same_thread_identity(self):
        from engineering_preferences.annotations import detail_page
        from engineering_preferences.review_workspace import filters_for
        from test_stage31 import fixture

        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "evidence.db")) as db:
            change = fixture()
            key = change["id"]
            with db:
                records.save_change(db, change)
            self.assertEqual(filters_for(db, "engineer", {})["kind"], "thread")
            target = next(item for item in store.evidence_targets(key, change["payload"]) if item.kind == "thread")
            data = ("github", "github.com", "team/app", 1, change["payload"])
            focused = detail_page(db, "engineer", key, data, "token", focus=target.id)
            full = detail_page(db, "engineer", key, data, "token", focus=target.id, full_view=True)
            for html in (focused, full):
                self.assertIn(f'data-review-target="{target.id}"', html)
                self.assertIn("Substantive reply", html)
            self.assertIn("Provider-linked diff", focused)
            self.assertIn("Full change context", focused)
            self.assertNotIn("Full change context", full)

    def test_blind_render_keeps_only_current_decision_and_target_population(self):
        from engineering_preferences.annotations import detail_page, index_page, update_category_pin
        from engineering_preferences.review_workspace import browse
        from engineering_preferences.semantic import INPUT_VERSION
        from engineering_preferences.semantic_evaluation import freeze_targets, read_plan, validate_plan
        from test_stage31 import fixture

        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "evidence.db")) as db:
            change, other = fixture(), fixture(2)
            key = change["id"]
            with db:
                records.save_change(db, change)
                records.save_change(db, other)
            selection = {key}
            target = next(item for item in store.evidence_targets(key, change["payload"]) if item.kind == "thread")
            store.set_annotation(db, "engineer", key, key, "dry", "confirmed", note="hidden previous-target note")
            store.set_annotation(db, "engineer", key, target.id, "kiss", "confirmed", note="visible current-target note")
            update_category_pin(db, "engineer", "dry", True)
            from engineering_preferences.semantic_evaluation import source_versions

            all_changes = {key, other["id"]}
            registry = store.category_registry(db)
            plan = {
                "version": 2, "person": "engineer", "splits": {"training": [other["id"]], "held-out": [key]},
                "scope": "all", "targets": freeze_targets(db, all_changes, [INPUT_VERSION]),
                "model": {"input_versions": [INPUT_VERSION]}, "registry": registry,
                "taxonomy": store.taxonomy_fingerprint(registry), "sources": source_versions(db, all_changes),
            }
            plan["checksum"] = records.opaque(plan)
            validate_plan(db, read_plan(plan, "engineer"), selection)
            html = detail_page(db, "engineer", key, ("github", "github.com", "team/app", 1, change["payload"]),
                               "token", focus=target.id, plan=plan, selection=selection)
            self.assertIn("visible current-target note", html)
            self.assertNotIn("hidden previous-target note", html)
            self.assertNotIn("data-category-shortcuts", html)
            self.assertNotIn("Machine suggestions", html)
            self.assertIn(target.id, plan["targets"][key])
            listing = index_page(db, "engineer", None, {"scope": "all"}, None, "token", selection, plan)
            self.assertIn("Evidence targets reviewed", listing)
            self.assertIn("Start review", listing)
            self.assertNotIn('name="sort"', listing)
            self.assertNotIn('name="category"', listing)
            self.assertNotIn('name="status"', listing)
            self.assertNotIn("Machine suggestions", listing)
            self.assertNotIn("hidden previous-target note", listing)
            self.assertNotIn("visible current-target note", listing)
            self.assertNotIn(other["id"], listing)
            population = {key: plan["targets"][key]}
            self.assertEqual(
                list(browse(db, "engineer", None, {"sort": "recent"}, selection=selection, population=population)),
                list(browse(db, "engineer", None, {}, selection=selection, population=population)),
            )
