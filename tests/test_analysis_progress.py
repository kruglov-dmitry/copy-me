import json
import sqlite3
from contextlib import closing, redirect_stderr
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engineering_preferences.analysis import model_call
from engineering_preferences.analysis_progress import AnalysisProgress


class AnalysisProgressTests(unittest.TestCase):
    def test_progress_distinguishes_cached_requests(self):
        stream = StringIO()
        model = {"id": "test", "command": ["fixture"], "authorized_for_repository_data": True}
        result = {"observations": []}
        with closing(sqlite3.connect(":memory:")) as database:
            database.execute("CREATE TABLE model_cache (fingerprint TEXT PRIMARY KEY, payload TEXT)")
            with redirect_stderr(stream), AnalysisProgress(2) as progress:
                progress.set_total(2)
                with patch("engineering_preferences.analysis.subprocess.run") as run:
                    run.return_value = SimpleNamespace(stdout=json.dumps(result))
                    for _ in range(2):
                        model_call(database, model, "Prompt", {}, self.assertIsNotNone,
                                   on_request=lambda cached: progress.request("Extraction", cached))
                        progress.complete_context(0)
                    run.assert_called_once()
                progress.synthesize(2)
        report = stream.getvalue()
        self.assertIn("Extraction context 1 · calling model", report)
        self.assertIn("Synthesizing 2 observations", report)
        self.assertIn("2/2 contexts complete · 0 observations · 1 model calls · 1 cache hits", report)
