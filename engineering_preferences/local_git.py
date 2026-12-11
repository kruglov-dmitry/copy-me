"""Collect commit evidence without modifying the source checkout."""

import json
from pathlib import Path
import subprocess


def git(path, *args):
    return subprocess.run(
        ["git", "--no-pager", "-C", str(path), *args],
        capture_output=True, text=True, errors="replace", check=True,
    ).stdout


def collect_local(database, path, emails, limit):
    emails = {email.casefold() for email in emails}
    history = git(path, "log", "HEAD", "--all", "--no-merges", "--format=%H%x09%ae")
    count = 0
    for line in history.splitlines():
        sha, email = line.split("\t", 1)
        if emails and email.casefold() not in emails:
            continue
        metadata = git(path, "show", "-s", "--format=%aI%x00%B", sha)
        date, message = metadata.split("\0", 1)
        patch = git(
            path, "show", "--format=", "--no-ext-diff", "--no-textconv",
            "--stat", "--patch", "-U2", sha, "--",
        )
        payload = {
            "commit": sha,
            "author_date": date,
            "message": message.strip()[:4000],
            "diff": patch[:12000],
            "diff_truncated": len(patch) > 12000,
        }
        with database:
            database.execute(
                "INSERT INTO local_commits VALUES (?, ?, ?, ?) "
                "ON CONFLICT(repository, sha) DO UPDATE SET "
                "email=excluded.email, payload=excluded.payload",
                (str(path), sha, email.casefold(), json.dumps(payload)),
            )
        count += 1
        if limit is not None and count >= limit:
            break
    return count


def local_contexts(database, paths, person, limit):
    emails = {email.casefold() for email in person.get("emails", [])}
    count = 0
    for path in paths:
        rows = database.execute(
            "SELECT sha, email, payload FROM local_commits WHERE repository = ? "
            "ORDER BY json_extract(payload, '$.author_date') DESC, sha",
            (str(path),),
        )
        for sha, email, payload in rows:
            if email not in emails:
                continue
            yield {
                "pr": f"{Path(path).as_uri()}#{sha}",
                "source_type": "local_git_commit",
                "discussion": [],
                "commit_evidence": json.loads(payload),
                "context_notes": [
                    "This is a non-merge commit attributed by Git author email.",
                    "PR reviews, discussion and decision rationale may be unavailable.",
                ],
            }
            count += 1
            if count >= limit:
                return
