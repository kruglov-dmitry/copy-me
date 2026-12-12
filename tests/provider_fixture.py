#!/usr/bin/env python3
"""Small gh/glab protocol fixture with overlapping provider IDs."""

import json
import os
from pathlib import Path
import sys


def github(endpoint):
    user = {"login": "personal-user", "id": 4}
    pr = {"id": 7, "number": 1, "html_url": "https://github.com/acme/private/pull/1",
          "user": {"login": "pr-author"}, "title": "GitHub fixture", "updated_at": "2026-01-01T00:00:00Z",
          "base": {"repo": {"id": 9}}}
    if "/pulls?" in endpoint:
        return [pr]
    if endpoint.endswith("/pulls/1"):
        return pr
    if "/pulls/1/comments" in endpoint:
        return [[{"id": 7, "user": user, "body": "Validate boundary behavior.", "created_at": "2025-12-01T10:00:00Z",
                  "html_url": pr["html_url"] + "#discussion_r7", "path": "entry.py"}]]
    return [[]]


def gitlab(endpoint):
    user = {"username": "work-user", "id": 4}
    edited = Path(os.environ["FIXTURE_EDIT"]).exists()
    mr = {"id": 7, "iid": 1, "author": {"username": "mr-author"}, "title": "GitLab fixture",
          "description": "Work change", "web_url": "https://git.corp.test/acme/private/-/merge_requests/1",
          "updated_at": f"2026-01-0{2 if edited else 1}T00:00:00Z"}
    if endpoint == "projects/acme%2Fprivate":
        return {"id": 9, "path_with_namespace": "acme/private"}
    if "/merge_requests?" in endpoint:
        return [mr]
    if endpoint.endswith("/merge_requests/1"):
        return mr
    if "/discussions?" in endpoint:
        body = "Revised behavior and regression checks." if edited else "Check authentication error handling."
        return [{"id": "thread", "notes": [
            {"id": 7, "author": user, "body": body, "created_at": "2026-01-02T10:00:00Z", "position": {"new_path": "private.py"}},
            {"id": 8, "author": {"username": "other-person"}, "body": "Thanks for clarifying."},
        ]}]
    if endpoint.endswith("/approvals"):
        return {"approved": True, "approved_by": [{"user": user}]}
    if "/diffs?" in endpoint:
        return [{"new_path": "private.py", "old_path": "private.py", "diff": "SENSITIVE_SOURCE"}]
    return []


if __name__ == "__main__":
    endpoint = sys.argv[-1]
    result = github(endpoint) if Path(sys.argv[0]).name == "gh" else gitlab(endpoint)
    print(json.dumps(result))
