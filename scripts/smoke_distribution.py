"""Exercise an installed distribution with synthetic evidence outside the checkout."""

import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import distribution
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.request import urlopen


def exercise(work, semantic_extra):
    from engineering_preferences import analysis, annotations, annotation_store, evidence

    package = distribution("copy-me-ai")
    install_path = Path(package.locate_file("engineering_preferences")).resolve()
    assert install_path.is_relative_to(Path(sys.prefix).resolve()), install_path
    command = package.metadata["Name"]
    assert {entry.name for entry in package.entry_points if entry.group == "console_scripts"} == {command, "copy-me"}
    fake_bin = work / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text(f"""#!{sys.executable}
import json, sys
endpoint = sys.argv[-1]
pull = {{"number": 7, "title": "Synthetic retry policy", "body": "Describe retry ownership",
         "user": {{"login": "fixture"}}, "updated_at": "2025-01-01T00:00:00Z",
         "html_url": "https://github.com/example/demo/pull/7"}}
if "/pulls?" in endpoint:
    print(json.dumps([pull]))
elif endpoint.endswith("/pulls/7"):
    print(json.dumps(pull))
elif "/comments?" in endpoint and "/issues/" in endpoint:
    print(json.dumps([[{{"id": 8, "body": "Make retry rules explicit", "user": {{"login": "fixture"}}}},
                       {{"id": 9, "body": "Updated the retry rules", "user": {{"login": "other"}}}}]]))
else:
    print("[[]]")
""", encoding="utf-8")
    gh.chmod(0o755)
    for name, response in (
        ("claude", 'print(\'{"structured_output":{"observations":[]}}\')'),
        ("codex", 'from pathlib import Path\nPath("result.json").write_text(\'{"observations":[]}\')'),
    ):
        executable = fake_bin / name
        executable.write_text(f"#!{sys.executable}\n{response}\n", encoding="utf-8")
        executable.chmod(0o755)
    env = {**os.environ, "PATH": os.pathsep.join((str(fake_bin), os.defpath))}
    env.pop("PYTHONPATH", None)

    def call(*args, input_text=None, success=True, executable=command):
        cli = Path(sys.executable).with_name(executable)
        result = subprocess.run([str(cli), *args], input=input_text, env=env, cwd=work,
                                text=True, capture_output=True, timeout=30)
        assert (result.returncode == 0) == success, (args, result.stderr, result.stdout)
        return result.stdout + result.stderr

    assert "setup" in call("--help")
    assert "setup" in call("--help", executable="copy-me")
    assert call("--version").strip() == f"{command} {package.version}"
    assert call("--version", executable="copy-me").strip() == f"{command} {package.version}"
    call("setup", input_text="fixture\ngithub\nfixture\nexample/demo\n")
    database_path = work / "evidence.sqlite3"
    call("collect", "--max-prs", "1")
    with closing(evidence.connect(database_path)) as db:
        change_id, = db.execute("SELECT id FROM changes").fetchone()
        annotation_store.set_annotation(db, "fixture", change_id, change_id, "kiss", "confirmed")
    call("export", "bundle", "--mode", "evidence")
    call("export", "labels", "--mode", "annotations", "--person", "fixture")
    call("inspect", "bundle")
    (work / "second.yml").write_text("database: imported.sqlite3\npeople:\n  fixture:\n    github: [fixture]\n",
                                    encoding="utf-8")
    call("--config", "second.yml", "import", "bundle")
    call("--config", "second.yml", "import", "labels", "--person", "fixture")
    with closing(evidence.connect(work / "imported.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM changes").fetchone()[0] == 1
        assert db.execute("SELECT decision FROM evidence_annotations").fetchone()[0] == "confirmed"

    sample = {
        "person": "fixture", "model": "fixture", "discussion_count": 1, "observations": [],
        "principles": [{
            "title": "Make retries explicit", "description": "Specify who retries failures",
            "rationale": "Avoid duplicate attempts", "applicability": "Network callers",
            "exceptions": "None recorded", "guidance": "Document the policy",
            "evidence": [{"pr": "https://github.com/example/demo/pull/7", "comment": None}],
        }],
    }
    (work / "analysis.json").write_text(json.dumps(sample), encoding="utf-8")
    call("generate", "analysis.json")
    assert "Make retries explicit" in (work / "profile.md").read_text()
    call("dashboard", "--folder", "report", "--analysis", "analysis.json", "--no-photo-prompt")
    call("universe", "--folder", "report", "--analysis", "analysis.json", "--person", "fixture")
    for path in ("index.html", "assets/profile.css", "assets/fonts/pixelify-sans.ttf",
                 "universe/index.html", "universe/universe.css", "universe/assets/terrain.svg"):
        assert (work / "report" / path).stat().st_size > 0, path
    universe = (work / "report/universe/index.html").read_text()
    assert "__MAP_SCRIPT__" not in universe and "Make retries explicit" in universe
    assert list((work / "report" / "assets").rglob("*.webp"))
    assert list((work / "report" / "assets").rglob("*.png"))

    with annotations.create_server(database_path, "fixture") as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            for path, mime in (("/", "text/html"), ("/categories", "text/html"),
                               ("/assets/profile.css", "text/css"), ("/assets/annotation.js", "text/javascript"),
                               ("/assets/fonts/pixelify-sans.ttf", "font/ttf")):
                with urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=5) as response:
                    assert response.headers.get_content_type() == mime and response.read(), path
        finally:
            server.shutdown()
            thread.join()

    class Endpoint(BaseHTTPRequestHandler):
        calls = 0

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert request["model"] == "fixture"
            type(self).calls += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"{\\"ok\\": true}"}}]}')

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        previous = os.environ.copy()
        try:
            os.environ["PATH"] = str(fake_bin)
            os.environ.pop("ENGINEERING_MODEL_TOKEN", None)
            os.environ["ENGINEERING_MODEL_ENDPOINT"] = f"http://127.0.0.1:{server.server_port}/"
            with closing(evidence.connect(database_path)) as db:
                model = {"id": "fixture", "command": ["python", "-m", "engineering_preferences.model_adapter"],
                         "authorized_for_repository_data": True}
                for offline in (False, True):
                    result = analysis.model_call(db, model, "fixture", [], lambda _: None, cache_only=offline)
                    assert result == {"ok": True}
                assert Endpoint.calls == 1
                for adapter in ("claude_adapter", "codex_adapter"):
                    module = f"engineering_preferences.{adapter}"
                    if find_spec(module):
                        model["command"] = ["python3", "-m", module]
                        context = {"pr": "https://github.com/example/demo/pull/7", "discussion": []}
                        assert analysis.model_call(db, model, analysis.EXTRACT, context, lambda _: None) == {"observations": []}
        finally:
            os.environ.clear()
            os.environ.update(previous)
            server.shutdown()
            thread.join()

    if semantic_extra:
        import numpy
        import onnxruntime
        import tokenizers

        assert numpy.zeros(1).size and onnxruntime.get_available_providers() and tokenizers.Tokenizer
    else:
        assert f"{command}[semantic]" in call("semantic", "index", success=False)
    print(f"Installed {command} {package.version}: {sum(f.stat().st_size for f in install_path.rglob('*') if f.is_file()):,} bytes including bytecode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--semantic", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="copy-me-installed-") as directory:
        exercise(Path(directory), args.semantic)
