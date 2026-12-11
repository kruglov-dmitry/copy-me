"""SQLite storage and selection of discussions for a configured person."""

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS pulls (
    repository TEXT NOT NULL, number INTEGER NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY (repository, number)
);
CREATE TABLE IF NOT EXISTS local_commits (
    repository TEXT NOT NULL, sha TEXT NOT NULL, email TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY (repository, sha)
);
CREATE TABLE IF NOT EXISTS model_cache (
    fingerprint TEXT PRIMARY KEY, payload TEXT NOT NULL
);
"""


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(path)
    database.executescript(SCHEMA)
    return database


def collect(database, github, repository, limit, *, resume=False, workers=1):
    existing = {}
    if resume:
        existing = dict(database.execute(
            "SELECT number, json_extract(payload, '$.pull.updated_at') FROM pulls "
            "WHERE repository = ? AND json_type(payload, '$.timeline') = 'array'",
            (repository,),
        ))
    numbers = [
        pull["number"] for pull in github.pulls(repository, limit)
        if not resume or pull["number"] not in existing
        or existing[pull["number"]] != pull.get("updated_at")
    ]
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for start in range(0, len(numbers), workers):
            batch = numbers[start:start + workers]
            futures = {number: executor.submit(github.evidence, repository, number) for number in batch}
            failure = None
            for number, future in futures.items():
                try:
                    payload = future.result()
                except (ValueError, OSError) as error:
                    failure = error
                    continue
                with database:
                    database.execute(
                        "INSERT INTO pulls VALUES (?, ?, ?) "
                        "ON CONFLICT(repository, number) DO UPDATE SET payload=excluded.payload",
                        (repository, number, json.dumps(payload)),
                    )
                completed += 1
            if failure is not None:
                raise failure
    return completed


def login(record):
    return (record.get("user") or {}).get("login", "")


def comment_context(comment, accounts):
    return {
        "url": comment.get("html_url"),
        "author": login(comment),
        "selected_person": login(comment).casefold() in accounts,
        "body": (comment.get("body") or "")[:4000],
        "created_at": comment.get("submitted_at") or comment.get("created_at"),
        "path": comment.get("path"),
        "original_commit": comment.get("original_commit_id"),
        "commit": comment.get("commit_id"),
        "diff_hunk": (comment.get("diff_hunk") or "")[:3000],
    }


def discussions(database, repositories, person, limit):
    accounts = {value.casefold() for value in person.get("github", [])}
    emails = {value.casefold() for value in person.get("emails", [])}
    active_repositories = set(repositories)
    count = 0
    rows = database.execute(
        "SELECT repository, payload FROM pulls ORDER BY repository, number DESC"
    )
    for repository, payload in rows:
        if repository not in active_repositories:
            continue
        evidence = json.loads(payload)
        pull = evidence["pull"]
        pull_url = pull["html_url"]
        threads = {}
        for comment in evidence["inline"]:
            root = comment.get("in_reply_to_id") or comment["id"]
            threads.setdefault(root, []).append(comment)

        matched_commits = []
        commits = []
        for record in evidence["commits"]:
            commit = record["commit"]
            author = commit.get("author") or {}
            item = {
                "sha": record["sha"],
                "url": record.get("html_url"),
                "message": commit["message"][:600],
                "author_date": author.get("date"),
            }
            commits.append(item)
            if ((author.get("email") or "").casefold() in emails
                    or (record.get("author") or {}).get("login", "").casefold() in accounts):
                matched_commits.append(item)

        general = evidence["discussion"] + evidence["reviews"]
        proposed = list(threads.values())
        if general or matched_commits or login(pull).casefold() in accounts:
            proposed.append(general)
        for thread in proposed:
            entries = sorted(
                (comment_context(comment, accounts) for comment in thread),
                key=lambda comment: comment["created_at"] or "",
            )
            target = any(entry["selected_person"] and entry["body"].strip() for entry in entries)
            contributed = thread is general and (
                matched_commits or login(pull).casefold() in accounts
            )
            if not (target or contributed):
                continue
            paths = {entry["path"] for entry in entries if entry["path"]}
            files = [file for file in evidence["files"] if not paths or file["filename"] in paths
                     or file.get("previous_filename") in paths]
            yield {
                "pr": pull_url,
                "title": pull["title"],
                "description": (pull.get("body") or "")[:4000],
                "authored_pr": login(pull).casefold() in accounts,
                "discussion": entries,
                "selected_person_commits": matched_commits[:20],
                "pr_commits": commits[:20],
                "final_available_files": [
                    {"path": file["filename"], "previous_path": file.get("previous_filename"),
                     "patch": (file.get("patch") or "")[:2000]} for file in files[:8]
                ],
                "context_notes": [
                    "PR diffs show the latest available comparison. Earlier revisions may be absent.",
                    "Git author dates do not establish when commits became visible in the PR.",
                    "Context may be abbreviated for analysis.",
                ],
            }
            count += 1
            if count == limit:
                return
