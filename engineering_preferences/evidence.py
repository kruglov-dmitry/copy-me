"""SQLite storage and selection of discussions for a configured person."""

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

from . import records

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
    database.executescript(SCHEMA + records.SCHEMA)
    records.backfill(database)
    return database


def collect(database, github, repository, limit, *, resume=False, workers=1, progress=None):
    existing = {}
    if resume:
        existing = dict(database.execute(
            "SELECT number, json_extract(payload, '$.pull.updated_at') FROM pulls "
            "WHERE repository = ? AND json_type(payload, '$.timeline') = 'array'",
            (repository,),
        ))
    numbers = []
    for pull in github.pulls(repository, limit):
        number = pull["number"]
        if number in existing and existing[number] == pull.get("updated_at"):
            if progress:
                progress("skipped", number)
        else:
            numbers.append(number)
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for start in range(0, len(numbers), workers):
            batch = numbers[start:start + workers]
            futures = {number: executor.submit(github.evidence, repository, number) for number in batch}
            failure = None
            for number, future in futures.items():
                if progress:
                    progress("fetching", number)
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
                    status = records.save_change(database, records.github_record(repository, payload))
                if progress:
                    progress(status, number)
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
    configured = set(repositories)
    changes = (
        record for record in records.all_changes(database)
        if record["provider"] == "github" and record["repository"] in configured
    )
    yield from change_discussions(changes, set(records.identities(person)), limit)


def change_discussions(changes, identities, limit=None):
    emails = {value for kind, _, value in identities if kind == "email"}
    count = 0
    for record in changes:
        accounts = {
            value for kind, host, value in identities
            if kind == record["provider"] and host == record["host"]
        }
        evidence = record["payload"]
        pull = evidence["pull"]
        pull_url = pull["html_url"]
        threads = {}
        for comment in evidence["inline"]:
            root = comment.get("thread_id") or comment.get("in_reply_to_id") or comment["id"]
            threads.setdefault(root, []).append(comment)

        matched_commits = []
        commits = []
        for revision in evidence["commits"]:
            commit = revision["commit"]
            author = commit.get("author") or {}
            item = {
                "sha": revision["sha"],
                "url": revision.get("html_url"),
                "message": commit["message"][:600],
                "author_date": author.get("date"),
            }
            commits.append(item)
            if ((author.get("email") or "").casefold() in emails
                    or (revision.get("author") or {}).get("login", "").casefold() in accounts):
                matched_commits.append(item)

        general = []
        for comment in evidence["discussion"] + evidence["reviews"]:
            if comment.get("thread_id"):
                threads.setdefault(comment["thread_id"], []).append(comment)
            else:
                general.append(comment)
        proposed = list(threads.items())
        if general or matched_commits or login(pull).casefold() in accounts:
            proposed.append(("general", general))
        for thread_id, thread in proposed:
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
                "context_id": records.opaque("context", record["id"], thread_id),
                "source_id": record["id"],
                "repository_id": record["repository_id"],
                "provider": record["provider"],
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
