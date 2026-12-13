"""Local annotation UI and durable decision checks."""

from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
import re
import tempfile
from threading import Thread
import unittest
from urllib.parse import urlencode, urljoin

from engineering_preferences import annotation_store as store
from engineering_preferences.annotations import create_server
from engineering_preferences.evidence import connect
from engineering_preferences.records import change_record, comment_id, save_change


class EvidenceAnnotations(unittest.TestCase):
    def test_browse_and_persist_human_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "evidence.sqlite3"
            payload = {
                "pull": {"number": 7, "title": "Handle retries", "body": "Original description"},
                "discussion": [
                    {"id": 9, "thread_id": "retry-thread", "body": "<script>Review comment</script>"},
                    {"id": 10, "thread_id": "retry-thread", "body": "The retry limit is intentional."},
                ],
                "files": [{"filename": "retry.py", "patch": "- old\n+ new"}],
            }
            change = change_record("gitlab", "git.example.com", "team/app", 3, payload)
            change_id = change["id"]
            target = comment_id(change_id, "discussion", 9)
            route = f"/changes/{change_id}"
            with closing(connect(database)) as db, db:
                save_change(db, change)

            with create_server(database, "engineer") as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                        def request(method, path, body=None, headers=None):
                            client.request(method, path, body, headers or {})
                            response = client.getresponse()
                            return response.status, response.read().decode("utf-8")

                        status, listing = request("GET", "/?q=team%2Fapp")
                        self.assertEqual(status, 200)
                        self.assertIn('class="landing-title"', listing)
                        self.assertIn("Handle retries</a>", listing)
                        self.assertIn("<summary>app · MR #7</summary><span>git.example.com/team/app</span>", listing)
                        self.assertIn(route, listing)
                        self.assertNotIn(route, request("GET", "/?q=unknown")[1])

                        status, evidence = request("GET", route)
                        self.assertEqual(status, 200)
                        stylesheet = re.search(r'<link rel="stylesheet" href="([^"]+)"', evidence)[1]
                        client.request("GET", urljoin(route, stylesheet))
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers.get_content_type(), "text/css")
                        self.assertIn(b".annotation-form", response.read())
                        self.assertIn("Original description", evidence)
                        self.assertIn("&lt;script&gt;Review comment&lt;/script&gt;", evidence)
                        self.assertIn("+ new", evidence)
                        self.assertIn(f'id="evidence-{target}"', evidence)
                        token = re.search(r'name="token" value="([^"]+)"', evidence)[1]
                        headers = {"Content-Type": "application/x-www-form-urlencoded"}
                        self.assertEqual(request("GET", "/categories")[0], 200)
                        category_form = {"token": token, "label": "Failure recovery", "action": "save"}
                        self.assertEqual(request("POST", "/categories", urlencode(category_form), headers)[0], 303)
                        with closing(connect(database)) as db:
                            category = next(item["key"] for item in store.categories(db)
                                            if item["label"] == "Failure recovery")
                        form = {"target": target, "category": category, "decision": "confirmed"}
                        self.assertEqual(request("POST", route, urlencode(form), headers)[0], 403)
                        form["token"] = token
                        self.assertEqual(request("POST", route, urlencode(form), headers)[0], 303)
                        self.assertIn("Failure recovery · confirmed", request("GET", f"{route}?focus={target}")[1])

                        form.update(target=change_id, category="pr-scope", decision="rejected")
                        self.assertEqual(request("POST", route, urlencode(form), headers)[0], 303)
                        self.assertIn("PR scope · rejected", request("GET", route)[1])
                        self.assertEqual(request("POST", route, urlencode({**form, "decision": "unreviewed"}), headers)[0], 303)
                        self.assertNotIn("PR scope · rejected", request("GET", route)[1])
                        self.assertEqual(request("POST", route, urlencode(form), headers)[0], 303)
                        self.assertEqual(request("POST", route, urlencode({**form, "target": "invalid"}), headers)[0], 400)
                        self.assertEqual(request("GET", "/", headers={"Host": "other.example"})[0], 403)
                finally:
                    server.shutdown()
                    thread.join()

            with closing(connect(database)) as db, db:
                updated = {**payload, "pull": {**payload["pull"], "body": "Edited description"}}
                self.assertEqual(save_change(db, {**change, "payload": updated}), "updated")
                rows = db.execute(
                    "SELECT person,change_id,target_id,category_key,decision FROM evidence_annotations",
                ).fetchall()
                self.assertCountEqual(rows, [
                    ("engineer", change_id, target, category, "confirmed"),
                    ("engineer", change_id, change_id, "pr-scope", "rejected"),
                ])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM model_cache").fetchone()[0], 0)
