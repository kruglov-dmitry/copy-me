import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engineering_preferences.analysis import SYNTHESIZE
from engineering_preferences.claude_adapter import invoke, response_schema
from engineering_preferences.refresh import PORTABLE_EXTRACT, PORTABLE_REPAIR


class ClaudeAdapterTests(unittest.TestCase):
    def test_schemas_cover_refresh_stages(self):
        extraction = response_schema(PORTABLE_EXTRACT)["properties"]["observations"]["items"]
        self.assertIn("portable", extraction["required"])
        self.assertIn("portable_summaries", response_schema(PORTABLE_REPAIR)["required"])
        synthesis = response_schema(SYNTHESIZE)["properties"]["principles"]["items"]
        self.assertIn("evidence", synthesis["required"])
        self.assertNotIn("procedure", synthesis["required"])

    def test_unwraps_structured_result(self):
        result = {"observations": []}
        request = {"model": "claude-opus-5-5", "instructions": PORTABLE_EXTRACT,
                   "evidence": {"body": "Fixture"}}
        with patch("engineering_preferences.claude_adapter.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout=json.dumps(
                {"result": "other text", "structured_output": result},
            ))
            self.assertEqual(invoke(request), result)
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("--tools") + 1], "")
            self.assertEqual(command[command.index("--model") + 1], request["model"])
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), request)

    def test_missing_structured_result_fails(self):
        request = {"model": "fixture", "instructions": PORTABLE_REPAIR, "evidence": []}
        with patch("engineering_preferences.claude_adapter.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout='{"result":"not structured"}')
            with self.assertRaisesRegex(ValueError, "structured result"):
                invoke(request)
