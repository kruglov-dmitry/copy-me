import json
from pathlib import Path
import unittest
from unittest.mock import patch

from engineering_preferences.analysis import SYNTHESIZE
from engineering_preferences.codex_adapter import invoke


class CodexAdapterTest(unittest.TestCase):
    def test_synthesis_uses_structured_output_and_restores_citations(self):
        citation = {"pr": "https://example.test/1", "comment": None}
        request = {
            "model": "codex/default", "instructions": SYNTHESIZE,
            "evidence": [{"evidence": [citation]}],
        }

        def run(command, *, cwd, input, **kwargs):
            self.assertNotIn("--model", command)
            self.assertIn("--ephemeral", command)
            self.assertIn("citation_catalog", input)
            schema = json.loads((cwd / "schema.json").read_text())
            principle = schema["properties"]["principles"]["items"]
            self.assertEqual(set(principle["required"]), set(principle["properties"]))
            self.assertIn({"type": "null"}, principle["properties"]["procedure"]["anyOf"])
            Path(cwd, "result.json").write_text(json.dumps({
                "principles": [{"title": "Small changes", "category": None,
                                "procedure": None, "evidence": [1]}],
            }))

        with patch("engineering_preferences.codex_adapter.subprocess.run", side_effect=run):
            self.assertEqual(invoke(request), {
                "principles": [{"title": "Small changes", "evidence": [citation]}],
            })
