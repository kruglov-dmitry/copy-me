"""Deterministic adapter used to count extraction and synthesis requests."""

import json
from pathlib import Path
import sys

request = json.load(sys.stdin)
path = Path(sys.argv[1])
evidence = request["evidence"]
with path.open("a") as log:
    print("synthesis" if isinstance(evidence, list) else "extraction", file=log)

if isinstance(evidence, list):
    references = [ref for item in evidence for ref in item["evidence"]]
    amount = 1 if any("Revised" in item["text"] for item in evidence) else 8
    print(json.dumps({"principles": [{
        "title": f"Check behavior {index}", "description": "Exercise failure paths.",
        "rationale": "Catch regressions.", "applicability": "Changed behavior.",
        "exceptions": "None observed.", "guidance": "Choose a boundary case.",
        "procedure": ["Find a boundary case."], "evidence": references,
    } for index in range(amount)]}))
else:
    comment = next(item for item in evidence["discussion"] if item["selected_person"])
    print(json.dumps({"observations": [{
        "text": comment["body"], "rationale": "Assesses behavior.", "origin": "explicit",
        "portable": {"text": "Test failure paths.", "rationale": "Detect regressions."},
        "evidence": [{"pr": evidence["pr"], "comment": comment["url"]}],
    }]}))
