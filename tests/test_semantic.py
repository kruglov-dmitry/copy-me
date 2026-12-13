"""Offline semantic indexing, ranking, and human review integration."""

from contextlib import closing
from http.client import HTTPConnection
from importlib.util import find_spec
from pathlib import Path
import re
from threading import Thread
import tempfile
import unittest
from urllib.parse import urlencode

from engineering_preferences import annotation_store as store, records, semantic, semantic_ui
from engineering_preferences.annotations import create_server
from engineering_preferences.evidence import connect
from engineering_preferences.semantic_evaluation import evaluate, sample_changes


class FakeEncoder:
    model = "fixture-v1"

    def __init__(self, fail_on=None):
        self.batches = []
        self.fail_on = fail_on

    def encode(self, texts):
        np = semantic.numpy()
        self.batches.append(texts)
        if self.fail_on == len(self.batches):
            raise KeyboardInterrupt
        return [(np.array(
            [1, 0, 0] if "alpha" in item.lower() else [0, 1, 0] if "beta" in item.lower() else [0, 0, 1],
            np.float32,
        ), 0) for item in texts]


def change(number, title, *, patch=None, comments=()):
    return records.change_record("github", "github.com", "team/app", 3, {
        "pull": {"number": number, "title": title},
        "discussion": [{"id": number * 10 + i, "body": body} for i, body in enumerate(comments)],
        "files": [{"filename": "implementation.py", "patch": patch}] if patch else [],
    })


@unittest.skipUnless(find_spec("numpy"), "optional semantic dependencies are unavailable")
class SemanticWorkflow(unittest.TestCase):
    def test_interruption_resumption_and_focused_inputs(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "evidence.sqlite3")) as db:
            first = change(1, "alpha title", patch="+ beta implementation", comments=["alpha comment"])
            second = change(2, "beta title", patch="+ beta code")
            with db:
                records.save_change(db, first)
                records.save_change(db, second)
            encoder = FakeEncoder(fail_on=2)
            with self.assertRaises(KeyboardInterrupt):
                semantic.index(db, encoder, batch_size=2, progress=lambda _: None)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM semantic_embeddings").fetchone()[0], 2)
            before = {item for batch in encoder.batches[:1] for item in batch}
            completed = FakeEncoder()
            stats = semantic.index(db, completed, batch_size=2, progress=lambda _: None)
            self.assertEqual(stats["embedded"], 4)
            self.assertEqual(stats["reused"], 2)
            self.assertFalse(before.intersection(item for batch in completed.batches for item in batch))
            contents = [item for batch in encoder.batches[:1] + completed.batches for item in batch]
            self.assertIn("alpha comment", contents)
            self.assertIn("implementation.py\n\n+ beta implementation", contents)
            self.assertFalse(any("title" in item and "implementation" in item for item in contents))
            with db:
                records.save_change(db, change(2, "beta title", patch="+ beta updated code"))
            updated = semantic.index(db, FakeEncoder(), progress=lambda _: None)
            self.assertEqual((updated["embedded"], updated["reused"]), (1, 5))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM model_cache").fetchone()[0], 0)

    def test_ranking_retrieval_bulk_review_and_category_updates(self):
        with tempfile.TemporaryDirectory() as work:
            database = Path(work) / "evidence.sqlite3"
            with closing(connect(database)) as db:
                with db:
                    db.execute("UPDATE evidence_categories SET archived=1")
                    examples = [
                        change(1, "alpha confirmed"), change(2, "alpha rejected"), change(3, "alpha target"),
                        change(4, "beta target"), change(5, "unrelated target"), change(6, "beta irrelevant"),
                    ]
                    for item in examples:
                        item["payload"]["discussion"] = [
                            {"id": 100, "thread_id": "review", "body": "Please explain the rationale."},
                            {"id": 101, "thread_id": "review", "body": "The reasoning is in the description."},
                        ]
                        records.save_change(db, item)
                alpha = store.save_category(db, "Alpha", description="The alpha concept")
                beta = store.save_category(db, "Beta")
                for item, decision in zip(examples, ("confirmed", "rejected")):
                    store.set_annotation(db, "engineer", item["id"], item["id"], alpha, decision)
                store.mark_irrelevant(db, "engineer", examples[-1]["id"], examples[-1]["id"])
                encoder = FakeEncoder()
                semantic.index(db, encoder, progress=lambda _: None)
                count = len(encoder.batches)
                results = semantic.classify(db, "engineer", encoder, semantic.thresholds({}), progress=lambda _: None)
                self.assertEqual(results["irrelevant"], 1)
                self.assertEqual(len(encoder.batches), count + 1)
                alpha_target, beta_target, unknown = (item["id"] for item in examples[2:5])
                import json
                state, candidates = db.execute(
                    "SELECT state,candidates FROM semantic_predictions WHERE target_id=?", (alpha_target,),
                ).fetchone()
                ranked = json.loads(candidates)[0]
                self.assertEqual(state, "auto")
                self.assertEqual(ranked["category"], alpha)
                self.assertEqual(ranked["confirmed"]["change"], examples[0]["id"])
                self.assertEqual(ranked["rejected"]["change"], examples[1]["id"])
                self.assertAlmostEqual(ranked["score"], 0.95)
                self.assertEqual(db.execute("SELECT state FROM semantic_predictions WHERE target_id=?", (unknown,)).fetchone(),
                                 ("uncategorized",))

                store.save_category(db, "Alpha updated", key=alpha)
                self.assertTrue(semantic.category_matches(db, encoder, alpha))
                self.assertEqual(encoder.batches[-1], ["Alpha updated\nThe alpha concept"])
                count = len(encoder.batches)
                semantic.classify(db, "engineer", encoder, semantic.thresholds({}), progress=lambda _: None)
                self.assertEqual(len(encoder.batches), count)
                self.assertEqual(len(semantic.similar(db, encoder.model, alpha_target, limit=5)), 5)

            with create_server(database, "engineer", encoder=encoder) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                        client.request("GET", f"/changes/{alpha_target}")
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        detail = response.read().decode()
                        self.assertIn("Confirmed example", detail)
                        self.assertIn("Rejected example", detail)
                        self.assertIn("Find similar evidence", detail)
                        client.request("GET", "/suggestions?state=auto")
                        queue = client.getresponse()
                        page = queue.read().decode()
                        token = re.search(r'name="token" value="([^"]+)"', page)[1]
                        from html import unescape
                        choices = [unescape(value) for value in re.findall(r'name="selection" value="([^"]+)"', page)]
                        self.assertEqual(len(choices), 2)
                        for _ in range(2):
                            client.request("POST", "/suggestions/decide", urlencode({
                                "token": token, "selection": choices, "decision": "confirmed",
                            }, doseq=True), {"Content-Type": "application/x-www-form-urlencoded"})
                            result = client.getresponse()
                            self.assertEqual(result.status, 303)
                            result.read()
                        client.request("GET", "/suggestions?state=auto")
                        finished = client.getresponse().read().decode()
                        self.assertIn("No current items on this page", finished)
                finally:
                    server.shutdown()
                    thread.join()

            with closing(connect(database)) as db:
                annotations = db.execute("SELECT target_id,category_key,decision FROM evidence_annotations").fetchall()
                self.assertCountEqual(annotations, [
                    (examples[0]["id"], alpha, "confirmed"), (examples[1]["id"], alpha, "rejected"),
                    (alpha_target, alpha, "confirmed"), (beta_target, beta, "confirmed"),
                ])
                selected = [records.canonical([
                    beta_target, beta_target, beta, store.target_for(db, beta_target, beta_target).fingerprint,
                    semantic.category_signature(semantic_ui.active_registry(db)[beta]),
                ])]
                self.assertEqual(semantic_ui.record_selection(db, "engineer", selected, "rejected"), (0, 1))

    def test_evaluation_holds_out_whole_changes_and_counts_only_judged_pairs(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(Path(work) / "evidence.sqlite3")) as db:
            with db:
                db.execute("UPDATE evidence_categories SET archived=1")
                changes = [change(number, "alpha title", comments=["alpha comment"]) for number in range(1, 11)]
                for item in changes:
                    records.save_change(db, item)
            alpha = store.save_category(db, "Alpha")
            store.save_category(db, "Beta")
            selected = sample_changes(db, 72, 10)
            held_out = sorted(selected, key=lambda key: records.opaque("held-out", 72, key))[:2]
            for key in held_out:
                store.set_annotation(db, "engineer", key, key, alpha, "confirmed")
            encoder = FakeEncoder()
            result = evaluate(db, "engineer", encoder, semantic.thresholds({}),
                              limit=10, seed=72, k=1, minimum=2)
            self.assertEqual(result["held_out_changes"], 2)
            self.assertEqual(result["review_plan"]["held-out"], sorted(held_out))
            self.assertFalse(set(result["review_plan"]["training"]).intersection(held_out))
            for variant in result["variants"]:
                self.assertEqual(variant["available_indexed_targets"], 30)
                self.assertEqual(variant["metrics"]["targets"], 6)
                self.assertEqual(variant["metrics"]["automatic_labels"], 6)
                self.assertEqual(variant["metrics"]["judged_predictions"], 2)
                self.assertEqual(variant["metrics"]["reviewed_pair_precision"], 1)
                self.assertEqual(variant["metrics"]["top_k_hit_rate"], 1)
                self.assertEqual(variant["common_targets"]["targets"], 6)
            self.assertEqual(result["variants"][1]["indexing"]["reused"], 20)
            metadata, _ = semantic.evidence_matrix(db, encoder.model, semantic.numpy())
            registry = {entry["key"]: entry for entry in store.categories(db)}
            examples, _ = semantic.examples_for(db, "engineer", metadata, registry,
                                                training_changes=selected - set(held_out))
            self.assertFalse(examples)
            limited = evaluate(db, "engineer", encoder, semantic.thresholds({}),
                               limit=10, seed=72, k=1, minimum=10, build_index=False)
            self.assertIsNone(limited["variants"][1]["metrics"]["reviewed_pair_precision"])
