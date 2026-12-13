"""Incremental, offline embeddings and retrieval-based multi-label ranking."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import sys
from time import monotonic

from . import annotation_store as store
from .records import canonical, opaque


INPUT_VERSION = "evidence-v1"
RANKING_VERSION = "cosine-retrieval-v1"
WINDOW = 192
MAX_WINDOWS = 8
BATCH = 16
LOCAL_PROVIDERS = {"CPUExecutionProvider", "CoreMLExecutionProvider", "CUDAExecutionProvider",
                   "DmlExecutionProvider", "ROCMExecutionProvider", "OpenVINOExecutionProvider",
                   "TensorrtExecutionProvider"}


def numpy():
    try:
        import numpy as np
    except ImportError as error:
        raise ValueError("Install the optional copy-me semantic dependencies first.") from error
    return np


class Encoder:
    """A local BERT-style ONNX feature extractor with explicit pooling."""

    def __init__(self, path, *, pooling="cls", provider="CPUExecutionProvider", threads=4):
        self.path = Path(path)
        self.pooling = pooling
        self.provider = provider
        self.threads = threads
        if pooling not in {"cls", "mean"}:
            raise ValueError("Semantic pooling must be cls or mean.")
        if provider not in LOCAL_PROVIDERS:
            raise ValueError("Select a local ONNX execution provider.")

    @cached_property
    def model(self):
        identities = []
        for name in ("model.onnx", "tokenizer.json"):
            digest = sha256()
            with (self.path / name).open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            identities.append(digest.hexdigest())
        return f"onnx-bert:{opaque(*identities, self.pooling)}"

    @cached_property
    def backend(self):
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as error:
            raise ValueError("Install the optional copy-me semantic dependencies first.") from error
        ort.disable_telemetry_events()
        if self.provider not in ort.get_available_providers():
            raise ValueError(f"ONNX provider {self.provider!r} is unavailable in this installation.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        providers = list(dict.fromkeys((self.provider, "CPUExecutionProvider")))
        session = ort.InferenceSession(str(self.path / "model.onnx"), sess_options=options, providers=providers)
        tokenizer = Tokenizer.from_file(str(self.path / "tokenizer.json"))
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return session, tokenizer

    def encode(self, texts):
        np = numpy()
        session, tokenizer = self.backend
        windows, omitted = [], [0] * len(texts)
        for owner, encoded in enumerate(tokenizer.encode_batch(texts, add_special_tokens=False)):
            ids = encoded.ids
            width = WINDOW - 2
            chunks = [ids[start:start + width] for start in range(0, len(ids), width)] or [[]]
            if len(chunks) > MAX_WINDOWS:
                selected = {i * (len(chunks) - 1) // (MAX_WINDOWS - 1) for i in range(MAX_WINDOWS)}
                omitted[owner] = sum(len(chunk) for i, chunk in enumerate(chunks) if i not in selected)
                chunks = [chunk for i, chunk in enumerate(chunks) if i in selected]
            cls_id = tokenizer.token_to_id("[CLS]")
            sep_id = tokenizer.token_to_id("[SEP]")
            if cls_id is None or sep_id is None:
                raise ValueError("This baseline requires a BERT tokenizer with [CLS] and [SEP] tokens.")
            windows.extend((owner, [cls_id, *chunk, sep_id]) for chunk in chunks)
        windows.sort(key=lambda item: len(item[1]))
        pooled = [None] * len(texts)
        input_names = {item.name for item in session.get_inputs()}
        for start in range(0, len(windows), BATCH):
            group = windows[start:start + BATCH]
            width = max(len(ids) for _, ids in group)
            padded = np.full((len(group), width), tokenizer.token_to_id("[PAD]") or 0, dtype=np.int64)
            mask = np.zeros_like(padded)
            for i, (_, ids) in enumerate(group):
                padded[i, :len(ids)] = ids
                mask[i, :len(ids)] = 1
            feeds = {"input_ids": padded, "attention_mask": mask, "token_type_ids": np.zeros_like(padded)}
            embeddings = session.run(None, {key: feeds[key] for key in input_names})[0]
            if embeddings.ndim == 3:
                embeddings = (embeddings[:, 0] if self.pooling == "cls" else
                              (embeddings * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1)[:, None])
            for (owner, _), embedding in zip(group, normalize(np, embeddings)):
                pooled[owner] = embedding if pooled[owner] is None else pooled[owner] + embedding
        return list(zip(normalize(np, np.stack(pooled)), omitted))


def normalize(np, values):
    return values.astype(np.float32) / np.maximum(np.linalg.norm(values, axis=-1, keepdims=True), 1e-12)


def encoder_for(config, directory):
    options = config.get("semantic", {})
    if not isinstance(options, dict):
        raise ValueError("Set semantic to a mapping.")
    location = Path(options.get("model_path", ".copy-me-models/bge-small-en-v1.5")).expanduser()
    threads = int(options.get("threads", 4))
    if threads < 1:
        raise ValueError("semantic.threads must be positive.")
    return Encoder(directory / location, pooling=options.get("pooling", "cls"),
                   provider=options.get("provider", "CPUExecutionProvider"),
                   threads=threads)


@dataclass(frozen=True)
class Input:
    target_id: str
    change_id: str | None
    kind: str
    text: str
    source_hash: str | None = None
    change_hash: str | None = None

    @cached_property
    def content_hash(self):
        return sha256(self.text.encode()).hexdigest()


def evidence_text(target):
    source = target.source
    if target.kind == "change":
        pull = source["pull"]
        pieces = (pull.get("title"), pull.get("body"))
    elif target.kind == "file":
        if not (source.get("patch") or "").strip():
            return ""
        pieces = (source.get("filename"), source["patch"])
    elif target.kind == "thread":
        pieces = [record["body"] for _, record in source if (record.get("body") or "").strip()]
    else:
        if not (source.get("body") or "").strip():
            return ""
        pieces = (source.get("path"), source["body"])
    return "\n\n".join(piece.strip() for piece in pieces if piece and piece.strip())


def category_inputs(category):
    base = "\n".join(filter(None, (category["label"], category["description"], *category["aliases"],
                                     *category["positive_examples"])))
    yield Input("category:" + category["key"], None, "category", base)
    if category["negative_examples"]:
        yield Input("negative:" + category["key"], None, "negative", "\n".join(category["negative_examples"]))


def report(message):
    print(message, file=sys.stderr, flush=True)


def save_inputs(db, encoder, items, previous):
    pending, updates = [], []
    for item in items:
        cached = previous.get(item.target_id)
        if cached and cached[0] == item.content_hash:
            if cached[1:] != (item.source_hash, item.change_hash):
                updates.append((item.source_hash, item.change_hash, encoder.model, INPUT_VERSION, item.target_id))
        else:
            pending.append(item)
    rows = []
    if pending:
        for item, (vector, omitted) in zip(pending, encoder.encode([item.text for item in pending])):
            rows.append((encoder.model, INPUT_VERSION, item.target_id, item.change_id, item.kind,
                         item.content_hash, item.source_hash, item.change_hash, omitted, vector.astype("<f4").tobytes()))
    if rows or updates:
        with db:
            db.executemany("""INSERT INTO semantic_embeddings VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(model,input_version,target_id) DO UPDATE SET
                content_hash=excluded.content_hash,source_hash=excluded.source_hash,
                change_hash=excluded.change_hash,omitted_tokens=excluded.omitted_tokens,vector=excluded.vector""", rows)
            db.executemany("""UPDATE semantic_embeddings SET source_hash=?,change_hash=?
                WHERE model=? AND input_version=? AND target_id=?""", updates)
    return len(pending), len(items) - len(pending), sum(row[-2] for row in rows)


def index(db, encoder, *, limit=None, batch_size=BATCH, progress=report):
    started = monotonic()
    stats = Counter()
    suffix = " LIMIT ?" if limit is not None else ""
    total = db.execute("SELECT COUNT(*) FROM changes").fetchone()[0]
    total = min(limit, total) if limit is not None else total
    progress(f"Indexing {total} changes")
    # Read pages independently so batch commits remain visible to other SQLite connections.
    last = ""
    items, previous = [], {}
    scanned = 0

    def flush():
        added, cached, omitted = save_inputs(db, encoder, items, previous)
        stats.update(embedded=added, reused=cached, omitted_tokens=omitted)
        items.clear()
        previous.clear()

    last_report = started
    while scanned < total:
        changes = db.execute("SELECT id,payload FROM changes WHERE id>? ORDER BY id LIMIT ?",
                             (last, min(32, total - scanned))).fetchall()
        if not changes:
            break
        for change_id, raw in changes:
            change_hash = sha256(raw.encode()).hexdigest()
            cached = {row[0]: row[1:] for row in db.execute("""SELECT target_id,content_hash,source_hash,change_hash
                FROM semantic_embeddings WHERE model=? AND input_version=? AND change_id=?""",
                (encoder.model, INPUT_VERSION, change_id))}
            for target in store.evidence_targets(change_id, json.loads(raw)):
                text = evidence_text(target)
                if text:
                    items.append(Input(target.id, change_id, target.kind, text, target.fingerprint, change_hash))
                    if target.id in cached:
                        previous[target.id] = cached[target.id]
                    if len(items) >= batch_size:
                        flush()
                if monotonic() - last_report >= 5:
                    progress(f"{scanned}/{total} changes · {stats['embedded']} embedded · {stats['reused']} reused")
                    last_report = monotonic()
            last = change_id
            scanned += 1
    flush()
    stats["changes"] = scanned
    stats["seconds"] = round(monotonic() - started, 2)
    progress(f"Indexed {scanned} changes · {stats['embedded']} embedded · {stats['reused']} reused")
    return dict(stats)


def vector(np, blob):
    return np.frombuffer(blob, dtype="<f4")


def current_evidence_rows(db, model, *, with_vector=False):
    parameters = model, INPUT_VERSION
    hashes = {
        key: sha256(raw.encode()).hexdigest() for key, raw in db.execute("""
            SELECT c.id,c.payload FROM changes c WHERE EXISTS (
                SELECT 1 FROM semantic_embeddings e WHERE e.model=? AND e.input_version=? AND e.change_id=c.id
            )""", parameters)
    }
    columns = "target_id,change_id,kind,source_hash,change_hash,omitted_tokens"
    if with_vector:
        columns += ",vector"
    for row in db.execute(f"""SELECT {columns} FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id IS NOT NULL ORDER BY target_id""", parameters):
        if hashes.get(row[1]) == row[4]:
            yield row


def evidence_matrix(db, model, np):
    metadata, blobs = [], []
    for row in current_evidence_rows(db, model, with_vector=True):
        metadata.append(row[:-1])
        blobs.append(vector(np, row[-1]))
    return metadata, np.stack(blobs) if blobs else np.empty((0, 0), dtype=np.float32)


def category_vectors(db, encoder, registry, np):
    items = [item for entry in registry.values() if not entry["archived"] for item in category_inputs(entry)]
    previous = {row[0]: row[1:] for row in db.execute("""SELECT target_id,content_hash,source_hash,change_hash
        FROM semantic_embeddings WHERE model=? AND input_version=? AND change_id IS NULL""",
        (encoder.model, INPUT_VERSION))}
    for start in range(0, len(items), BATCH):
        save_inputs(db, encoder, items[start:start + BATCH], previous)
    return {key: vector(np, blob) for key, blob in db.execute("""SELECT target_id,vector FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id IS NULL""", (encoder.model, INPUT_VERSION))}


def thresholds(config):
    options = config.get("semantic", {})
    result = {key: float(options.get(key, default)) for key, default in (
        ("display_threshold", 0.62), ("auto_threshold", 0.76), ("ambiguity_margin", 0.035),
    )}
    if not (0 <= result["display_threshold"] <= result["auto_threshold"] <= 1
            and 0 <= result["ambiguity_margin"] <= 1):
        raise ValueError("Require 0 ≤ display_threshold ≤ auto_threshold ≤ 1 and a margin from 0 to 1.")
    result["max_candidates"] = int(options.get("max_candidates", 5))
    if not 1 <= result["max_candidates"] <= 30:
        raise ValueError("semantic.max_candidates must be between 1 and 30.")
    return result


def examples_for(db, person, metadata, registry):
    locations = {row[0]: i for i, row in enumerate(metadata)}
    examples, decisions = defaultdict(list), defaultdict(set)
    for target, key, decision, fingerprint in db.execute("""SELECT target_id,category_key,decision,fingerprint
        FROM evidence_annotations WHERE person=? AND decision IN ('confirmed','rejected')""", (person,)):
        category = store.canonical_category(registry, key)
        decisions[target].add(category)
        index = locations.get(target)
        if index is not None and fingerprint == metadata[index][3]:
            examples[category, decision].append(index)
    return examples, decisions


def best_example(np, batch, vectors, examples, groups, rows):
    """Retrieve the closest example from a different change for each batch row."""
    if not examples:
        return np.full(len(rows), -1.0, dtype=np.float32), np.full(len(rows), -1, dtype=int)
    best = np.full(len(rows), -1.0, dtype=np.float32)
    indices = np.full(len(rows), -1, dtype=int)
    for start in range(0, len(examples), 512):
        candidates = np.asarray(examples[start:start + 512])
        scores = batch @ vectors[candidates].T
        scores[groups[rows, None] == groups[candidates][None, :]] = -1
        columns = scores.argmax(axis=1)
        scores = scores[np.arange(len(rows)), columns]
        improved = scores > best
        best[improved] = scores[improved]
        indices[improved] = candidates[columns[improved]]
    return best, indices


def classify(db, person, encoder, settings, *, progress=report):
    np = numpy()
    started = monotonic()
    metadata, vectors = evidence_matrix(db, encoder.model, np)
    if not metadata:
        raise ValueError("No current evidence embeddings. Run semantic index first.")
    registry = {entry["key"]: entry for entry in store.categories(db)}
    prototypes = category_vectors(db, encoder, registry, np)
    keys = [key for key, entry in registry.items() if not entry["archived"]]
    anchors = np.stack([prototypes["category:" + key] for key in keys]) if keys else None
    category_hashes = {key: category_signature(registry[key]) for key in keys}
    examples, decisions = examples_for(db, person, metadata, registry)
    groups = np.asarray([row[1] for row in metadata])
    irrelevant = set(db.execute(
        "SELECT target_id,fingerprint FROM evidence_reviews WHERE person=? AND status='irrelevant'", (person,),
    ))
    rows, counts = [], Counter()
    last_report = started
    for start in range(0, len(metadata), 128):
        stop = min(start + 128, len(metadata))
        batch = vectors[start:stop]
        base = batch @ anchors.T if keys else np.empty((len(batch), 0))
        scores = base.copy()
        signals = {}
        counterexamples = {}
        for j, key in enumerate(keys):
            for decision, weight in (("confirmed", 0.20), ("rejected", -0.25)):
                sample = examples[key, decision]
                if sample:
                    similarity, closest = best_example(np, batch, vectors, sample, groups, np.arange(start, stop))
                    scores[:, j] += weight * np.clip((similarity - 0.60) / 0.40, 0, 1)
                    signals[j, decision] = similarity, closest
            negative = prototypes.get("negative:" + key)
            if negative is not None:
                cosine = batch @ negative
                penalty = np.maximum(0, cosine - base[:, j])
                scores[:, j] -= 0.20 * penalty
                counterexamples[j] = cosine, penalty
        np.clip(scores, -1, 1, out=scores)
        for i, (target, change, _, fingerprint, _, _) in enumerate(metadata[start:stop]):
            if (target, fingerprint) in irrelevant:
                counts["irrelevant"] += 1
                continue
            ranked = np.argsort(-scores[i], kind="stable")
            candidates = []
            for j in ranked:
                key = keys[j]
                if key in decisions[target]:
                    continue
                score = float(scores[i, j])
                if len(candidates) >= settings["max_candidates"] or (candidates and score < settings["display_threshold"]):
                    break
                item = {"category": key, "category_hash": category_hashes[key], "score": round(score, 5),
                        "cosine": round(float(base[i, j]), 5), "machine": score >= settings["auto_threshold"]}
                if j in counterexamples and counterexamples[j][1][i] > 0:
                    item["counterexample_cosine"] = round(float(counterexamples[j][0][i]), 5)
                for decision in ("confirmed", "rejected"):
                    if (j, decision) in signals:
                        similarities, closest = signals[j, decision]
                        if closest[i] != -1 and similarities[i] > 0.60:
                            example = metadata[closest[i]]
                            item[decision] = {"target": example[0], "change": example[1],
                                              "cosine": round(float(similarities[i]), 5)}
                candidates.append(item)
            state = "uncategorized"
            if candidates and candidates[0]["score"] >= settings["display_threshold"]:
                if any(item["machine"] for item in candidates):
                    state = "auto"
                elif len(candidates) > 1 and candidates[0]["score"] - candidates[1]["score"] < settings["ambiguity_margin"]:
                    state = "ambiguous"
                else:
                    state = "suggested"
            counts[state] += 1
            rows.append((person, target, change, fingerprint, state, canonical(candidates)))
        if monotonic() - last_report >= 5:
            progress(f"Ranked {stop}/{len(metadata)} evidence items")
            last_report = monotonic()
    with db:
        db.execute("DELETE FROM semantic_predictions WHERE person=?", (person,))
        db.executemany("INSERT INTO semantic_predictions VALUES (?,?,?,?,?,?)", rows)
        db.execute("INSERT OR REPLACE INTO semantic_runs VALUES (?,?,?,?,?)",
                   (person, encoder.model, INPUT_VERSION, store.now(), canonical({**settings, "algorithm": RANKING_VERSION})))
    progress(f"Ranked {len(rows)} evidence items")
    return {"ranked": len(rows), **counts, "seconds": round(monotonic() - started, 2)}


def category_signature(category):
    return opaque([item.content_hash for item in category_inputs(category)])


def category_matches(db, encoder, key, *, limit=30):
    np = numpy()
    registry = {entry["key"]: entry for entry in store.categories(db) if entry["key"] == key and not entry["archived"]}
    if not registry:
        raise ValueError("Select an active category.")
    metadata, vectors = evidence_matrix(db, encoder.model, np)
    if not metadata:
        return []
    anchor = category_vectors(db, encoder, registry, np)["category:" + key]
    scores = vectors @ anchor
    return [match(metadata[i], scores[i]) for i in np.argsort(-scores, kind="stable")[:limit]]


def similar(db, model, target_id, *, limit=8):
    np = numpy()
    metadata, vectors = evidence_matrix(db, model, np)
    index = next((i for i, row in enumerate(metadata) if row[0] == target_id), None)
    if index is None:
        return []
    scores = vectors @ vectors[index]
    candidates = (i for i in np.argsort(-scores, kind="stable") if metadata[i][1] != metadata[index][1])
    return [match(metadata[i], scores[i]) for i in islice(candidates, limit)]


def match(row, score):
    target, change, kind, fingerprint, _, omitted = row
    return {"target": target, "change": change, "kind": kind, "fingerprint": fingerprint,
            "score": round(float(score), 5), "omitted_tokens": omitted}


def status(db, person, encoder):
    metadata = list(current_evidence_rows(db, encoder.model))
    counts = dict(db.execute("SELECT state,COUNT(*) FROM semantic_predictions WHERE person=? GROUP BY state", (person,)))
    return {"changes": db.execute("SELECT COUNT(*) FROM changes").fetchone()[0],
            "indexed_changes": len({row[1] for row in metadata}), "indexed_items": len(metadata),
            "sampled_items": sum(bool(row[-1]) for row in metadata),
            "omitted_tokens": sum(row[-1] for row in metadata), "latest_ranking": counts,
            "model": encoder.model, "input_version": INPUT_VERSION}
