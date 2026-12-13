"""Annotation migration, target identity, source review, and portability."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from engineering_preferences import annotation_store as store, records
from engineering_preferences.evidence import SCHEMA, connect
from engineering_preferences.portable import import_bundle, write_export


def fixture(number=1, *, patch="+ retry"):
    return records.change_record("github", "github.com", "team/app", 3, {
        "pull": {"number": number, "title": "Handle retry", "user": {"login": "engineer"}},
        "inline": [{"id": 8, "body": "Check retries"}, {"id": 9, "in_reply_to_id": 8, "body": "Updated"}],
        "files": [{"filename": "retry.py", "patch": patch}],
    })


class AnnotationStoreTests(unittest.TestCase):
    def test_migrates_existing_annotations_and_observations(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "legacy.sqlite3"
            change = fixture()
            target = records.comment_id(change["id"], "inline", 8)
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(SCHEMA + records.SCHEMA)
                records.save_change(db, change)
                db.execute("INSERT INTO evidence_categories VALUES ('scope','Scope')")
                db.execute("INSERT INTO evidence_annotations VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)",
                           ("engineer", change["id"], target, "scope", "rejected"))
                db.execute("INSERT INTO observations VALUES ('engineer','obs',NULL,'local','{}')")
            for _ in range(2):
                with closing(connect(path)) as db:
                    annotations = list(store.get_annotations(db, "engineer", change["id"]))
                    self.assertEqual(len(annotations), 1)
                    self.assertEqual(annotations[0]["decision"], "rejected")
                    self.assertEqual(annotations[0]["target_id"], target)
                    self.assertEqual(annotations[0]["provenance"], "human:legacy")
                    self.assertEqual(annotations[0]["relevance_reviewed"], 0)
                    self.assertEqual(db.execute("SELECT id FROM observations").fetchall(), [("obs",)])
                    self.assertEqual(len(list(store.categories(db))), 29)

    def test_lifecycle_and_portable_round_trip(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            change = fixture()
            change_id = change["id"]
            bundle = root / "labels"
            with closing(connect(root / "source.sqlite3")) as db:
                with db:
                    records.save_change(db, change)
                    no_discussion = records.change_record("github", "github.com", "team/app", 3, {
                        "pull": {"number": 2, "title": "Implementation", "user": {"login": "engineer"}},
                        "files": [{"filename": "code.py", "patch": "+code"}],
                    })
                    records.save_change(db, no_discussion)
                targets = list(store.evidence_targets(change_id, change["payload"]))
                self.assertEqual([target.kind for target in targets], ["change", "thread", "comment", "comment", "file"])
                thread, file = targets[1], targets[-1]
                self.assertEqual(thread.id, records.opaque("context", change_id, 8))
                implementation = list(store.evidence_targets(no_discussion["id"], no_discussion["payload"]))[-1]
                self.assertEqual(implementation.kind, "file")
                custom = store.save_category(
                    db, "Recovery cost", description="Cost of rollback", category_group="Operations",
                    aliases=["Repair effort"], positive_examples=["Measure repair time"],
                    negative_examples=["Use an unverified estimate"],
                )
                store.save_category(db, "Rollback cost", key=custom)
                stored = next(item for item in store.categories(db) if item["key"] == custom)
                self.assertEqual(stored["aliases"], ["Repair effort"])
                self.assertEqual(stored["label"], "Rollback cost")

                self.assertEqual(len(list(store.filter_evidence(db, "engineer", status="unreviewed"))), 7)
                store.set_annotation(db, "engineer", change_id, thread.id, custom, "confirmed",
                                     note="Team discussed rollback", location="First reply", position="supports")
                store.set_annotation(db, "engineer", change_id, thread.id, "reversibility", "rejected")
                store.set_annotation(db, "engineer", change_id, thread.id, "kiss", "unreviewed")
                store.set_annotation(db, "engineer", change_id, file.id, "failure-modes", "confirmed")
                store.set_annotation(db, "engineer", no_discussion["id"], implementation.id, "kiss", "confirmed")
                self.assertEqual({row["decision"] for row in store.get_annotations(db, "engineer", change_id)},
                                 {"confirmed", "rejected", "unreviewed"})
                self.assertIn(thread.id, {row["target_id"] for row in store.filter_evidence(db, "engineer",
                                                                                          status="partial")})
                store.set_review(db, "engineer", change_id, thread.id, "complete")
                store.set_review(db, "engineer", change_id, file.id, "complete")
                store.mark_irrelevant(db, "engineer", change_id, change_id)
                self.assertEqual([row["target_id"] for row in store.filter_evidence(db, "engineer", status="irrelevant")],
                                 [change_id])
                store.merge_categories(db, custom, "reversibility")
                store.archive_category(db, "testability")
                with self.assertRaises(ValueError):
                    store.set_annotation(db, "engineer", change_id, thread.id, "testability", "confirmed")
                merged = [row for row in store.get_annotations(db, "engineer", change_id)
                          if row["effective_category"] == "reversibility"]
                self.assertEqual({row["decision"] for row in merged}, {"confirmed", "rejected"})
                self.assertEqual([row["target_id"] for row in store.filter_evidence(
                    db, "engineer", status="complete", category="reversibility")], [])

                with db:
                    self.assertEqual(records.save_change(db, change), "unchanged")
                    self.assertEqual(records.save_change(db, fixture(patch="+ retry twice")), "updated")
                pending = list(store.filter_evidence(db, "engineer", category="failure-modes", status="partial"))
                self.assertEqual([(row["target_id"], row["stale"]) for row in pending], [(file.id, True)])
                expected = list(store.get_annotations(db, "engineer", change_id))
                write_export(db, bundle, "annotations", "engineer")
                write_export(db, root / "evidence", "evidence")

            with closing(connect(root / "destination.sqlite3")) as db:
                result = import_bundle(db, bundle, "mapped")
                self.assertGreater(result["new"], 0)
                self.assertEqual(result["conflicting"], 0)
                self.assertEqual(list(store.get_annotations(db, "mapped", change_id)), expected)
                self.assertEqual(store.change_reviews(db, "mapped", change_id)[thread.id]["status"], "complete")
                self.assertEqual(store.category_registry(db)[custom]["merged_into"], "reversibility")
                repeated = import_bundle(db, bundle, "mapped")
                self.assertEqual(repeated["new"] + repeated["updated"] + repeated["conflicting"], 0)
                import_bundle(db, root / "evidence")
                self.assertEqual([row["target_id"] for row in store.filter_evidence(
                    db, "mapped", category=custom, status="complete")], [])
                restored = store.target_for(db, change_id, thread.id)
                self.assertEqual(store.decision_conflicts(restored.fingerprint, expected), {"reversibility"})
                self.assertTrue(next(store.filter_evidence(db, "mapped", category="failure-modes"))["stale"])
                store.set_annotation(db, "mapped", change_id, file.id, "failure-modes", "rejected")
                conflicts = import_bundle(db, bundle, "mapped")
                self.assertEqual(conflicts["conflicting"], 1)
                self.assertEqual([row["decision"] for row in store.get_annotations(db, "mapped", change_id)
                                  if row["target_id"] == file.id], ["rejected"])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM model_cache").fetchone()[0], 0)
