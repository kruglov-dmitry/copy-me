"""Human annotations and category management over collected evidence."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from importlib.resources import files
import json
import re
from uuid import uuid4

import yaml

from .records import all_changes, canonical, comment_id, discussion_threads, opaque


REVIEW_STATES = {"unreviewed", "partial", "complete", "irrelevant"}
DECISIONS = {"confirmed", "rejected", "unreviewed"}
DIGEST = re.compile(r"[0-9a-f]{64}")
CATEGORY_FIELDS = ("key", "label", "description", "category_group", "aliases",
                   "positive_examples", "negative_examples", "archived", "merged_into", "updated_at")
DECISION_FIELDS = ("change_id", "target_id", "category_key", "decision", "updated_at",
                   "note", "location", "fingerprint", "provenance")
REVIEW_FIELDS = ("change_id", "target_id", "status", "fingerprint", "provenance", "updated_at")
SEED_VERSION = "annotation_taxonomy_v1"


@dataclass(frozen=True)
class EvidenceTarget:
    id: str
    kind: str
    source: object

    @cached_property
    def fingerprint(self):
        return opaque(self.source)


def evidence_targets(change_id, payload):
    """Derive target IDs on demand without copying collected payloads into annotations."""
    yield EvidenceTarget(change_id, "change", payload)
    for root, entries in discussion_threads(payload).items():
        yield EvidenceTarget(opaque("context", change_id, root), "thread", entries)
    for group in ("inline", "reviews", "discussion"):
        for record in payload.get(group, []):
            yield EvidenceTarget(comment_id(change_id, group, record["id"]), "comment", record)
    for file in payload.get("files", []):
        if file.get("filename"):
            yield EvidenceTarget(opaque("file-diff", change_id, file["filename"]), "file", file)


def target_for(db, change_id, target_id):
    row = db.execute("SELECT payload FROM changes WHERE id=?", (change_id,)).fetchone()
    if row:
        for target in evidence_targets(change_id, json.loads(row[0])):
            if target.id == target_id:
                return target
    raise ValueError("This evidence target is unavailable.")


def now():
    return datetime.now(timezone.utc).isoformat()


def migrate(db):
    """Upgrade the initial annotation tables and seed the editable registry once."""
    if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (SEED_VERSION,)).fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (SEED_VERSION,)).fetchone():
            return
        columns = (
            ("description", "TEXT NOT NULL DEFAULT ''"), ("category_group", "TEXT"),
            ("aliases", "TEXT NOT NULL DEFAULT '[]'"),
            ("positive_examples", "TEXT NOT NULL DEFAULT '[]'"),
            ("negative_examples", "TEXT NOT NULL DEFAULT '[]'"),
            ("archived", "INTEGER NOT NULL DEFAULT 0"), ("merged_into", "TEXT"),
            ("updated_at", "TEXT NOT NULL DEFAULT '1970-01-01T00:00:00+00:00'"),
        )
        for name, declaration in columns:
            db.execute(f"ALTER TABLE evidence_categories ADD COLUMN {name} {declaration}")
        db.execute("ALTER TABLE evidence_annotations RENAME TO evidence_annotations_legacy")
        db.execute("""CREATE TABLE evidence_annotations (
            person TEXT NOT NULL, change_id TEXT NOT NULL, target_id TEXT NOT NULL,
            category_key TEXT NOT NULL, decision TEXT NOT NULL
                CHECK(decision IN ('confirmed','rejected','unreviewed')),
            updated_at TEXT NOT NULL, note TEXT NOT NULL, location TEXT NOT NULL,
            fingerprint TEXT, provenance TEXT NOT NULL,
            PRIMARY KEY(person, change_id, target_id, category_key)
        )""")
        db.execute("""INSERT INTO evidence_annotations
            SELECT person,change_id,target_id,category_key,decision,
                   replace(updated_at,' ','T') || '+00:00','','',NULL,'human:legacy'
            FROM evidence_annotations_legacy""")
        db.execute("DROP TABLE evidence_annotations_legacy")
        db.execute("""CREATE TABLE evidence_reviews (
            person TEXT NOT NULL, change_id TEXT NOT NULL, target_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('unreviewed','partial','complete','irrelevant')),
            fingerprint TEXT, provenance TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(person, change_id, target_id)
        )""")
        db.execute("CREATE INDEX evidence_annotation_category ON evidence_annotations(person,category_key)")
        taxonomy = yaml.safe_load(files(__package__).joinpath("taxonomy.yml").read_text(encoding="utf-8"))
        for entry in taxonomy:
            entry.setdefault("updated_at", "1970-01-01T00:00:00+00:00")
            values = category_values(entry)
            db.execute(f"INSERT OR IGNORE INTO evidence_categories ({','.join(CATEGORY_FIELDS)}) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)", values)
        db.execute("INSERT INTO dataset_metadata VALUES (?, '1')", (SEED_VERSION,))


def category_values(entry):
    key, label = entry["key"], entry["label"].strip()
    if not key or not label or len(label) > 80:
        raise ValueError("Category names must contain 1–80 characters.")
    lists = []
    for field in ("aliases", "positive_examples", "negative_examples"):
        value = entry.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{field} must be a list of strings.")
        lists.append(canonical(value))
    return (key, label, entry.get("description", "").strip(), entry.get("category_group") or None,
            *lists, int(entry.get("archived", False)), entry.get("merged_into"), entry["updated_at"])


def categories(db):
    for row in db.execute(f"SELECT {','.join(CATEGORY_FIELDS)} FROM evidence_categories ORDER BY label COLLATE NOCASE"):
        entry = dict(zip(CATEGORY_FIELDS, row))
        for field in ("aliases", "positive_examples", "negative_examples"):
            entry[field] = json.loads(entry[field])
        entry["archived"] = bool(entry["archived"])
        yield entry


def save_category(db, label, *, key=None, **fields):
    editable = {"description", "category_group", "aliases", "positive_examples", "negative_examples", "archived"}
    if fields.keys() - editable:
        raise ValueError("Invalid editable category fields.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        registry = {entry["key"]: entry for entry in categories(db)}
        if key is not None and key not in registry:
            raise ValueError("Category unavailable.")
        current = registry.get(key, {})
        archived = fields.get("archived", current.get("archived", False))
        if current.get("merged_into") and not archived:
            raise ValueError("A merged category must remain archived.")
        label = label.strip()
        if not archived and any(
            entry["key"] != key and not entry["archived"] and entry["label"].casefold() == label.casefold()
            for entry in registry.values()
        ):
            raise ValueError("An active category already uses that name.")
        key = key or uuid4().hex
        entry = {**current, **fields, "key": key, "label": label, "updated_at": now()}
        values = category_values(entry)
        db.execute(f"""INSERT INTO evidence_categories ({','.join(CATEGORY_FIELDS)})
            VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
            {','.join(field + '=excluded.' + field for field in CATEGORY_FIELDS[1:])}""", values)
    return key


def archive_category(db, key):
    with db:
        row = db.execute("UPDATE evidence_categories SET archived=1,updated_at=? WHERE key=?", (now(), key))
        if not row.rowcount:
            raise ValueError("Category unavailable.")


def merge_categories(db, source, destination):
    with db:
        db.execute("BEGIN IMMEDIATE")
        registry = {entry["key"]: entry for entry in categories(db)}
        if (source == destination or source not in registry or destination not in registry
                or registry[source]["merged_into"] or registry[destination]["archived"]):
            raise ValueError("Select an unmerged source and a different active destination.")
        # Keep distinct decisions on the original categories, even when they disagree.
        db.execute("UPDATE evidence_categories SET archived=1,merged_into=?,updated_at=? WHERE key=?",
                   (destination, now(), source))


def canonical_category(registry, key):
    seen = set()
    while key in registry and registry[key]["merged_into"]:
        if key in seen:
            raise ValueError("Category merge cycle.")
        seen.add(key)
        key = registry[key]["merged_into"]
    return key


def human_provenance(db):
    db.execute("INSERT OR IGNORE INTO dataset_metadata VALUES ('instance_id',?)", (uuid4().hex,))
    return "human:" + db.execute("SELECT value FROM dataset_metadata WHERE key='instance_id'").fetchone()[0]


def set_annotation(db, person, change_id, target_id, category, decision, *, note="", location=""):
    if decision not in DECISIONS:
        raise ValueError("Choose confirmed, rejected, or unreviewed.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        target = target_for(db, change_id, target_id)
        entry = db.execute("SELECT archived FROM evidence_categories WHERE key=?", (category,)).fetchone()
        prior = db.execute(
            "SELECT 1 FROM evidence_annotations WHERE person=? AND change_id=? AND target_id=? AND category_key=?",
            (person, change_id, target_id, category),
        ).fetchone()
        if not entry or (entry[0] and not prior):
            raise ValueError("Select an active category.")
        db.execute("""INSERT INTO evidence_annotations VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(person,change_id,target_id,category_key) DO UPDATE SET
            decision=excluded.decision, updated_at=excluded.updated_at, note=excluded.note,
            location=excluded.location, fingerprint=excluded.fingerprint, provenance=excluded.provenance""",
            (person, change_id, target_id, category, decision, now(), note, location,
             target.fingerprint, human_provenance(db)))


def set_review(db, person, change_id, target_id, status):
    if status not in REVIEW_STATES:
        raise ValueError("Choose a valid evidence review status.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        target = target_for(db, change_id, target_id)
        db.execute("""INSERT INTO evidence_reviews VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(person,change_id,target_id) DO UPDATE SET status=excluded.status,
            fingerprint=excluded.fingerprint,provenance=excluded.provenance,updated_at=excluded.updated_at""",
            (person, change_id, target_id, status, target.fingerprint, human_provenance(db), now()))


def mark_irrelevant(db, person, change_id, target_id):
    set_review(db, person, change_id, target_id, "irrelevant")


def get_annotations(db, person, change_id):
    registry = {entry["key"]: entry for entry in categories(db)}
    yield from annotations_for_change(db, person, change_id, registry)


def annotations_for_change(db, person, change_id, registry):
    for row in db.execute(f"""SELECT {','.join(DECISION_FIELDS)} FROM evidence_annotations
                             WHERE person=? AND change_id=? ORDER BY target_id,category_key""",
                          (person, change_id)):
        decision = dict(zip(DECISION_FIELDS, row))
        key = decision["category_key"]
        decision["effective_category"] = canonical_category(registry, key)
        decision["label"] = registry.get(key, {}).get("label", key)
        yield decision


def review_summary(target, decisions, review):
    if not decisions and not review:
        return "unreviewed", False
    fingerprint = target.fingerprint
    stale = any(item["fingerprint"] != fingerprint for item in decisions)
    stale = stale or bool(review and review["fingerprint"] != fingerprint)
    if stale:
        status = "partial"
    elif review and review["status"] != "unreviewed":
        status = review["status"]
    else:
        status = "partial" if any(item["decision"] != "unreviewed" for item in decisions) else "unreviewed"
    return status, stale


def change_reviews(db, person, change_id):
    return {row[1]: dict(zip(REVIEW_FIELDS, row)) for row in db.execute(
        f"SELECT {','.join(REVIEW_FIELDS)} FROM evidence_reviews WHERE person=? AND change_id=?",
        (person, change_id),
    )}


def filter_evidence(db, person, *, category=None, status=None):
    """Yield matching collected targets; a category filter matches confirmed decisions."""
    if status is not None and status not in REVIEW_STATES:
        raise ValueError("Unknown evidence review status.")
    registry = {entry["key"]: entry for entry in categories(db)}
    if category is not None:
        category = canonical_category(registry, category)
    for change in all_changes(db):
        annotations = {}
        for item in annotations_for_change(db, person, change["id"], registry):
            annotations.setdefault(item["target_id"], []).append(item)
        reviews = change_reviews(db, person, change["id"])
        for target in evidence_targets(change["id"], change["payload"]):
            decisions = annotations.get(target.id, [])
            if category is not None and not any(
                item["effective_category"] == category and item["decision"] == "confirmed" for item in decisions
            ):
                continue
            state, stale = review_summary(target, decisions, reviews.get(target.id))
            if status is None or status == state:
                yield {"change_id": change["id"], "target_id": target.id, "kind": target.kind,
                       "status": state, "stale": stale}


def bundle_records(db, person, token):
    for entry in categories(db):
        yield {"kind": "category", "data": entry}
    for kind, table, fields in (
        ("annotation", "evidence_annotations", DECISION_FIELDS),
        ("review", "evidence_reviews", REVIEW_FIELDS),
    ):
        for row in db.execute(f"SELECT {','.join(fields)} FROM {table} WHERE person=? ORDER BY 1,2", (person,)):
            yield {"kind": kind, "data": {"person": token, **dict(zip(fields, row))}}


def parse_date(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        raise ValueError("Annotation timestamps must include a timezone.")
    return date


def import_category(db, item):
    if (not isinstance(item.get("key"), str) or not item["key"].strip() or len(item["key"]) > 160
            or not isinstance(item.get("label"), str) or not isinstance(item.get("description"), str)
            or not isinstance(item.get("archived"), bool)
            or any(item.get(key) is not None and not isinstance(item[key], str)
                   for key in ("category_group", "merged_into"))):
        raise ValueError("Invalid annotation category.")
    updated = parse_date(item["updated_at"])
    values = category_values(item)
    row = db.execute(f"SELECT {','.join(CATEGORY_FIELDS)} FROM evidence_categories WHERE key=?",
                     (item["key"],)).fetchone()
    if row == values:
        return "unchanged"
    if row and updated <= parse_date(row[-1]):
        return "conflicting"
    db.execute(f"""INSERT INTO evidence_categories ({','.join(CATEGORY_FIELDS)})
        VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
        {','.join(field + '=excluded.' + field for field in CATEGORY_FIELDS[1:])}""", values)
    return "updated" if row else "new"


def validate_registry(db):
    registry = {entry["key"]: entry for entry in categories(db)}
    for entry in registry.values():
        if entry["merged_into"] and (not entry["archived"] or canonical_category(registry, entry["key"]) not in registry):
            raise ValueError("Invalid category merge destination.")


def import_decision(db, kind, item, person):
    for field in ("change_id", "target_id", "fingerprint"):
        value = item[field]
        if field == "fingerprint" and value is None:
            continue
        if not isinstance(value, str) or not DIGEST.fullmatch(value):
            raise ValueError("Invalid annotation evidence reference.")
    if not isinstance(item["provenance"], str) or not re.fullmatch(r"human:(?:[0-9a-f]{32}|legacy)", item["provenance"]):
        raise ValueError("Invalid annotation provenance.")
    updated = parse_date(item["updated_at"])
    if kind == "annotation":
        table, fields = "evidence_annotations", DECISION_FIELDS
        if (item["decision"] not in DECISIONS
                or not all(isinstance(item[field], str) for field in ("note", "location"))
                or not db.execute("SELECT 1 FROM evidence_categories WHERE key=?", (item["category_key"],)).fetchone()):
            raise ValueError("Invalid category decision.")
        key_fields = fields[:3]
    else:
        table, fields = "evidence_reviews", REVIEW_FIELDS
        if item["status"] not in REVIEW_STATES:
            raise ValueError("Invalid evidence review status.")
        key_fields = fields[:2]
    values = tuple(item[field] for field in fields)
    where = " AND ".join(f"{field}=?" for field in ("person", *key_fields))
    row = db.execute(f"SELECT {','.join(fields)} FROM {table} WHERE {where}",
                     (person, *(item[field] for field in key_fields))).fetchone()
    if row == values:
        return "unchanged"
    if row:
        original = dict(zip(fields, row))
        if original["provenance"] != item["provenance"] or updated <= parse_date(original["updated_at"]):
            return "conflicting"
    db.execute(f"""INSERT INTO {table} (person,{','.join(fields)})
        VALUES ({','.join('?' for _ in range(len(fields) + 1))})
        ON CONFLICT(person,{','.join(key_fields)}) DO UPDATE SET
        {','.join(f'{field}=excluded.{field}' for field in fields if field not in key_fields)}""",
        (person, *values))
    return "updated" if row else "new"
