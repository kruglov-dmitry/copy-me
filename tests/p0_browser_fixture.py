"""Synthetic server for the optional local Chrome review test."""

from contextlib import closing
from pathlib import Path
import os
import tempfile

from engineering_preferences import annotation_store as store, records
from engineering_preferences.annotations import create_server
from engineering_preferences.evidence import connect

with tempfile.TemporaryDirectory() as work:
    database = Path(work) / "trial.sqlite3"
    changes = []
    with closing(connect(database)) as db:
        with db:
            landing = os.environ.get("P0_LANDING_FIXTURE")
            titles = ("Keep retry decisions in one place", "Record failures before retrying",
                      "Validate configuration at startup", "Preserve the previous response format",
                      "Add tests around a flaky dependency", "Separate parsing from validation")
            for number in range(1, 37 if landing else 4):
                repo = f"fixture/{('api-gateway', 'event-worker', 'policy-engine')[number % 3]}" if landing else "fixture/app"
                title = titles[number % len(titles)] if landing else f"Review example {number}"
                change = records.change_record("github", "github.com", repo, 3, {
                    "pull": {"number": number, "title": title, "user": {"login": "engineer"},
                             "updated_at": f"2026-12-{1 + number % 28:02d}T12:00:00Z"},
                    "inline": [
                        {"id": 8, "body": "Explain the retry policy.\n\n" * 36, "user": {"login": "engineer"},
                         "path": "retry.py", "line": 2},
                        {"id": 9, "in_reply_to_id": 8, "body": "The caller retries transient failures.",
                         "user": {"login": "reviewer"}},
                    ],
                    "files": [{"filename": "retry.py", "patch": "@@ -1,3 +1,3 @@\n before\n-old\n+new\n after"}],
                })
                records.save_change(db, change)
                changes.append(change)
        for i in range(122):
            store.save_category(db, f"Fixture category {i:03d}", description=f"Synthetic definition {i:03d}")
    first = min(changes, key=lambda change: change["id"])
    thread = next(target for target in store.evidence_targets(first["id"], first["payload"]) if target.kind == "thread")
    with create_server(database, "engineer", configuration={"github": ["engineer"]}) as server:
        print(f"http://127.0.0.1:{server.server_port}/changes/{first['id']}?focus={thread.id}", flush=True)
        server.serve_forever()
