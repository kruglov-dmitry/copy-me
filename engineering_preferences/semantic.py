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


BASELINE_VERSION = "evidence-v1"
INPUT_VERSION = "evidence-v2"
RANKING_VERSION = "cosine-retrieval-v3"
WINDOW = 192
MAX_WINDOWS = 8
BATCH = 16
INSTALL_EXTRA = "Install semantic support with uv tool install 'copy-me-ai[semantic]' or pip install 'copy-me-ai[semantic]'."
LOCAL_PROVIDERS = {"CPUExecutionProvider", "CoreMLExecutionProvider", "CUDAExecutionProvider",
                   "DmlExecutionProvider", "ROCMExecutionProvider", "OpenVINOExecutionProvider",
                   "TensorrtExecutionProvider"}


def numpy():
    try:
        import numpy as np
    except ImportError as error:
        raise ValueError(INSTALL_EXTRA) from error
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
            raise ValueError(INSTALL_EXTRA) from error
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


def evidence_text(target, version=INPUT_VERSION):
    source = target.source
    if target.kind == "change":
        pull = source["pull"]
        pieces = (pull.get("title"), pull.get("body"))
    elif target.kind == "file":
        if not (source.get("patch") or "").strip():
            return ""
        pieces = (source.get("filename"), source["patch"])
    elif target.kind == "hunk":
        if version == BASELINE_VERSION:
            return ""
        prefixes = {"addition": "+", "deletion": "-", "context": " ", "metadata": ""}
        pieces = (source["filename"], source["header"],
                  "\n".join(prefixes[kind] + line for _, _, kind, line in source["rows"]))
    elif target.kind == "thread":
        entries = [(group, record) for group, record in source if (record.get("body") or "").strip()]
        if version == BASELINE_VERSION:
            pieces = [record["body"] for _, record in entries]
        else:
            from .evidence_targets import account_name

            speakers = {}
            pieces = []
            for group, record in entries:
                author = account_name(record)
                speaker = speakers.setdefault(author, len(speakers) + 1) if author else None
                label = f"Participant {speaker}" if speaker else "Unknown participant"
                context = f" · {record['path']}" if record.get("path") else ""
                pieces.append(f"{label} · {group}{context}\n{record['body']}")
    else:
        if not (source.get("body") or "").strip():
            return ""
        pieces = (source.get("path"), source["body"])
    return "\n\n".join(piece.strip() for piece in pieces if piece and piece.strip())


def category_inputs(category, version=INPUT_VERSION):
    label = category["label"]
    pieces = (label, category["description"], *category["aliases"])
    if version == BASELINE_VERSION:
        yield Input("category:" + category["key"], None, "category",
                    "\n".join(filter(None, (*pieces, *category["positive_examples"]))))
        if category["negative_examples"]:
            yield Input("negative:" + category["key"], None, "negative", "\n".join(category["negative_examples"]))
        return
    yield Input("category:" + category["key"], None, "category", "\n".join(filter(None, pieces)))
    for kind, field in (("positive", "positive_examples"), ("negative", "negative_examples")):
        for i, example in enumerate(category[field]):
            if example.strip():
                yield Input(f"{kind}:{category['key']}:{i}", None, kind, example.strip())


def report(message):
    print(message, file=sys.stderr, flush=True)


def save_inputs(db, encoder, items, previous, version=INPUT_VERSION):
    pending, updates = [], []
    rows = []
    for item in items:
        cached = previous.get(item.target_id)
        if cached and cached[0] == item.content_hash:
            if cached[1:] != (item.source_hash, item.change_hash):
                updates.append((item.source_hash, item.change_hash, encoder.model, version, item.target_id))
        else:
            # The encoder and long-input policy are unchanged between v1 and v2.
            # Promote a vector only when the exact input text and model still match.
            reusable = None
            if not cached and item.change_id and version == INPUT_VERSION:
                reusable = db.execute("""SELECT omitted_tokens,vector FROM semantic_embeddings
                    WHERE model=? AND input_version=? AND target_id=? AND content_hash=?""",
                    (encoder.model, BASELINE_VERSION, item.target_id, item.content_hash)).fetchone()
            if reusable:
                rows.append((encoder.model, version, item.target_id, item.change_id, item.kind,
                             item.content_hash, item.source_hash, item.change_hash, *reusable))
            else:
                pending.append(item)
    promoted = len(rows)
    if pending:
        for item, (vector, omitted) in zip(pending, encoder.encode([item.text for item in pending])):
            rows.append((encoder.model, version, item.target_id, item.change_id, item.kind,
                         item.content_hash, item.source_hash, item.change_hash, omitted, vector.astype("<f4").tobytes()))
    if rows or updates:
        with db:
            db.executemany("""INSERT INTO semantic_embeddings VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(model,input_version,target_id) DO UPDATE SET
                content_hash=excluded.content_hash,source_hash=excluded.source_hash,
                change_hash=excluded.change_hash,omitted_tokens=excluded.omitted_tokens,vector=excluded.vector""", rows)
            db.executemany("""UPDATE semantic_embeddings SET source_hash=?,change_hash=?
                WHERE model=? AND input_version=? AND target_id=?""", updates)
    return len(pending), len(items) - len(pending), sum(row[-2] for row in rows[promoted:])


def index(db, encoder, *, limit=None, batch_size=BATCH, progress=report, version=INPUT_VERSION,
          selection=None, target_ids=None):
    started = monotonic()
    stats = Counter()
    total = db.execute("SELECT COUNT(*) FROM changes").fetchone()[0]
    if selection is not None:
        selection = sorted(set(selection))
        total = len(selection)
    total = min(limit, total) if limit is not None else total
    progress(f"Indexing {total} changes")
    # Read pages independently so batch commits remain visible to other SQLite connections.
    last = ""
    items, previous = [], {}
    scanned = 0

    def flush():
        added, cached, omitted = save_inputs(db, encoder, items, previous, version)
        stats.update(embedded=added, reused=cached, omitted_tokens=omitted)
        items.clear()
        previous.clear()

    last_report = started
    while scanned < total:
        if selection is not None:
            page = selection[scanned:min(scanned + 32, total)]
            changes = db.execute(f"SELECT id,payload FROM changes WHERE id IN ({','.join('?' for _ in page)}) ORDER BY id",
                                 page).fetchall()
        else:
            changes = db.execute("SELECT id,payload FROM changes WHERE id>? ORDER BY id LIMIT ?",
                                 (last, min(32, total - scanned))).fetchall()
        if not changes:
            break
        for change_id, raw in changes:
            change_hash = sha256(raw.encode()).hexdigest()
            cached = {row[0]: row[1:] for row in db.execute("""SELECT target_id,content_hash,source_hash,change_hash
                FROM semantic_embeddings WHERE model=? AND input_version=? AND change_id=?""",
                (encoder.model, version, change_id))}
            for target in store.evidence_targets(change_id, json.loads(raw)):
                if target_ids is not None and target.id not in target_ids:
                    continue
                text = evidence_text(target, version)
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


def current_evidence_rows(db, model, *, with_vector=False, version=INPUT_VERSION, selection=None):
    parameters = model, version
    hashes = {
        key: sha256(raw.encode()).hexdigest() for key, raw in db.execute("""
            SELECT c.id,c.payload FROM changes c WHERE EXISTS (
                SELECT 1 FROM semantic_embeddings e WHERE e.model=? AND e.input_version=? AND e.change_id=c.id
            )""", parameters)
        if selection is None or key in selection
    }
    columns = "target_id,change_id,kind,source_hash,change_hash,omitted_tokens"
    if with_vector:
        columns += ",vector"
    for row in db.execute(f"""SELECT {columns} FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id IS NOT NULL ORDER BY target_id""", parameters):
        if hashes.get(row[1]) == row[4]:
            yield row


def evidence_matrix(db, model, np, version=INPUT_VERSION, selection=None):
    metadata, blobs = [], []
    for row in current_evidence_rows(db, model, with_vector=True, version=version, selection=selection):
        metadata.append(row[:-1])
        blobs.append(vector(np, row[-1]))
    return metadata, np.stack(blobs) if blobs else np.empty((0, 0), dtype=np.float32)


def category_vectors(db, encoder, registry, np, version=INPUT_VERSION):
    items = [item for entry in registry.values() if not entry["archived"] for item in category_inputs(entry, version)]
    previous = {row[0]: row[1:] for row in db.execute("""SELECT target_id,content_hash,source_hash,change_hash
        FROM semantic_embeddings WHERE model=? AND input_version=? AND change_id IS NULL""",
        (encoder.model, version))}
    for start in range(0, len(items), BATCH):
        save_inputs(db, encoder, items[start:start + BATCH], previous, version)
    return {key: vector(np, blob) for key, blob in db.execute("""SELECT target_id,vector FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id IS NULL""", (encoder.model, version))}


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


def examples_for(db, person, metadata, registry, *, training_changes=None):
    locations = {row[0]: i for i, row in enumerate(metadata)}
    examples, decisions = defaultdict(list), defaultdict(set)
    reviews = {(target, fingerprint) for target, fingerprint in db.execute(
        "SELECT target_id,fingerprint FROM evidence_reviews WHERE person=? AND status='irrelevant'", (person,))}
    for target, rows in store.annotations_by_target(db, person, registry, targets=locations).items():
        index = locations[target]
        fingerprint = metadata[index][3]
        decisions[target].update(item["effective_category"] for item in store.usable_decisions(fingerprint, rows))
        decisions[target].update(store.decision_conflicts(fingerprint, rows))
        if (target, fingerprint) in reviews or (training_changes is not None and metadata[index][1] not in training_changes):
            continue
        for item in store.usable_decisions(fingerprint, rows):
            examples[item["effective_category"], item["decision"]].append(index)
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


def score_batch(np, vectors, start, stop, keys, category_items, prototypes, examples, groups):
    batch = vectors[start:stop]
    if not keys:
        return np.empty((len(batch), 0)), np.empty((len(batch), 0)), {}, {}
    anchors = np.stack([prototypes["category:" + key] for key in keys])
    base = batch @ anchors.T
    scores = base.copy()
    signals, counterexamples = {}, {}
    for j, key in enumerate(keys):
        positive = [prototypes[item.target_id] for item in category_items[key] if item.kind == "positive"]
        if positive:
            scores[:, j] = 0.75 * base[:, j] + 0.25 * (batch @ np.stack(positive).T).max(axis=1)
        for decision, weight in (("confirmed", 0.20), ("rejected", -0.25)):
            sample = examples[key, decision]
            if sample:
                similarity, closest = best_example(np, batch, vectors, sample, groups, np.arange(start, stop))
                scores[:, j] += weight * np.clip((similarity - 0.60) / 0.40, 0, 1)
                signals[j, decision] = similarity, closest
        negative = [prototypes[item.target_id] for item in category_items[key] if item.kind == "negative"]
        if negative:
            cosine = (batch @ np.stack(negative).T).max(axis=1)
            penalty = np.maximum(0, cosine - base[:, j])
            scores[:, j] -= 0.20 * penalty
            counterexamples[j] = cosine, penalty
    np.clip(scores, -1, 1, out=scores)
    return scores, base, signals, counterexamples


def ranking_state(candidates, settings):
    if any(item["machine"] for item in candidates):
        return "auto"
    if candidates:
        best = candidates[0]["score"]
        if best >= settings["display_threshold"]:
            return "suggested"
        if best >= settings["display_threshold"] - settings["ambiguity_margin"]:
            return "ambiguous"
    return "uncategorized"


def classify(db, person, encoder, settings, *, progress=report):
    np = numpy()
    started = monotonic()
    metadata, vectors = evidence_matrix(db, encoder.model, np)
    if not metadata:
        raise ValueError("No current evidence embeddings. Run semantic index first.")
    registry = {entry["key"]: entry for entry in store.categories(db)}
    prototypes = category_vectors(db, encoder, registry, np)
    keys = [key for key, entry in registry.items() if not entry["archived"]]
    category_items = {key: tuple(category_inputs(registry[key])) for key in keys}
    category_hashes = {key: category_signature(registry[key]) for key in keys}
    examples, decisions = examples_for(db, person, metadata, registry)
    groups = np.asarray([row[1] for row in metadata])
    closed = {
        (target, fingerprint): store.parse_date(when) for target, fingerprint, when in db.execute(
            """SELECT target_id,fingerprint,updated_at FROM evidence_reviews
               WHERE person=? AND status='complete' AND relevance_reviewed=1""", (person,),
        )
    }
    for target, fingerprint, when in db.execute(
        """SELECT target_id,fingerprint,updated_at FROM evidence_annotations
           WHERE person=? AND decision='unreviewed'""", (person,),
    ):
        key = target, fingerprint
        if key in closed and store.parse_date(when) > closed[key]:
            del closed[key]
    irrelevant = set(db.execute(
        "SELECT target_id,fingerprint FROM evidence_reviews WHERE person=? AND status='irrelevant'", (person,),
    ))
    # A saved completion cannot close a target whose source or category judgments need re-review.
    judgments = store.annotations_by_target(db, person, registry, targets={key[0] for key in closed})
    closed = {key for key in closed if not store.needs_review(key[1], judgments.get(key[0], []))}
    rows, counts = [], Counter()
    last_report = started
    for start in range(0, len(metadata), 128):
        stop = min(start + 128, len(metadata))
        scores, base, signals, counterexamples = score_batch(
            np, vectors, start, stop, keys, category_items, prototypes, examples, groups)
        for i, (target, change, _, fingerprint, _, _) in enumerate(metadata[start:stop]):
            if (target, fingerprint) in closed or (target, fingerprint) in irrelevant:
                counts["irrelevant" if (target, fingerprint) in irrelevant else "reviewed"] += 1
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
                                              "fingerprint": example[3],
                                              "cosine": round(float(similarities[i]), 5)}
                candidates.append(item)
            state = ranking_state(candidates, settings)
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


def similar(db, model, target_id, *, limit=8, version=INPUT_VERSION):
    np = numpy()
    metadata, vectors = evidence_matrix(db, model, np, version)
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
