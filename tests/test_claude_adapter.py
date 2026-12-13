import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engineering_preferences.analysis import SYNTHESIZE
from engineering_preferences.claude_adapter import invoke
from engineering_preferences.structured_output import response_schema
from engineering_preferences.refresh import PORTABLE_EXTRACT, PORTABLE_REPAIR


class ClaudeAdapterTests(unittest.TestCase):
    def test_schemas_cover_refresh_stages(self):
        extraction = response_schema(PORTABLE_EXTRACT, 3)["properties"]["observations"]["items"]
        self.assertIn("portable", extraction["required"])
        self.assertIn("portable_summaries", response_schema(PORTABLE_REPAIR, 0)["required"])
        synthesis = response_schema(SYNTHESIZE, 3)["properties"]["principles"]["items"]
        self.assertIn("evidence", synthesis["required"])
        self.assertEqual(synthesis["properties"]["evidence"]["items"]["maximum"], 3)
        self.assertEqual(synthesis["properties"]["evidence"]["minItems"], 1)
        self.assertNotIn("procedure", synthesis["required"])

    def test_unwraps_structured_result(self):
        result = {"observations": [{"evidence": [2]}]}
        pr, comment = "https://example.test/pr/1", "https://example.test/pr/1#note_7"
        request = {"model": "claude-opus-5-5", "instructions": PORTABLE_EXTRACT,
                   "evidence": {"pr": pr, "discussion": [{"url": comment}, {"url": None}]}}
        with patch("engineering_preferences.claude_adapter.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout=json.dumps(
                {"result": "other text", "structured_output": result},
            ))
            self.assertEqual(invoke(request), {"observations": [
                {"evidence": [{"pr": pr, "comment": comment}]},
            ]})
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("--tools") + 1], "")
            self.assertEqual(command[command.index("--model") + 1], request["model"])
            sent = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(sent["evidence"], request["evidence"])
            self.assertEqual(sent["citation_catalog"], [
                {"id": 1, "pr": pr, "comment": None},
                {"id": 2, "pr": pr, "comment": comment},
            ])

    def test_synthesis_restores_exact_pairs_and_rejects_unknown_ids(self):
        request = {"model": "fixture", "instructions": SYNTHESIZE, "evidence": [
            {"evidence": [{"pr": "local", "comment": "1"}, {"pr": "imported", "comment": None}]},
            {"evidence": [{"pr": "local", "comment": "1"}]},
        ]}
        with patch("engineering_preferences.claude_adapter.subprocess.run") as run:
            for ids in ([3], [], ["2"], [True]):
                run.return_value = SimpleNamespace(stdout=json.dumps(
                    {"structured_output": {"principles": [{"evidence": ids}]}},
                ))
                with self.assertRaisesRegex(ValueError, "outside the supplied catalog"):
                    invoke(request)
            run.return_value = SimpleNamespace(stdout=json.dumps(
                {"structured_output": {"principles": [{"evidence": [2, 1, 2]}]}},
            ))
            self.assertEqual(invoke(request), {"principles": [{"evidence": [
                {"pr": "imported", "comment": None}, {"pr": "local", "comment": "1"},
            ]}]})

    def test_missing_structured_result_fails(self):
        request = {"model": "fixture", "instructions": PORTABLE_REPAIR, "evidence": []}
        with patch("engineering_preferences.claude_adapter.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout='{"result":"not structured"}')
            with self.assertRaisesRegex(ValueError, "structured result"):
                invoke(request)
