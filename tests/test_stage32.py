"""Definition-aware decisions, metadata editing, and frozen evaluation plans."""

from contextlib import closing
from http.client import HTTPConnection
from importlib.util import find_spec
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import Thread
import unittest
from urllib.parse import urlencode

from engineering_preferences import annotation_store as store, records, semantic
from engineering_preferences.annotations import create_server
from engineering_preferences.evidence import SCHEMA, connect
from engineering_preferences.portable import import_bundle, write_export
from engineering_preferences.semantic_evaluation import evaluate
from test_semantic import FakeEncoder
from test_stage31 import fixture


class AnnotationQuality(unittest.TestCase):
    def test_definition_changes_and_merge_conflicts_stay_visible_after_completion(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            change = fixture()
            key = change["id"]
            with db:
                records.save_change(db, change)
            a = store.save_category(db, "Policy", description="Shared rules")
            b = store.save_category(db, "Reuse", description="Identical behavior")
            store.set_annotation(db, "engineer", key, key, a, "confirmed", note="Keep this note")
            original = next(store.get_annotations(db, "engineer", key))
            store.save_category(db, "Policy renamed", key=a, description="Shared  rules", category_group="New group")
            self.assertFalse(next(store.get_annotations(db, "engineer", key))["definition_stale"])
            store.save_category(db, "Policy renamed", key=a, description="Authorization rules")
            store.set_review(db, "engineer", key, key, "complete")
            target = store.target_for(db, key, key)
            rows = list(store.get_annotations(db, "engineer", key))
            self.assertEqual(rows[0]["definition"], original["definition"])
            with self.assertRaisesRegex(ValueError, "category definition changed"):
                store.save_review_action(db, "engineer", key, key, [a], expected_definitions={a: original["definition"]})
            self.assertEqual(store.review_summary(target, rows, store.change_reviews(db, "engineer", key)[key]),
                             ("partial", True))
            self.assertFalse(store.current_decisions(target, rows))
            store.set_annotation(db, "engineer", key, key, a, "confirmed")
            store.set_annotation(db, "engineer", key, key, b, "rejected")
            store.merge_categories(db, a, b)
            rows = list(store.get_annotations(db, "engineer", key))
            self.assertEqual(store.decision_conflicts(target.fingerprint, rows), {b})
            self.assertFalse(store.current_decisions(target, rows))
            meta = [(key, key, "change", target.fingerprint, "", 0)]
            examples, _ = semantic.examples_for(db, "engineer", meta, store.category_registry(db))
            self.assertFalse(examples)
            store.set_annotation(db, "engineer", key, key, a, "unreviewed")
            examples, _ = semantic.examples_for(db, "engineer", meta, store.category_registry(db))
            self.assertEqual(dict(examples), {(b, "rejected"): [0]})
            self.assertEqual(next(row for row in store.get_annotations(db, "engineer", key)
                                  if row["category_key"] == a)["note"], "Keep this note")

    def test_http_bulk_edit_clear_skip_and_undo(self):
        with tempfile.TemporaryDirectory() as work:
            database = Path(work) / "db"
            change = fixture()
            key = change["id"]
            route = f"/changes/{key}"
            with closing(connect(database)) as db:
                with db:
                    records.save_change(db, change)
                for category, note, position in (("dry", "First", "supports"), ("kiss", "Second", "challenges")):
                    store.set_annotation(db, "engineer", key, key, category, "confirmed",
                                         note=note, location="Line 8", position=position)

            def decisions():
                with closing(connect(database)) as db:
                    return {row["category_key"]: row for row in store.get_annotations(db, "engineer", key)}

            with create_server(database, "engineer") as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                        client.request("GET", route)
                        html = client.getresponse().read().decode()
                        token = re.search(r'name="token" value="([^"]+)"', html)[1]
                        self.assertIn(">First</textarea>", html)
                        self.assertIn('value="supports" selected', html)

                        def post(path=route, **form):
                            client.request("POST", path, urlencode({"token": token, "target": key, **form}, doseq=True),
                                           {"Content-Type": "application/x-www-form-urlencoded"})
                            response = client.getresponse()
                            self.assertEqual(response.status, 303, response.read())

                        post(category=["dry", "kiss"], decision="rejected", note="", location="", position="")
                        updated = decisions()
                        self.assertEqual([updated[k]["note"] for k in ("dry", "kiss")], ["First", "Second"])
                        self.assertEqual([updated[k]["position"] for k in ("dry", "kiss")], ["supports", "challenges"])
                        post(category="dry", decision="confirmed", metadata="edit", note="", location="", position="")
                        cleared = decisions()
                        self.assertEqual([cleared["dry"][field] for field in ("note", "location", "position")],
                                         ["", "", ""])
                        self.assertEqual(cleared["kiss"], updated["kiss"])
                        post(move="skip", review="irrelevant", category="dry", decision="rejected")
                        self.assertEqual(decisions(), cleared)
                        post("/review/undo")
                        self.assertEqual(decisions(), updated)
                        post(category=["dry", "kiss"], decision="rejected", replace_location="on",
                             location="", note="", position="")
                        bulk_cleared = decisions()
                        self.assertTrue(all(not row["location"] for row in bulk_cleared.values()))
                        self.assertEqual(bulk_cleared["kiss"]["position"], "challenges")
                        post("/review/undo")
                        self.assertEqual(decisions(), updated)
                finally:
                    server.shutdown()
                    thread.join()

    def test_old_undo_journal_and_portable_inspection(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            change = fixture()
            key = change["id"]
            with closing(sqlite3.connect(root / "old")) as db:
                db.executescript(SCHEMA + records.SCHEMA)
                store.migrate_v2(db)
                with db:
                    records.save_change(db, change)
                    row = ("engineer", key, key, "dry", "confirmed", store.now(), "Legacy note", "line 3",
                           store.target_for(db, key, key).fingerprint, "human:legacy", "supports", 1)
                    db.execute("INSERT INTO evidence_annotations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", row)
                    store.remember(db, "engineer", [("evidence_annotations", [key, key, "dry"], None, row)])
            with closing(connect(root / "old")) as db:
                migrated = next(store.get_annotations(db, "engineer", key))
                self.assertIsNone(migrated["definition"])
                self.assertEqual(migrated["note"], "Legacy note")
                self.assertEqual(store.undo_review(db, "engineer"), [key, key])
                store.inspect_change(db, "engineer", key)
                self.assertFalse(store.change_reviews(db, "engineer", key))
                write_export(db, root / "bundle", "annotations", "engineer")
                backup_path = root / "backup"
                with closing(sqlite3.connect(backup_path)) as backup:
                    db.backup(backup)
                with closing(connect(backup_path)) as backup:
                    self.assertEqual(backup.execute("SELECT COUNT(*) FROM evidence_inspections").fetchone()[0], 1)
            with closing(connect(root / "receiver")) as db:
                import_bundle(db, root / "bundle", "mapped")
                self.assertEqual(db.execute("SELECT person,change_id FROM evidence_inspections").fetchall(),
                                 [("mapped", key)])


@unittest.skipUnless(find_spec("numpy"), "optional semantic dependencies are unavailable")
class FrozenEvaluation(unittest.TestCase):
    def test_split_profile_exhaustive_and_changed_source(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            with db:
                db.execute("UPDATE evidence_categories SET archived=1")
                for i in range(1, 7):
                    records.save_change(db, fixture(i, involved=i != 6))
            category = store.save_category(db, "Alpha")
            encoder = FakeEncoder()
            settings = semantic.thresholds({})
            first = evaluate(db, "engineer", encoder, settings, limit=10, seed=72, k=1, minimum=1,
                             scope="profile", configuration={"github": ["engineer"]})
            plan = first["evaluation_plan"]
            self.assertEqual(first["selected_changes"], 5)
            held = plan["splits"]["held-out"][0]
            self.assertNotIn(fixture(6, involved=False)["id"], plan["sources"])
            ordinary = store.target_for(db, held, held)
            store.set_review(db, "engineer", held, held, "complete")
            with db:
                records.save_change(db, fixture(7))
            before = list(store.get_annotations(db, "engineer", held))
            resumed = evaluate(db, "engineer", encoder, settings, limit=1, seed=99, k=5, minimum=5,
                               report=first, build_index=False, scope="all")
            self.assertEqual(resumed["evaluation_plan"], plan)
            self.assertEqual(resumed["variants"][1]["metrics"]["judgments"], 0)
            store.save_review_action(db, "engineer", held, held, exhaustive=plan["taxonomy"])
            exhaustive = evaluate(db, "engineer", encoder, settings, limit=1, seed=99, k=5, minimum=5,
                                  report=first, build_index=False)
            self.assertEqual(exhaustive["variants"][1]["metrics"]["judgments"], 1)
            self.assertEqual(exhaustive["variants"][1]["metrics"]["exhaustively_judged_targets"], 1)
            self.assertEqual(list(store.get_annotations(db, "engineer", held)), before)
            bundle = Path(work) / "exhaustive-bundle"
            write_export(db, bundle, "annotations", "engineer")
            with closing(connect(Path(work) / "receiver")) as receiver:
                import_bundle(receiver, bundle, "mapped")
                self.assertEqual(store.change_reviews(receiver, "mapped", held)[held]["taxonomy"], plan["taxonomy"])
                self.assertTrue(store.exhaustive_current(ordinary.fingerprint, [],
                                                        store.change_reviews(receiver, "mapped", held)[held], plan["taxonomy"]))
            store.set_annotation(db, "engineer", held, held, category, "confirmed")
            review = store.change_reviews(db, "engineer", held)[held]
            self.assertFalse(store.exhaustive_current(ordinary.fingerprint,
                                                     list(store.get_annotations(db, "engineer", held)),
                                                     review, plan["taxonomy"]))
            judgments = list(store.get_annotations(db, "engineer", held))
            semantic.classify(db, "engineer", encoder, settings, progress=lambda _: None)
            self.assertEqual(list(store.get_annotations(db, "engineer", held)), judgments)
            store.save_category(db, "Alpha", key=category, description="A changed meaning")
            with self.assertRaisesRegex(ValueError, "taxonomy has changed"):
                evaluate(db, "engineer", encoder, settings, limit=10, seed=72, k=1, minimum=1, report=first)
            store.save_category(db, "Alpha", key=category, description="")
            changed = dict(db.execute("SELECT id,payload FROM changes"))[held]
            import json
            payload = json.loads(changed)
            payload["pull"]["title"] = "Source changed"
            with db:
                db.execute("UPDATE changes SET payload=? WHERE id=?", (records.canonical(payload), held))
            with self.assertRaisesRegex(ValueError, "1 changed, 0 missing"):
                evaluate(db, "engineer", encoder, settings, limit=10, seed=72, k=1, minimum=1, report=first)
