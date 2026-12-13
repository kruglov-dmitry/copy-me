"""Provider-aware evidence and explicit person associations."""

import hashlib
import json
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY, repository_id TEXT NOT NULL, provider TEXT NOT NULL,
    host TEXT NOT NULL, repository TEXT NOT NULL, number INTEGER NOT NULL,
    updated_at TEXT, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_repository ON changes(provider, host, repository, number);
CREATE TABLE IF NOT EXISTS profile_review_eligibility (
    person TEXT NOT NULL, change_id TEXT NOT NULL, identity_key TEXT NOT NULL, policy_version INTEGER NOT NULL,
    eligible INTEGER NOT NULL CHECK(eligible IN (0,1)), reason TEXT NOT NULL,
    qualifying_threads INTEGER NOT NULL, evaluated_at TEXT NOT NULL,
    changes_after INTEGER NOT NULL DEFAULT 0 CHECK(changes_after IN (0,1)),
    discussion_after INTEGER NOT NULL DEFAULT 0 CHECK(discussion_after IN (0,1)),
    PRIMARY KEY(person, change_id)
);
CREATE INDEX IF NOT EXISTS profile_review_eligibility_change ON profile_review_eligibility(change_id);
CREATE TABLE IF NOT EXISTS profile_review_followups (
    person TEXT NOT NULL, change_id TEXT NOT NULL, comment_id TEXT NOT NULL,
    kind TEXT NOT NULL, followup_ref TEXT NOT NULL, observed_at TEXT,
    PRIMARY KEY(person, change_id, comment_id, kind, followup_ref)
);
CREATE INDEX IF NOT EXISTS profile_review_followups_change ON profile_review_followups(change_id);
CREATE TRIGGER IF NOT EXISTS profile_review_followups_updated
AFTER UPDATE OF payload,host,provider ON changes
WHEN OLD.payload IS NOT NEW.payload OR OLD.host IS NOT NEW.host OR OLD.provider IS NOT NEW.provider
BEGIN
    DELETE FROM profile_review_followups WHERE change_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS profile_review_followups_deleted AFTER DELETE ON changes
BEGIN
    DELETE FROM profile_review_followups WHERE change_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS profile_review_eligibility_updated
AFTER UPDATE OF payload,host,provider ON changes
WHEN OLD.payload IS NOT NEW.payload OR OLD.host IS NOT NEW.host OR OLD.provider IS NOT NEW.provider
BEGIN
    DELETE FROM profile_review_eligibility WHERE change_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS profile_review_eligibility_deleted AFTER DELETE ON changes
BEGIN
    DELETE FROM profile_review_eligibility WHERE change_id=OLD.id;
END;
CREATE TABLE IF NOT EXISTS observations (
    person TEXT NOT NULL, id TEXT NOT NULL, context_id TEXT,
    provenance TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(person, id, provenance)
);
CREATE INDEX IF NOT EXISTS observation_context ON observations(person, context_id);
CREATE TABLE IF NOT EXISTS analyzed_contexts (
    person TEXT NOT NULL, context_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY(person, context_id)
);
CREATE TABLE IF NOT EXISTS person_identities (
    person TEXT NOT NULL, kind TEXT NOT NULL, host TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY(person, kind, host, value)
);
CREATE TABLE IF NOT EXISTS evidence_categories (
    key TEXT PRIMARY KEY, label TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence_annotations (
    person TEXT NOT NULL, change_id TEXT NOT NULL, target_id TEXT NOT NULL,
    category_key TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('confirmed', 'rejected')),
    updated_at TEXT NOT NULL,
    PRIMARY KEY(person, change_id, target_id, category_key)
);
CREATE TABLE IF NOT EXISTS dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS semantic_embeddings (
    model TEXT NOT NULL, input_version TEXT NOT NULL, target_id TEXT NOT NULL,
    change_id TEXT, kind TEXT NOT NULL, content_hash TEXT NOT NULL,
    source_hash TEXT, change_hash TEXT, omitted_tokens INTEGER NOT NULL, vector BLOB NOT NULL,
    PRIMARY KEY(model,input_version,target_id)
);
CREATE INDEX IF NOT EXISTS semantic_change ON semantic_embeddings(model,input_version,change_id);
CREATE TABLE IF NOT EXISTS semantic_predictions (
    person TEXT NOT NULL, target_id TEXT NOT NULL, change_id TEXT NOT NULL,
    source_hash TEXT NOT NULL, state TEXT NOT NULL, candidates TEXT NOT NULL,
    PRIMARY KEY(person,target_id)
);
CREATE INDEX IF NOT EXISTS semantic_prediction_state ON semantic_predictions(person,state,change_id);
CREATE TABLE IF NOT EXISTS semantic_runs (
    person TEXT PRIMARY KEY, model TEXT NOT NULL, input_version TEXT NOT NULL,
    ranked_at TEXT NOT NULL, settings TEXT NOT NULL
);
"""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def opaque(*parts):
    return hashlib.sha256(canonical(parts).encode("utf-8")).hexdigest()


def comment_id(change_id, group, source_id):
    return opaque("comment", change_id, group, source_id)


def discussion_threads(payload):
    """Group provider comments using the same roots as analysis contexts."""
    threads = {}
    for comment in payload.get("inline", []):
        root = comment.get("thread_id") or comment.get("in_reply_to_id") or comment["id"]
        threads.setdefault(root, []).append(("inline", comment))
    for group in ("discussion", "reviews"):
        for comment in payload.get(group, []):
            root = comment.get("thread_id") or "general"
            threads.setdefault(root, []).append((group, comment))
    return threads


def change_record(provider, host, repository, stable_repository, payload):
    repository_id = opaque("repository", provider, host, str(stable_repository))
    pull = payload["pull"]
    number = int(pull["number"])
    return {
        "id": opaque("change", repository_id, number), "repository_id": repository_id,
        "provider": provider, "host": host, "repository": repository, "number": number,
        "updated_at": pull.get("updated_at"), "payload": payload,
    }


def github_record(repository, payload):
    base = (payload["pull"].get("base") or {}).get("repo") or {}
    return change_record("github", "github.com", repository, base.get("id") or repository, payload)


def timestamp(value):
    if not value:
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return date.astimezone(timezone.utc) if date.tzinfo else None


def save_change(db, record, *, imported=False):
    old = db.execute("SELECT updated_at, payload FROM changes WHERE id=?", (record["id"],)).fetchone()
    payload = canonical(record["payload"])
    if old and canonical(json.loads(old[1])) == payload:
        return "unchanged"
    if old and imported:
        earlier, later = timestamp(old[0]), timestamp(record["updated_at"])
        if earlier is None or later is None or later <= earlier:
            return "conflicting"
    db.execute(
        """INSERT INTO changes VALUES (:id,:repository_id,:provider,:host,:repository,:number,:updated_at,:payload)
           ON CONFLICT(id) DO UPDATE SET repository=excluded.repository,
           updated_at=excluded.updated_at,payload=excluded.payload""",
        {**record, "payload": payload},
    )
    return "updated" if old else "new"


def migrate_review_flags(db):
    flags = {"changes_after": "verified_non_merge_push", "discussion_after": "substantive_reply"}
    columns = {row[1] for row in db.execute("PRAGMA table_info(profile_review_eligibility)")}
    if flags.keys() <= columns:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(profile_review_eligibility)")}
        for field, reason in flags.items():
            if field not in columns:
                db.execute(f"""ALTER TABLE profile_review_eligibility ADD COLUMN {field}
                               INTEGER NOT NULL DEFAULT 0 CHECK({field} IN (0,1))""")
                db.execute(f"""UPDATE profile_review_eligibility SET {field}=1
                               WHERE instr('+' || reason || '+', ?) > 0""", (f"+{reason}+",))


def backfill(db):
    if db.execute("SELECT 1 FROM dataset_metadata WHERE key='github_backfill_v1'").fetchone():
        return
    with db:
        for repository, payload in db.execute("SELECT repository,payload FROM pulls"):
            save_change(db, github_record(repository, json.loads(payload)), imported=True)
        db.execute("INSERT OR IGNORE INTO dataset_metadata VALUES ('github_backfill_v1','1')")


def all_changes(db):
    columns = ("id", "repository_id", "provider", "host", "repository", "number", "updated_at", "payload")
    for row in db.execute("SELECT " + ",".join(columns) + " FROM changes ORDER BY id"):
        yield dict(zip(columns, (*row[:-1], json.loads(row[-1]))))


def identities(person):
    for login in person.get("github", []):
        yield ("github", "github.com", login.casefold())
    for host, logins in person.get("gitlab", {}).items():
        for login in logins:
            yield ("gitlab", host.casefold(), login.casefold())
    for email in person.get("emails", []):
        yield ("email", "", email.casefold())


def saved_identities(db, person, configuration):
    result = set(identities(configuration))
    result.update(db.execute(
        "SELECT kind,host,value FROM person_identities WHERE person=?", (person,),
    ))
    return result
