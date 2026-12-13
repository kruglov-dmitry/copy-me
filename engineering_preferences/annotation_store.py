"""Human annotations and category management over collected evidence."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from importlib.resources import files
import json
import re
from uuid import uuid4

import yaml

from .evidence_targets import diff_hunks
from .records import all_changes, canonical, comment_id, discussion_threads, opaque


REVIEW_STATES = {"unreviewed", "partial", "complete", "irrelevant"}
DECISIONS = {"confirmed", "rejected", "unreviewed"}
DIGEST = re.compile(r"[0-9a-f]{64}")
CATEGORY_FIELDS = ("key", "label", "description", "category_group", "aliases",
                   "positive_examples", "negative_examples", "archived", "merged_into", "updated_at")
DECISION_FIELDS = ("change_id", "target_id", "category_key", "decision", "updated_at",
                   "note", "location", "fingerprint", "provenance", "position", "relevance_reviewed", "definition")
REVIEW_FIELDS = ("change_id", "target_id", "status", "fingerprint", "provenance", "updated_at", "relevance_reviewed", "taxonomy", "judgments")
INSPECTION_FIELDS = ("change_id", "fingerprint", "provenance", "updated_at")
SEED_VERSION = "annotation_taxonomy_v1"
POSITION_VALUES = {"", "supports", "challenges", "mixed"}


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
            file_id = opaque("file-diff", change_id, file["filename"])
            yield EvidenceTarget(file_id, "file", file)
            for identifier, hunk in diff_hunks(file_id, file):
                yield EvidenceTarget(identifier, "hunk", hunk)


def target_for(db, change_id, target_id):
    row = db.execute("SELECT payload FROM changes WHERE id=?", (change_id,)).fetchone()
    if row:
        for target in evidence_targets(change_id, json.loads(row[0])):
            if target.id == target_id:
                return target
    raise ValueError("This evidence target is unavailable.")


def check_change_version(db, change_id, version):
    if version is not None:
        row = db.execute("SELECT provider,host,repository,number,payload FROM changes WHERE id=?",
                         (change_id,)).fetchone()
        if not row or opaque(*row) != version:
            raise ValueError("This change differs from the frozen review plan.")


def now():
    return datetime.now(timezone.utc).isoformat()


def migrate_v1(db):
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


def migrate_v2(db):
    migrate_v1(db)
    version = "annotation_relevance_v2"
    if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (version,)).fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (version,)).fetchone():
            return
        db.execute("ALTER TABLE evidence_annotations ADD COLUMN position TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE evidence_annotations ADD COLUMN relevance_reviewed INTEGER NOT NULL DEFAULT 0")
        db.execute("ALTER TABLE evidence_reviews ADD COLUMN relevance_reviewed INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE annotation_actions (
            id INTEGER PRIMARY KEY, person TEXT NOT NULL, created_at TEXT NOT NULL,
            changes TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE annotation_workspace (
            person TEXT PRIMARY KEY, filters TEXT NOT NULL, change_id TEXT, target_id TEXT
        )""")
        taxonomy = yaml.safe_load(files(__package__).joinpath("taxonomy.yml").read_text(encoding="utf-8"))
        for entry in taxonomy:
            db.execute("""UPDATE evidence_categories SET description=?,negative_examples=?,positive_examples=?,
                             updated_at='1970-01-01T00:00:01+00:00'
                         WHERE key=? AND label=? AND updated_at='1970-01-01T00:00:00+00:00'
                               AND archived=0 AND merged_into IS NULL""",
                       (entry["description"], canonical(entry.get("negative_examples", [])),
                        canonical(entry.get("positive_examples", [])), entry["key"], entry["label"]))
        db.execute("INSERT INTO dataset_metadata VALUES (?, '1')", (version,))


def migrate(db):
    migrate_v2(db)
    version = "annotation_definitions_v3"
    if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (version,)).fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (version,)).fetchone():
            return
        db.execute("ALTER TABLE evidence_annotations ADD COLUMN definition TEXT")
        db.execute("ALTER TABLE evidence_reviews ADD COLUMN taxonomy TEXT")
        db.execute("ALTER TABLE evidence_reviews ADD COLUMN judgments TEXT")
        db.execute("""CREATE TABLE evidence_inspections (
            person TEXT NOT NULL, change_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
            provenance TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(person,change_id)
        )""")
        db.execute("INSERT INTO dataset_metadata VALUES (?, '1')", (version,))


def definition_fingerprint(entry):
    """Treat presentation and whitespace as cosmetic; require review for changed meaning."""
    description = " ".join(entry["description"].split())
    # Without a written definition the name itself supplies the meaning.
    meaning = description or " ".join(entry["label"].casefold().split())
    examples = [
        sorted({" ".join(value.split()) for value in entry[field] if value.strip()})
        for field in ("aliases", "positive_examples", "negative_examples")
    ]
    return opaque("category-definition-v1", meaning, *examples)


def taxonomy_fingerprint(registry):
    return opaque("taxonomy-v1", {
        key: (definition_fingerprint(entry), entry["archived"], entry["merged_into"])
        for key, entry in registry.items()
    })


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
    with db:
        db.execute("BEGIN IMMEDIATE")
        return _save_category(db, label, key=key, **fields)


def _save_category(db, label, *, key=None, **fields):
    editable = {"description", "category_group", "aliases", "positive_examples", "negative_examples", "archived"}
    if fields.keys() - editable:
        raise ValueError("Invalid editable category fields.")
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


ACTION_KEYS = {
    "evidence_annotations": ("change_id", "target_id", "category_key"),
    "evidence_reviews": ("change_id", "target_id"),
    "evidence_inspections": ("change_id",),
}


def _state_where(table):
    return " AND ".join(f"{key}=?" for key in ("person", *ACTION_KEYS[table]))


def _state_row(db, table, person, keys):
    return db.execute(f"SELECT * FROM {table} WHERE {_state_where(table)}", (person, *keys)).fetchone()


class ReviewConflict(ValueError):
    """A submitted review was based on a snapshot that is no longer current."""


def review_revision(decisions, review):
    return opaque(
        sorted(tuple(item[field] for field in DECISION_FIELDS) for item in decisions),
        tuple(review[field] for field in REVIEW_FIELDS) if review else None,
    )


def _restore_shape(table, row):
    fields = {"evidence_annotations": DECISION_FIELDS, "evidence_reviews": REVIEW_FIELDS,
              "evidence_inspections": INSPECTION_FIELDS}[table]
    return tuple(row) + (None,) * (len(fields) + 1 - len(row))


def remember(db, person, changes):
    if changes:
        db.execute("INSERT INTO annotation_actions (person,created_at,changes) VALUES (?,?,?)",
                   (person, now(), canonical(changes)))


def undo_review(db, person, *, selection=None, population=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        events = db.execute("""SELECT id,changes FROM annotation_actions WHERE person=? AND undone=0
                               ORDER BY id DESC""", (person,))
        for event_id, payload in events:
            changes = json.loads(payload)
            in_changes = selection is None or all(keys[0] in selection for _, keys, _, _ in changes)
            in_targets = population is None or all(
                len(keys) == 1 or keys[1] in population.get(keys[0], ()) for _, keys, _, _ in changes
            )
            if in_changes and in_targets:
                break
        else:
            return None
        for table, keys, _, after in changes:
            if _state_row(db, table, person, keys) != _restore_shape(table, after):
                raise ReviewConflict("This decision has changed since the action was recorded.")
        for table, keys, before, _ in reversed(changes):
            db.execute(f"DELETE FROM {table} WHERE {_state_where(table)}", (person, *keys))
            if before:
                before = _restore_shape(table, before)
                db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in before)})", before)
        db.execute("UPDATE annotation_actions SET undone=1 WHERE id=?", (event_id,))
        keys = changes[0][1]
        return keys[:2] if len(keys) >= 2 else [keys[0], keys[0]]


def annotation_at(db, person, change_id, target, category, decision, provenance, *,
                  note=None, location=None, position=None):
    if decision not in DECISIONS or (position is not None and position not in POSITION_VALUES):
        raise ValueError("Choose a valid relevance decision and position.")
    table, keys = "evidence_annotations", (change_id, target.id, category)
    prior = _state_row(db, table, person, keys)
    entry = next((entry for entry in categories(db) if entry["key"] == category), None)
    if not entry or (entry["archived"] and not prior):
        raise ValueError("Select an active category.")
    metadata = dict(zip(("person", *DECISION_FIELDS), prior or ()))
    row = (person, *keys, decision, now(), note if note is not None else metadata.get("note", ""),
           location if location is not None else metadata.get("location", ""), target.fingerprint, provenance,
           position if position is not None else metadata.get("position", ""), 1, definition_fingerprint(entry))
    db.execute("""INSERT INTO evidence_annotations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(person,change_id,target_id,category_key) DO UPDATE SET
        decision=excluded.decision, updated_at=excluded.updated_at, note=excluded.note,
        location=excluded.location, fingerprint=excluded.fingerprint, provenance=excluded.provenance,
        position=excluded.position, relevance_reviewed=excluded.relevance_reviewed, definition=excluded.definition""", row)
    return table, keys, prior, row


def review_at(db, person, change_id, target, status, provenance, *, taxonomy=None, judgments=None):
    if status not in REVIEW_STATES:
        raise ValueError("Choose a valid evidence review status.")
    table, keys = "evidence_reviews", (change_id, target.id)
    prior = _state_row(db, table, person, keys)
    row = (person, *keys, status, target.fingerprint, provenance, now(), 1, taxonomy, judgments)
    db.execute("""INSERT INTO evidence_reviews VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(person,change_id,target_id) DO UPDATE SET status=excluded.status,
        fingerprint=excluded.fingerprint,provenance=excluded.provenance,updated_at=excluded.updated_at,
        relevance_reviewed=excluded.relevance_reviewed, taxonomy=excluded.taxonomy, judgments=excluded.judgments""", row)
    return table, keys, prior, row


def save_review_action(db, person, change_id, target_id, categories=(), *, decision="confirmed",
                       note=None, location=None, position=None, status=None, expected=None, new_category="",
                       exhaustive=None, expected_definitions=None, change_version=None,
                       expected_revision=None, request_id=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        receipt = None
        if request_id is not None:
            if not re.fullmatch(r"[a-f0-9-]{36}", request_id):
                raise ValueError("Invalid review request ID.")
            receipt = "review-request:" + opaque(person, change_id, target_id, request_id)
            if db.execute("SELECT 1 FROM dataset_metadata WHERE key=?", (receipt,)).fetchone():
                return
        check_change_version(db, change_id, change_version)
        target = target_for(db, change_id, target_id)
        if expected is not None and expected != target.fingerprint:
            raise ReviewConflict("Source evidence changed. Reload it before saving.")
        if expected_revision is not None:
            decisions = [item for item in get_annotations(db, person, change_id) if item["target_id"] == target_id]
            review = change_reviews(db, person, change_id).get(target_id)
            if expected_revision != review_revision(decisions, review):
                raise ReviewConflict("A review decision changed in another tab. Reload before saving.")
        if expected_definitions is not None:
            if not isinstance(expected_definitions, dict):
                raise ValueError("Invalid category definition fingerprints.")
            registry = category_registry(db)
            if any(key not in registry or expected_definitions.get(key) != definition_fingerprint(registry[key])
                   for key in categories):
                raise ReviewConflict("A category definition changed. Reload it before saving.")
        if new_category.strip():
            if exhaustive:
                raise ValueError("Create categories outside an exhaustive evaluation review.")
            categories = [*categories, _save_category(db, new_category)]
        provenance = human_provenance(db)
        changes = [
            annotation_at(db, person, change_id, target, key, decision, provenance,
                          note=note, location=location, position=position)
            for key in dict.fromkeys(categories)
        ]
        if exhaustive:
            registry = category_registry(db)
            if taxonomy_fingerprint(registry) != exhaustive:
                raise ValueError("The evaluation taxonomy changed. Reload the review plan.")
            decisions = [item for item in annotations_for_change(db, person, change_id, registry)
                         if item["target_id"] == target_id]
            unknown = any(item["decision"] == "unreviewed"
                          and not registry.get(item["category_key"], {}).get("archived", True) for item in decisions)
            if review_summary(target, decisions, None)[1] or unknown:
                raise ValueError("Resolve stale, conflicting, or explicitly unreviewed judgments first.")
            changes.append(review_at(db, person, change_id, target, "complete", provenance,
                                     taxonomy=exhaustive, judgments=judgment_fingerprint(decisions)))
        elif status:
            changes.append(review_at(db, person, change_id, target, status, provenance))
        remember(db, person, changes)
        if receipt:
            db.execute("INSERT INTO dataset_metadata VALUES (?,?)", (receipt, now()))


def set_annotation(db, person, change_id, target_id, category, decision, *, note=None, location=None, position=None):
    save_review_action(db, person, change_id, target_id, [category], decision=decision,
                       note=note, location=location, position=position)


def set_review(db, person, change_id, target_id, status):
    save_review_action(db, person, change_id, target_id, status=status)


def mark_irrelevant(db, person, change_id, target_id):
    set_review(db, person, change_id, target_id, "irrelevant")


def category_registry(db):
    return {entry["key"]: entry for entry in categories(db)}


def get_annotations(db, person, change_id):
    yield from annotations_for_change(db, person, change_id, category_registry(db))


def annotations_for_change(db, person, change_id, registry):
    for row in db.execute(f"""SELECT {','.join(DECISION_FIELDS)} FROM evidence_annotations
                             WHERE person=? AND change_id=? ORDER BY target_id,category_key""",
                          (person, change_id)):
        decision = dict(zip(DECISION_FIELDS, row))
        yield describe_decision(decision, registry)


def annotations_by_target(db, person, registry, *, targets=None):
    results = {}
    for row in db.execute(f"SELECT {','.join(DECISION_FIELDS)} FROM evidence_annotations WHERE person=?", (person,)):
        if targets is None or row[1] in targets:
            results.setdefault(row[1], []).append(describe_decision(dict(zip(DECISION_FIELDS, row)), registry))
    return results


def describe_decision(decision, registry):
    key = decision["category_key"]
    canonical_key = canonical_category(registry, key)
    entry, destination = registry.get(key), registry.get(canonical_key)
    fingerprint = decision["definition"]
    return {**decision, "effective_category": canonical_key,
            "label": entry["label"] if entry else key,
            "definition_stale": not entry or fingerprint != definition_fingerprint(entry),
            "redirect_stale": key != canonical_key and (
                not destination or fingerprint != definition_fingerprint(destination))}


def source_decisions(fingerprint, decisions):
    return [item for item in decisions
            if item["fingerprint"] == fingerprint and item.get("relevance_reviewed", 0)
            and not item.get("definition_stale") and item["decision"] != "unreviewed"]


def decision_conflicts(fingerprint, decisions):
    labels = {}
    for item in decisions:
        if item["fingerprint"] == fingerprint and item["decision"] != "unreviewed":
            labels.setdefault(item["effective_category"], set()).add(item["decision"])
    return {key for key, values in labels.items() if len(values) > 1}


def current_decisions(target, decisions):
    return usable_decisions(target.fingerprint, decisions)


def usable_decisions(fingerprint, decisions):
    conflicts = decision_conflicts(fingerprint, decisions)
    return [item for item in source_decisions(fingerprint, decisions)
            if not item.get("redirect_stale") and item["effective_category"] not in conflicts]


def judgment_fingerprint(decisions):
    return opaque("exhaustive-judgments-v1", sorted(
        (item["category_key"], item["decision"], item["definition"], item["fingerprint"]) for item in decisions
    ))


def exhaustive_current(fingerprint, decisions, review, taxonomy):
    return bool(review and review["status"] == "complete" and review["fingerprint"] == fingerprint
                and review.get("taxonomy") == taxonomy and review.get("judgments") == judgment_fingerprint(decisions))


def needs_review(fingerprint, decisions):
    return bool(decision_conflicts(fingerprint, decisions)) or any(
        (item["fingerprint"] != fingerprint or not item.get("relevance_reviewed", 0)
         or item.get("definition_stale") or item.get("redirect_stale"))
        and item["decision"] != "unreviewed" for item in decisions
    )


def review_summary(target, decisions, review):
    if not decisions and not review:
        return "unreviewed", False
    fingerprint = target.fingerprint
    current_review = review and review["fingerprint"] == fingerprint and (
        review.get("relevance_reviewed", 0) or review["status"] == "irrelevant"
    )
    reopened = current_review and review["status"] == "complete" and any(
        item["fingerprint"] == fingerprint and item["decision"] == "unreviewed"
        and parse_date(item["updated_at"]) > parse_date(review["updated_at"]) for item in decisions
    )
    stale = bool(review and not current_review) or needs_review(fingerprint, decisions)
    if current_review and review["status"] == "irrelevant":
        return "irrelevant", False
    if stale:
        return "partial", True
    if current_review and not reopened and review["status"] in {"complete", "irrelevant"}:
        return review["status"], False
    if current_review and review["status"] == "partial":
        return "partial", False
    return ("partial" if current_decisions(target, decisions) else "unreviewed"), False


def inspect_change(db, person, change_id, *, expected=None, change_version=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        check_change_version(db, change_id, change_version)
        target = target_for(db, change_id, change_id)
        if expected is not None and expected != target.fingerprint:
            raise ValueError("Source evidence changed. Reload it before recording inspection.")
        table, keys = "evidence_inspections", (change_id,)
        prior = _state_row(db, table, person, keys)
        row = (person, change_id, target.fingerprint, human_provenance(db), now())
        db.execute("""INSERT INTO evidence_inspections VALUES (?,?,?,?,?)
            ON CONFLICT(person,change_id) DO UPDATE SET fingerprint=excluded.fingerprint,
            provenance=excluded.provenance,updated_at=excluded.updated_at""", row)
        remember(db, person, [(table, keys, prior, row)])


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
        ("inspection", "evidence_inspections", INSPECTION_FIELDS),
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
    item = {**item, "relevance_reviewed": item.get("relevance_reviewed", 0)}
    if item["relevance_reviewed"] not in (0, 1):
        raise ValueError("Invalid relevance review marker.")
    references = ("change_id", "fingerprint") if kind == "inspection" else ("change_id", "target_id", "fingerprint")
    for field in references:
        value = item[field]
        if field == "fingerprint" and value is None:
            continue
        if not isinstance(value, str) or not DIGEST.fullmatch(value):
            raise ValueError("Invalid annotation evidence reference.")
    if not isinstance(item["provenance"], str) or not re.fullmatch(r"human:(?:[0-9a-f]{32}|legacy)", item["provenance"]):
        raise ValueError("Invalid annotation provenance.")
    updated = parse_date(item["updated_at"])
    if kind == "annotation":
        item = {**item, "position": item.get("position", ""), "definition": item.get("definition")}
        if item["definition"] is not None and not (
            isinstance(item["definition"], str) and DIGEST.fullmatch(item["definition"])
        ):
            raise ValueError("Invalid annotation definition fingerprint.")
        table, fields = "evidence_annotations", DECISION_FIELDS
        if (item["decision"] not in DECISIONS or item["position"] not in POSITION_VALUES
                or not all(isinstance(item[field], str) for field in ("note", "location"))
                or not db.execute("SELECT 1 FROM evidence_categories WHERE key=?", (item["category_key"],)).fetchone()):
            raise ValueError("Invalid category decision.")
        key_fields = fields[:3]
    elif kind == "inspection":
        table, fields, key_fields = "evidence_inspections", INSPECTION_FIELDS, INSPECTION_FIELDS[:1]
    else:
        item = {**item, "taxonomy": item.get("taxonomy"), "judgments": item.get("judgments")}
        if any(value is not None and not (isinstance(value, str) and DIGEST.fullmatch(value))
               for value in (item["taxonomy"], item["judgments"])):
            raise ValueError("Invalid exhaustive review fingerprints.")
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
