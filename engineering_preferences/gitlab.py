"""Read-only GitLab merge request adapter for the existing discussion pipeline."""

import json
import re
import subprocess
from urllib.parse import quote

from .records import change_record, save_change


class GitLab:
    def __init__(self, host):
        self.host = host

    def get(self, endpoint, *, optional=False):
        result = subprocess.run(
            ["glab", "api", "--hostname", self.host, endpoint],
            capture_output=True, text=True, timeout=90,
        )
        if result.returncode:
            if "glab auth login" in result.stderr.lower() or re.search(r"\b401\b", result.stderr):
                raise ValueError(f"GitLab authentication failed. Run glab auth login --hostname {self.host}.")
            if optional and re.search(r"\b(?:403|404)\b", result.stderr):
                return None
            raise ValueError(f"GitLab request failed for {endpoint}: {result.stderr.strip()}")
        return json.loads(result.stdout)

    def pages(self, endpoint):
        joiner = "&" if "?" in endpoint else "?"
        page = 1
        while True:
            items = self.get(f"{endpoint}{joiner}per_page=100&page={page}")
            yield from items
            if len(items) < 100:
                return
            page += 1

    def changes(self, repository, limit=None, existing=None, progress=None):
        project = self.get(f"projects/{quote(repository, safe='')}")
        endpoint = f"projects/{project['id']}/merge_requests"
        for index, pull in enumerate(self.pages(f"{endpoint}?order_by=updated_at&sort=desc")):
            if limit is not None and index >= limit:
                break
            if existing and pull["iid"] in existing and existing[pull["iid"]] == pull.get("updated_at"):
                if progress:
                    progress("skipped", pull["iid"])
                continue
            if progress:
                progress("fetching", pull["iid"])
            route = f"{endpoint}/{pull['iid']}"
            detail = self.get(route)
            discussions = list(self.pages(f"{route}/discussions"))
            commits = list(self.pages(f"{route}/commits"))
            diffs = list(self.pages(f"{route}/diffs"))
            approvals = self.get(f"{route}/approvals", optional=True)
            payload = normalize(detail, discussions, commits, diffs)
            if isinstance(approvals, dict):
                payload["approval_state"] = {
                    key: approvals[key] for key in ("approved", "approved_by", "approvals_required", "approvals_left")
                    if key in approvals
                }
            yield change_record("gitlab", self.host, project["path_with_namespace"], project["id"], payload)


def account(author):
    return {**(author or {}), "login": (author or {}).get("username", "")}


def normalize(mr, discussions, commits, diffs):
    url = mr["web_url"]
    inline, general, reviews = [], [], []
    for thread in discussions:
        notes = thread.get("notes", [])
        inline_thread = any(note.get("position") for note in notes)
        for note in notes:
            position = note.get("position") or {}
            record = {
                **note, "user": account(note.get("author")), "html_url": f"{url}#note_{note['id']}",
                "thread_id": thread["id"], "path": position.get("new_path") or position.get("old_path"),
                "in_reply_to_id": notes[0]["id"] if note["id"] != notes[0]["id"] else None,
                "original_commit_id": position.get("head_sha"),
            }
            if note.get("system"):
                if any(word in (note.get("body") or "").lower() for word in ("approved", "requested changes", "unapproved")):
                    reviews.append(record)
            elif inline_thread:
                inline.append(record)
            else:
                general.append(record)
    return {
        "pull": {**mr, "number": mr["iid"], "body": mr.get("description"),
                 "html_url": url, "user": account(mr.get("author"))},
        "inline": inline, "discussion": general, "reviews": reviews,
        "commits": [
            {"sha": item["id"], "html_url": f"{url.split('/-/merge_requests/')[0]}/-/commit/{item['id']}",
             **({"parents": [{"sha": parent} for parent in item["parent_ids"]]}
                if isinstance(item.get("parent_ids"), list) else {}),
             "commit": {"message": item.get("message", ""), "author": {
                 "name": item.get("author_name"), "email": item.get("author_email"),
                 "date": item.get("authored_date"),
             }}}
            for item in commits
        ],
        "files": [
            {**item, "filename": item["new_path"], "previous_filename": item["old_path"],
             "patch": item.get("diff")}
            for item in diffs
        ],
        "timeline": [note for thread in discussions for note in thread.get("notes", []) if note.get("system")],
    }


def collect_gitlab(database, gitlab, repository, limit, *, resume=False, progress=None):
    existing = dict(database.execute(
        "SELECT number,updated_at FROM changes WHERE provider='gitlab' AND host=? AND repository=?",
        (gitlab.host, repository),
    )) if resume else None
    total = 0
    for record in gitlab.changes(repository, limit, existing, progress):
        with database:
            status = save_change(database, record)
        if progress:
            progress(status, record["number"])
        total += 1
    return total
