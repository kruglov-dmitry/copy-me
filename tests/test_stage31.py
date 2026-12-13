"""Regression coverage for review semantics, attribution, and diff targets."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from engineering_preferences import annotation_store as store, records, review_workspace as workspace, semantic
from engineering_preferences.annotations import detail_page
from engineering_preferences.evidence import connect
from engineering_preferences.evidence_targets import Attribution
from engineering_preferences.portable import import_bundle, write_export
from engineering_preferences.semantic_ui import actionable_candidates, queue, record_selection


def fixture(number=1, additions="next", line=10, *, involved=True):
    return records.change_record("github", "github.com", "team/app", 3, {
        "pull": {"number": number, "title": "Handle retry", "user": {"login": "engineer" if involved else "other"}},
        "inline": [
            {"id": 8, "body": "Use the same retry policy here.", "user": {"login": "engineer" if involved else "guest"},
             "path": "retry.py", "line": line + 1},
            {"id": 9, "in_reply_to_id": 8, "body": "Separate them; they express different rules.",
             "user": {"login": "reviewer"}, "path": "retry.py"},
        ],
        "files": [{"filename": "retry.py", "patch":
                   f"@@ -{line},3 +{line},3 @@ operation\n first\n-old\n+{additions}\n last\n"
                   "@@ -30,3 +30,4 @@ cleanup\n before\n-stale\n+new\n+other\n after"}],
    })


class StabilizedReviewTests(unittest.TestCase):
    def test_patch_targets_positions_attribution_and_bundle(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            change = fixture()
            foreign = fixture(2, involved=False)
            key = change["id"]
            identity = {"github": ["engineer"]}
            with closing(connect(root / "source.sqlite3")) as db:
                with db:
                    records.save_change(db, change)
                    records.save_change(db, foreign)
                targets = list(store.evidence_targets(key, change["payload"]))
                hunks = [target for target in targets if target.kind == "hunk"]
                self.assertEqual(len(hunks), 2)
                self.assertNotEqual(hunks[0].id, hunks[1].id)
                shifted = [t for t in store.evidence_targets(key, fixture(line=15)["payload"]) if t.kind == "hunk"]
                self.assertEqual([t.id for t in shifted], [t.id for t in hunks])
                for hunk in hunks:
                    store.set_annotation(db, "engineer", key, hunk.id, "dry", "confirmed")
                comments = [target for target in targets if target.kind == "comment"]
                store.set_annotation(db, "engineer", key, comments[0].id, "dry", "confirmed", position="supports")
                store.set_annotation(db, "engineer", key, comments[1].id, "dry", "confirmed", position="challenges")
                attribution = Attribution("github", "github.com", change["payload"], set(records.identities(identity)))
                self.assertEqual([attribution.label(item) for item in comments],
                                 ["Target engineer comment", "Other participant"])
                self.assertIn("includes the target engineer", attribution.label(next(t for t in targets if t.kind == "thread")))
                profile = list(workspace.browse(db, "engineer", identity, {"scope": "profile", "kind": "hunk"}))
                everything = list(workspace.browse(db, "engineer", identity, {"scope": "all", "kind": "hunk"}))
                self.assertEqual({row[0] for row in profile}, {key})
                self.assertEqual({row[0] for row in everything}, {key, foreign["id"]})
                split = list(workspace.browse(db, "engineer", identity, {"scope": "all"}, selection={foreign["id"]}))
                self.assertEqual({row[0] for row in split}, {foreign["id"]})
                matching = list(workspace.browse(db, "engineer", identity,
                                                 {"scope": "profile", "kind": "hunk", "q": "next retry.py", "category": "dry"}))
                self.assertEqual([row[1] for row in matching], [hunks[0].id])
                html = detail_page(db, "engineer", key, ("github", "github.com", "team/app", 1, change["payload"]),
                                   "token", configuration=identity, focus=comments[0].id)
                self.assertIn("Target engineer authored this change", html)
                self.assertIn("Other participant", html)
                self.assertIn("Related patch", html)
                self.assertIn("diff-addition", html)
                self.assertIn("diff-deletion", html)
                self.assertIn("position: challenges", html)
                self.assertIn("<td>11</td>", html)
                write_export(db, root / "labels", "annotations", "engineer")
            with closing(connect(root / "receiver.sqlite3")) as db:
                import_bundle(db, root / "labels", "mapped")
                result = list(store.get_annotations(db, "mapped", key))
                self.assertEqual(len(result), 4)
                self.assertEqual({item["position"] for item in result}, {"supports", "challenges", ""})

    def test_stale_review_eligibility_and_undo(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            change = fixture()
            key = change["id"]
            with db:
                records.save_change(db, change)
            target = next(item for item in store.evidence_targets(key, change["payload"]) if item.kind == "hunk")
            store.save_review_action(db, "engineer", key, target.id, ("dry", "kiss"),
                                     decision="confirmed", status="complete", new_category="Retry design")
            self.assertEqual(len(list(store.get_annotations(db, "engineer", key))), 3)
            self.assertEqual(store.undo_review(db, "engineer"), [key, target.id])
            self.assertFalse(list(store.get_annotations(db, "engineer", key)))
            self.assertFalse(store.change_reviews(db, "engineer", key))

            for category, decision in (("dry", "confirmed"), ("kiss", "rejected"), ("yagni", "unreviewed")):
                store.set_annotation(db, "engineer", key, target.id, category, decision)
            registry = {entry["key"]: entry for entry in store.categories(db)}
            def candidates():
                return [
                    {"category": category, "category_hash": semantic.category_signature(registry[category]),
                     "score": .8, "machine": True}
                    for category in ("dry", "kiss", "yagni")
                ]
            self.assertEqual([item["category"] for item in actionable_candidates(
                db, "engineer", key, target, registry, candidates())], ["yagni"])
            with db:
                records.save_change(db, fixture(additions="updated"))
            updated = store.target_for(db, key, target.id)
            self.assertNotEqual(updated.fingerprint, target.fingerprint)
            self.assertEqual(len(list(store.get_annotations(db, "engineer", key))), 3)
            self.assertEqual(len(actionable_candidates(db, "engineer", key, updated, registry, candidates())), 3)
            rereview = list(workspace.browse(db, "engineer", {"github": ["engineer"]},
                                             {"scope": "profile", "status": "rereview"}))
            self.assertEqual([row[1] for row in rereview], [target.id])
            prior_signature = candidates()[0]["category_hash"]
            store.save_category(db, "DRY", key="dry", description="Updated definition")
            registry = {entry["key"]: entry for entry in store.categories(db)}
            select = records.canonical([target.id, key, "dry", updated.fingerprint, prior_signature])
            self.assertEqual(record_selection(db, "engineer", [select], "confirmed"), (0, 1))
            self.assertEqual([item["category"] for item in actionable_candidates(
                db, "engineer", key, updated, registry, [{**candidates()[0], "category_hash": prior_signature}])], [])
            store.mark_irrelevant(db, "engineer", key, target.id)
            self.assertEqual(actionable_candidates(db, "engineer", key, updated, registry, candidates()), [])
            self.assertFalse(list(workspace.browse(db, "engineer", {"github": ["engineer"]},
                                                  {"scope": "profile", "status": "rereview"})))
            store.undo_review(db, "engineer")
            self.assertEqual(len(actionable_candidates(db, "engineer", key, updated, registry, candidates())), 3)

    def test_close_relevant_categories_are_simultaneously_suggested(self):
        candidates = [{"score": .68, "machine": False}, {"score": .679, "machine": False}]
        self.assertEqual(semantic.ranking_state(candidates, semantic.thresholds({})), "suggested")

    def test_queue_pages_over_actionable_items_and_explicit_reopening(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            changes = sorted((fixture(number) for number in range(1, 21)), key=lambda change: change["id"])
            options = {**semantic.thresholds({}), "algorithm": semantic.RANKING_VERSION}
            category = next(item for item in store.categories(db) if item["key"] == "dry")
            candidate = {"category": category["key"], "category_hash": semantic.category_signature(category),
                         "score": .8, "cosine": .8, "machine": True}
            with db:
                db.execute("INSERT INTO semantic_runs VALUES (?,?,?,?,?)",
                           ("engineer", "fixture", semantic.INPUT_VERSION, store.now(), records.canonical(options)))
                for change in changes:
                    records.save_change(db, change)
                    key = change["id"]
                    target = store.target_for(db, key, key)
                    db.execute("INSERT INTO semantic_predictions VALUES (?,?,?,?,?,?)",
                               ("engineer", key, key, target.fingerprint, "auto", records.canonical([candidate])))
            for change in changes[:-1]:
                store.set_review(db, "engineer", change["id"], change["id"], "complete")
            last = changes[-1]["id"]
            first = changes[0]["id"]
            page = queue(db, "engineer", "auto", 0, "token")
            self.assertIn(f"/changes/{last}?", page)
            self.assertNotIn(f"/changes/{first}?", page)
            self.assertNotIn("Next</a>", page)
            store.set_annotation(db, "engineer", first, first, "dry", "unreviewed")
            self.assertIn(f"/changes/{first}?", queue(db, "engineer", "auto", 0, "token"))
            store.mark_irrelevant(db, "engineer", last, last)
            self.assertNotIn(f"/changes/{last}?", queue(db, "engineer", "auto", 0, "token"))
