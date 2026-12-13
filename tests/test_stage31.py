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
    def test_pushes_require_provider_time_and_verified_non_merge_topology(self):
        sha = "abcdef0123456789"
        dated = "2025-01-01T11:00:00Z"
        payload = {
            "pull": {"head": {"ref": "feature"}},
            "commits": [{"sha": sha, "parents": [{"sha": "previous"}]}],
            "timeline": [{"event": "merged", "commit_id": sha, "created_at": dated},
                         {"event": "pushed", "ref": "refs/heads/main", "commit_id": sha, "created_at": dated}],
        }
        self.assertEqual(workspace.observed_pushes(payload), [])
        payload["timeline"].append({
            "system": True, "body": "added 1 commit\n\n<ul><li>abcdef01 - revise filter</li></ul>",
            "created_at": dated,
        })
        self.assertEqual([revision for _, revision in workspace.observed_pushes(payload)], [sha])
        payload["pull"].update(state="merged", squash_commit_sha=sha)
        self.assertEqual(workspace.observed_pushes(payload), [])

    def test_profile_requires_target_authored_comment_and_keeps_human_reply_as_context(self):
        change = fixture()
        key = change["id"]
        payload = change["payload"]
        payload["discussion"] = [
            {"id": 41, "thread_id": "bot", "body": "Complexity increased.", "user": {"login": "metrics[bot]", "type": "Bot"}},
            {"id": 42, "thread_id": "bot", "body": "The number is expected.", "user": {"login": "reviewer"}},
        ]
        configured = {"github": ["engineer"]}
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            with db:
                records.save_change(db, change)
            self.assertEqual(workspace.scan_review_eligibility(db, "engineer", configured)["eligible"], 1)
            targets = {target.id: target for target in store.evidence_targets(key, payload)}
            attribution = Attribution("github", "github.com", payload, set(records.identities(configured)))
            context = set()
            eligible = workspace.labelable_discussions(payload, targets, attribution=attribution, context=context)
            self.assertIn(records.comment_id(key, "inline", 8), eligible)
            self.assertIn(records.comment_id(key, "inline", 9), context)
            self.assertNotIn(records.comment_id(key, "inline", 9), eligible)
            self.assertNotIn(records.comment_id(key, "discussion", 41), eligible | context)
            self.assertEqual(workspace.scan_review_eligibility(db, "other", {"github": ["other"]})["eligible"], 0)
            self.assertEqual(workspace.scan_review_eligibility(db, "engineer", configured)["scanned"], 0)

    def test_labeling_requires_a_substantive_reply_or_verified_later_push(self):
        payload = fixture()["payload"]
        original_patch = payload["files"][0]["patch"].split("@@ -30", 1)[0].replace("+next", "+earlier")
        payload["pull"]["head"] = {"sha": "new-head"}
        payload["inline"].append({
            "id": 55, "body": "Use the proposed value.", "path": "retry.py", "line": 11,
            "created_at": "2025-01-01T10:00:00Z", "original_commit_id": "old-head", "diff_hunk": original_patch,
        })
        payload["discussion"] = [
            {"id": 41, "thread_id": "approval", "body": ":shipit: 👍🏽"},
            {"id": 42, "thread_id": "discussion", "body": "Keep the retry limit."},
            {"id": 43, "thread_id": "discussion", "body": "✅"},
            {"id": 44, "body": "An unrelated top-level remark."},
        ]
        change = records.change_record("github", "github.com", "team/app", 3, payload)
        key = change["id"]
        code_comment = records.comment_id(key, "inline", 55)
        standalone = records.comment_id(key, "discussion", 42)
        response = records.comment_id(key, "inline", 9)

        def eligible():
            targets = {target.id: target for target in store.evidence_targets(key, payload)}
            return workspace.labelable_discussions(payload, targets)

        self.assertIn(response, eligible())
        self.assertNotIn(standalone, eligible())
        self.assertNotIn(code_comment, eligible())
        payload["timeline"] = [
            {"event": "head_ref_force_pushed", "commit_id": "new-head", "created_at": "2025-01-01T09:00:00Z"},
        ]
        self.assertNotIn(code_comment, eligible())
        payload["timeline"][0]["created_at"] = "2025-01-01T11:00:00Z"
        self.assertNotIn(code_comment, eligible())
        payload["commits"] = [{"sha": "new-head", "parents": [{"sha": "old-head"}, {"sha": "other-head"}]}]
        self.assertNotIn(code_comment, eligible())
        payload["commits"][0]["parents"].pop()
        payload["commits"][0]["parents"][0]["sha"] = "intermediate-head"
        self.assertIn(code_comment, eligible())
        payload["inline"][-1].pop("diff_hunk")
        self.assertIn(code_comment, eligible())

        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "db")) as db:
            with db:
                records.save_change(db, {**change, "payload": payload})
            store.set_annotation(db, "engineer", key, standalone, "dry", "rejected")
            results = list(workspace.browse(db, "engineer", None, {}))
            self.assertNotIn(standalone, {row[1] for row in results})
            self.assertIn(code_comment, {row[1] for row in results})
            self.assertFalse(workspace.can_label(db, key, standalone))
            detail = ("github", "github.com", "team/app", 1, payload)
            page = detail_page(db, "engineer", key, detail, "token", focus=standalone)
            self.assertNotIn("Keep the retry limit.", page)
            self.assertNotIn(":shipit:", page)
            self.assertIn("Code diffs", page)
            reaction_payload = {**payload, "inline": [], "discussion": [payload["discussion"][0]]}
            page = detail_page(db, "engineer", key, ("github", "github.com", "team/app", 1, reaction_payload), "token")
            self.assertNotIn("Discussion threads", page)
            self.assertNotIn("Confirm relevance", page)
            merged = records.change_record("github", "github.com", "team/app", 3, {
                **reaction_payload, "pull": {**payload["pull"], "number": 2, "merged": True},
                "timeline": [{"event": "merged", "commit_id": "merge-head"}],
            })
            with db:
                records.save_change(db, merged)
            self.assertFalse(workspace.can_label(db, merged["id"], merged["id"]))
            self.assertEqual({row[0] for row in workspace.browse(db, "engineer", None, {"kind": "change"})}, {key})
            self.assertIsNone(workspace.next_target(db, "engineer", None, {"kind": "change"}, key, key))
            scan = workspace.scan_review_eligibility(db, "engineer")
            self.assertEqual((scan["scanned"], scan["eligible"], scan["ineligible"]), (2, 1, 1))
            self.assertEqual(scan["reasons"]["no_substantive_discussion"], 1)
            self.assertEqual((scan["changes_after"], scan["discussion_after"]), (1, 1))
            self.assertEqual(dict(
                (change_id, (changes_after, discussion_after))
                for change_id, changes_after, discussion_after in db.execute(
                    "SELECT change_id,changes_after,discussion_after FROM profile_review_eligibility WHERE person=?",
                    ("engineer",),
                )
            ), {key: (1, 1), merged["id"]: (0, 0)})
            self.assertEqual(set(db.execute(
                "SELECT kind FROM profile_review_followups WHERE person=? AND change_id=?", ("engineer", key),
            )), {("substantive_reply",), ("verified_non_merge_push",)})
            self.assertEqual(workspace.scan_review_eligibility(db, "engineer")["scanned"], 0)
            revised = {**merged, "payload": {**merged["payload"], "inline": payload["inline"][:2]}}
            with db:
                self.assertEqual(records.save_change(db, merged), "unchanged")
                self.assertEqual(records.save_change(db, revised), "updated")
            self.assertIsNone(db.execute("SELECT eligible FROM profile_review_eligibility WHERE change_id=?",
                                         (merged["id"],)).fetchone())
            self.assertEqual({row[0] for row in workspace.browse(db, "engineer", None, {"kind": "change"})},
                             {key, merged["id"]})
            rescanned = workspace.scan_review_eligibility(db, "engineer")
            self.assertEqual((rescanned["scanned"], rescanned["eligible"], rescanned["ineligible"]), (1, 2, 0))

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
                self.assertEqual({row[0] for row in everything}, {key})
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
