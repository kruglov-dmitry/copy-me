"""Read and write versioned, local dataset bundles."""

from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from . import annotation_store
from .records import all_changes, canonical, opaque, save_change


VERSION = 1
RECORDS = "records.jsonl.gz"
KINDS = {
    "evidence": {"change", "identity"},
    "observations": {"observation"},
    "annotations": {"category", "annotation", "review", "inspection"},
}
OPAQUE_ID = re.compile(r"[0-9a-f]{64}")


def person_id(db, person):
    with db:
        db.execute("INSERT OR IGNORE INTO dataset_metadata VALUES ('instance_id',?)", (uuid4().hex,))
    instance = db.execute("SELECT value FROM dataset_metadata WHERE key='instance_id'").fetchone()[0]
    return opaque("person", instance, person)


def anonymous_reference(reference):
    return {key: reference.get(key) for key in ("pr", "comment", "repository_id", "provider")}


def observation_records(db, person, token, include_metadata):
    rows = db.execute(
        """SELECT o.id,o.payload FROM observations o WHERE o.person=? AND
           (o.provenance='local' OR NOT EXISTS (
               SELECT 1 FROM observations l WHERE l.person=o.person AND l.id=o.id AND l.provenance='local'
           )) ORDER BY o.id""", (person,)
    )
    for identifier, payload in rows:
        item = json.loads(payload)
        clean = item["portable"]
        result = {
            "id": identifier, "person": token, "origin": item["origin"],
            "text": clean["text"], "rationale": clean["rationale"],
            "evidence": [anonymous_reference(ref) for ref in item["evidence"]],
        }
        if include_metadata:
            result["source_metadata"] = [
                {key: ref[key] for key in ("pr", "comment", "url", "comment_url", "repository", "host")
                 if key in ref}
                for ref in item["evidence"]
            ]
        yield {"kind": "observation", "data": result}


def write_export(db, destination, mode, person=None, identities=(), include_metadata=False):
    if mode not in KINDS:
        raise ValueError("Unsupported dataset mode.")
    if destination.exists():
        raise ValueError(f"Export destination already exists: {destination}")
    if mode in {"observations", "annotations"} and not person:
        raise ValueError(f"An {mode} export requires --person.")
    token = person_id(db, person) if person else None
    if mode == "evidence":
        def evidence():
            yield from ({"kind": "change", "data": record} for record in all_changes(db))
            for kind, host, value in sorted(identities):
                yield {"kind": "identity", "data": {"person": token, "kind": kind, "host": host, "value": value}}
        records = evidence()
    elif mode == "observations":
        records = observation_records(db, person, token, include_metadata)
    else:
        with db:
            db.execute("BEGIN")
            records = list(annotation_store.bundle_records(db, person, token))

    destination.parent.mkdir(parents=True, exist_ok=True)
    stats = Counter()
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        with (staging / RECORDS).open("wb") as stream, gzip.GzipFile(
            filename="", fileobj=stream, mode="wb", mtime=0,
        ) as compressed:
            for record in records:
                line = (canonical(record) + "\n").encode()
                compressed.write(line)
                digest.update(line)
                stats[record["kind"]] += 1
        manifest = {
            "format": "copy-me", "version": VERSION, "mode": mode, "records": RECORDS,
            "person": token, "counts": dict(stats), "sha256_jsonl": digest.hexdigest(),
            "source_metadata": mode in {"evidence", "annotations"} or include_metadata,
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(destination)
    return manifest


def read_manifest(bundle):
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("format") != "copy-me" or manifest.get("version") != VERSION
            or manifest.get("records") != RECORDS or manifest.get("mode") not in KINDS):
        raise ValueError("Unsupported dataset manifest.")
    return manifest


def read_records(bundle, manifest):
    digest = hashlib.sha256()
    stats = Counter()
    with gzip.open(bundle / RECORDS, "rb") as stream:
        for line in stream:
            digest.update(line)
            record = json.loads(line)
            kind = record["kind"]
            if kind not in KINDS[manifest["mode"]] or not isinstance(record["data"], dict):
                raise ValueError(f"Invalid record type in dataset: {kind}")
            stats[kind] += 1
            yield kind, record["data"]
    if digest.hexdigest() != manifest.get("sha256_jsonl") or dict(stats) != manifest.get("counts"):
        raise ValueError("Dataset checksum or record counts differ from the manifest.")


def import_record(db, kind, item, person, source_person):
    if kind == "category":
        return annotation_store.import_category(db, item)
    if kind == "change":
        if (not OPAQUE_ID.fullmatch(item["repository_id"])
                or item["id"] != opaque("change", item["repository_id"], item["number"])
                or item["number"] != item["payload"]["pull"]["number"]
                or item["provider"] not in {"github", "gitlab"}):
            raise ValueError("Invalid change identity or provenance.")
        return save_change(db, item, imported=True)
    if not person or not source_person or item["person"] != source_person:
        raise ValueError("Map the dataset's person to a local person with --person.")
    if kind in {"annotation", "review", "inspection"}:
        return annotation_store.import_decision(db, kind, item, person)
    if kind == "identity":
        if item["kind"] not in {"email", "github", "gitlab"}:
            raise ValueError("Invalid identity kind.")
        inserted = db.execute(
            "INSERT OR IGNORE INTO person_identities VALUES (?,?,?,?)",
            (person, item["kind"], item["host"].casefold(), item["value"].casefold()),
        )
        return "new" if inserted.rowcount else "unchanged"

    if (not OPAQUE_ID.fullmatch(item["id"]) or item["origin"] not in {"explicit", "inferred"}
            or any(not isinstance(item[field], str) or not item[field].strip() for field in ("text", "rationale"))
            or not item["evidence"]):
        raise ValueError("Invalid portable observation.")
    for ref in item["evidence"]:
        if (not OPAQUE_ID.fullmatch(ref["pr"])
                or (ref.get("comment") is not None and not OPAQUE_ID.fullmatch(ref["comment"]))
                or not OPAQUE_ID.fullmatch(ref["repository_id"])):
            raise ValueError("Invalid anonymous evidence reference.")
    metadata = {(ref["pr"], ref.get("comment")): ref for ref in item.get("source_metadata", [])}
    evidence = [
        {**metadata.get((ref["pr"], ref.get("comment")), {}), **anonymous_reference(ref)}
        for ref in item["evidence"]
    ]
    clean = {key: item[key] for key in ("text", "rationale")}
    value = {"origin": item["origin"], **clean, "portable": clean, "evidence": evidence}
    old = db.execute("SELECT provenance,payload FROM observations WHERE person=? AND id=? AND provenance='imported'",
                     (person, item["id"])).fetchone()
    if old:
        previous = json.loads(old[1])
        same = (previous["portable"] == value["portable"] and previous["origin"] == value["origin"]
                and [anonymous_reference(r) for r in previous["evidence"]] == item["evidence"])
        if not same:
            return "conflicting"
        if previous == value or not item.get("source_metadata"):
            return "unchanged"
        for previous_ref, incoming in zip(previous["evidence"], value["evidence"]):
            if any(key in previous_ref and previous_ref[key] != val for key, val in incoming.items()):
                return "conflicting"
            incoming.update(previous_ref)
        db.execute("UPDATE observations SET payload=? WHERE person=? AND id=? AND provenance='imported'",
                   (canonical(value), person, item["id"]))
        return "updated"
    db.execute("INSERT INTO observations VALUES (?,?,NULL,'imported',?)",
               (person, item["id"], canonical(value)))
    return "new"


def import_bundle(db, bundle, person=None):
    manifest = read_manifest(bundle)
    if manifest["mode"] == "annotations" and not person:
        raise ValueError("Map the dataset's person to a local person with --person.")
    counts = dict.fromkeys(("new", "updated", "unchanged", "conflicting"), 0)
    with db:
        for kind, item in read_records(bundle, manifest):
            counts[import_record(db, kind, item, person, manifest.get("person"))] += 1
        if manifest["mode"] == "annotations":
            annotation_store.validate_registry(db)
    return counts
