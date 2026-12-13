"""Fixture-backed install, collect, transfer and refresh checks."""

from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


FIXTURES = Path(__file__).resolve().parent


class PortableWorkflow(unittest.TestCase):
    def test_existing_github_database_backfills_once(self):
        from engineering_preferences.evidence import connect

        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "legacy.sqlite3"
            payload = json.dumps({"pull": {"number": 2, "base": {"repo": {"id": 8}}}})
            with closing(sqlite3.connect(path)) as old, old:
                old.execute("CREATE TABLE pulls(repository TEXT,number INTEGER,payload TEXT,"
                            "PRIMARY KEY(repository,number))")
                old.execute("INSERT INTO pulls VALUES (?,?,?)", ("acme/legacy", 2, payload))
            for _ in range(2):
                db = connect(path)
                try:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM changes").fetchone()[0], 1)
                    self.assertEqual(db.execute("SELECT payload FROM pulls").fetchone()[0], payload)
                finally:
                    db.close()

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            bin_path = root / "bin"
            bin_path.mkdir()
            for name in ("gh", "glab"):
                destination = bin_path / name
                destination.write_bytes((FIXTURES / "provider_fixture.py").read_bytes())
                destination.chmod(0o755)
            edit = root / "edited"
            env = {**os.environ, "PATH": f"{bin_path}{os.pathsep}{os.environ['PATH']}",
                   "FIXTURE_EDIT": str(edit)}
            environments = {}
            for name in ("github", "gitlab", "empty"):
                directory = root / name
                directory.mkdir()
                log = directory / "model.log"
                data = {"people": {"engineer": {"name": "Fixture Engineer"}},
                        "model": {"id": "fixture",
                                  "command": [sys.executable, str(FIXTURES / "model_fixture.py"), str(log)],
                                  "authorized_for_repository_data": True}}
                if name == "github":
                    data["repositories"] = ["acme/private"]
                    data["people"]["engineer"]["github"] = ["personal-user"]
                if name == "gitlab":
                    data["gitlab_repositories"] = {"git.corp.test": ["acme/private"]}
                    data["people"]["engineer"]["gitlab"] = {"git.corp.test": ["work-user"]}
                (directory / "evidence.yml").write_text(json.dumps(data))
                environments[name] = directory

            def execute(workspace, *arguments, stderr_contains=None):
                name = workspace if workspace != "empty" else "github"
                command = os.environ.get(f"COPY_ME_{name.upper()}")
                prefix = [command] if command else [sys.executable, "-m", "engineering_preferences.cli"]
                result = subprocess.run([*prefix, *map(str, arguments)], cwd=environments[workspace],
                                        env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                if stderr_contains is not None:
                    self.assertIn(stderr_contains, result.stderr)
                return result.stdout

            def calls(workspace):
                return (environments[workspace] / "model.log").read_text().splitlines()

            def profile(workspace):
                return json.loads((environments[workspace] / "out" / "analysis.json").read_text())

            execute("github", "collect", "--provider", "github", stderr_contains="1 new")
            execute("github", "collect", "--provider", "github", "--resume", stderr_contains="1 skipped")
            execute("gitlab", "collect", "--provider", "gitlab", stderr_contains="1 new")
            execute("gitlab", "collect", "--provider", "gitlab", "--resume", stderr_contains="1 skipped")
            evidence = root / "evidence-bundle"
            observations = root / "observation-bundle"
            execute("gitlab", "export", evidence, "--mode", "evidence", "--person", "engineer")
            execute("gitlab", "analyze", "engineer")
            execute("gitlab", "export", observations, "--mode", "observations", "--person", "engineer")
            with gzip.open(observations / "records.jsonl.gz", "rt") as compressed:
                contents = compressed.read()
            for secret in ("work-user", "other-person", "acme/private", "git.corp.test", "SENSITIVE_SOURCE",
                           "Check authentication error handling"):
                self.assertNotIn(secret, contents)
            self.assertIn("Test failure paths.", execute("github", "inspect", observations, "--records"))

            first = json.loads(execute("empty", "import", evidence, "--person", "engineer"))
            self.assertEqual(first["new"], 2)
            with closing(sqlite3.connect(environments["empty"] / "evidence.sqlite3")) as db, db:
                saved = json.loads(db.execute("SELECT payload FROM changes").fetchone()[0])
                self.assertEqual(saved["approval_state"]["approved_by"][0]["user"]["username"], "work-user")
            execute("empty", "refresh", "engineer", "--output", "out")
            self.assertEqual(calls("empty").count("extraction"), 1)
            self.assertEqual({r["provider"] for r in profile("empty")["coverage"]}, {"gitlab"})

            # Observations-only synthesis has no local provider records or extraction calls.
            source_db = environments["empty"] / "evidence.sqlite3"
            source_db.rename(environments["empty"] / "first.sqlite3")
            (environments["empty"] / "model.log").unlink()
            execute("empty", "import", observations, "--person", "engineer")
            execute("empty", "refresh", "engineer", "--output", "out")
            self.assertEqual(calls("empty"), ["synthesis"])
            ref = profile("empty")["principles"][0]["evidence"][0]
            self.assertFalse(ref["source_available"])

            self.assertEqual(json.loads(execute("github", "import", evidence, "--person", "engineer"))["new"], 2)
            repeated = json.loads(execute("github", "import", evidence, "--person", "engineer"))
            self.assertEqual(repeated, {"new": 0, "updated": 0, "unchanged": 2, "conflicting": 0})
            execute("github", "import", observations, "--person", "engineer")
            execute("github", "refresh", "engineer", "--output", "out", "--skills")
            directory = environments["github"]
            with closing(sqlite3.connect(directory / "evidence.sqlite3")) as db, db:
                rows = db.execute("SELECT id,provider,number FROM changes ORDER BY provider").fetchall()
                self.assertEqual([row[1:] for row in rows], [("github", 1), ("gitlab", 1)])
                self.assertEqual(len({row[0] for row in rows}), 2)
            first_profile = profile("github")
            self.assertEqual(len(first_profile["observations"]), 2)
            self.assertEqual({r["provider"] for r in first_profile["coverage"]}, {"github", "gitlab"})
            self.assertEqual(len(json.loads((directory / "out/universe/data.json").read_text())["categories"]), 8)
            dashboard = (directory / "out/index.html").read_text()
            self.assertIn("git.corp.test/acme/private", dashboard)
            self.assertIn("2 analyzed discussions · 1 Dec 2025 – 2 Jan 2026", dashboard)
            execute("github", "dashboard", "--folder", "full-dashboard", "--analysis",
                    "out/analysis.json", "--no-photo-prompt")
            self.assertIn("universe/index.html", (directory / "full-dashboard/index.html").read_text())
            self.assertTrue((directory / "full-dashboard/universe/index.html").is_file())
            execute("github", "dashboard", "--folder", "out", "--analysis", "out/analysis.json",
                    "--anonymize-repos", "--output", "shareable", "--no-photo-prompt")
            shareable = directory / "shareable"
            self.assertIn("Repository 01", (shareable / "index.html").read_text())
            self.assertFalse((shareable / "evidence").exists())
            self.assertNotIn("git.corp.test", (shareable / "universe/data.json").read_text())
            execute("github", "universe", "--folder", "out", "--analysis", "out/analysis.json",
                    "--person", "Fixture Engineer")
            self.assertIsNone(profile("empty")["analysis_scope"]["from"])
            self.assertEqual(calls("github"), ["extraction", "extraction", "synthesis"])
            execute("github", "refresh", "engineer", "--output", "out", "--skills")
            self.assertEqual(calls("github"), ["extraction", "extraction", "synthesis"])

            edit.touch()
            execute("gitlab", "collect", "--provider", "gitlab")
            changed = root / "changed"
            execute("gitlab", "export", changed, "--mode", "evidence", "--person", "engineer")
            self.assertEqual(json.loads(execute("github", "import", changed, "--person", "engineer"))["updated"], 1)
            self.assertEqual(json.loads(execute("github", "import", evidence, "--person", "engineer"))["conflicting"], 1)
            execute("github", "refresh", "engineer", "--output", "out", "--skills")
            self.assertEqual(calls("github")[-2:], ["extraction", "synthesis"])
            self.assertEqual(calls("github").count("extraction"), 3)
            self.assertEqual(len(profile("github")["principles"]), 1)
            self.assertFalse((directory / "out/principles/principle-8.html").exists())
            self.assertFalse((directory / "out/skills/engineering-procedure-8/SKILL.md").exists())
            self.assertIn("## Removed", (directory / "out/changelog.md").read_text())

            # Simulate an interrupted refresh from before observations were checkpointed.
            with closing(sqlite3.connect(directory / "evidence.sqlite3")) as db, db:
                db.execute("DELETE FROM observations")
                db.execute("DELETE FROM analyzed_contexts")
                responses = db.execute("SELECT fingerprint, payload FROM model_cache").fetchall()
                completed = next(fingerprint for fingerprint, payload in responses
                                 if any("Revised" in item["text"]
                                        for item in json.loads(payload).get("observations", [])))
                db.execute("DELETE FROM model_cache WHERE fingerprint != ?", (completed,))
            previous_calls = calls("github")
            execute("github", "dashboard", "--folder", "preview", "--person-id", "engineer",
                    "--no-photo-prompt")
            preview = (directory / "preview/index.html").read_text()
            self.assertIn('value="1" max="2"', preview)
            self.assertIn("1 / 2 PR contexts analyzed · 1 pending · 2 repositories · 1 observation", preview)
            self.assertTrue((directory / "preview/principles/principle-1.html").is_file())
            self.assertEqual(calls("github"), [*previous_calls, "synthesis"])
            with closing(sqlite3.connect(directory / "evidence.sqlite3")) as db, db:
                self.assertEqual(db.execute("SELECT count(*) FROM analyzed_contexts").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
