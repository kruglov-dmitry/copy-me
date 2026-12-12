"""A model may omit the portable projection in an otherwise valid extraction."""

import unittest
from unittest.mock import patch

from engineering_preferences.refresh import PORTABLE_EXTRACT, PORTABLE_REPAIR, extract_model_observations


class PortableSummaryTests(unittest.TestCase):
    def test_repairs_only_missing_summaries(self):
        evidence = [{"pr": "example"}]
        clean = {"text": "Test input boundaries.", "rationale": "Catch edge cases."}
        raw = {"text": "Original wording.", "rationale": "Original rationale.",
               "origin": "explicit", "evidence": evidence}
        existing = {**raw, "portable": clean}
        requests = []

        def call(db, model, prompt, context, validate):
            requests.append((prompt, context))
            if prompt == PORTABLE_EXTRACT:
                result = {"observations": [raw, existing]}
            else:
                result = {"portable_summaries": [clean]}
            validate(result)
            return result

        with patch("engineering_preferences.refresh.model_call", side_effect=call):
            result = extract_model_observations(None, {}, {"pr": "example"}, {("example", None)})
        self.assertEqual(requests[1], (PORTABLE_REPAIR, [
            {"text": raw["text"], "rationale": raw["rationale"]},
        ]))
        self.assertEqual(result["observations"], [existing, existing])
        self.assertNotIn("portable", raw)

    def test_rejects_malformed_repair(self):
        raw = {"text": "Review finding.", "rationale": "Reason.", "origin": "inferred",
               "evidence": [{"pr": "example"}]}

        def call(db, model, prompt, context, validate):
            result = {"observations": [raw]} if prompt == PORTABLE_EXTRACT else {"portable_summaries": []}
            validate(result)
            return result

        with patch("engineering_preferences.refresh.model_call", side_effect=call):
            with self.assertRaisesRegex(ValueError, "sanitized summaries on retry"):
                extract_model_observations(None, {}, {"pr": "example"}, {("example", None)})
