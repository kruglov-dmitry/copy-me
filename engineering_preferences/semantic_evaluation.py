"""Reproducible, PR-held-out evaluation of the local similarity baseline."""

from collections import Counter, defaultdict
from datetime import datetime
import json
import sys
from time import monotonic

from . import annotation_store as store, semantic
from .records import opaque


def sample_changes(db, seed, limit):
    repositories = defaultdict(list)
    for change, repository in db.execute("SELECT id,repository_id FROM changes"):
        repositories[repository].append(change)
    if not limit:
        return {change for changes in repositories.values() for change in changes}
    # Sample proportionally within each repository with deterministic tie breaking.
    candidates = []
    for changes in repositories.values():
        changes.sort(key=lambda key: opaque("evaluation", seed, key))
        candidates.extend(((index + 0.5) / len(changes), opaque(seed, key), key)
                          for index, key in enumerate(changes))
    return {entry[-1] for entry in sorted(candidates)[:limit]}


def productivity(db, person, changes):
    events = []
    reviewed_targets = set()
    for created, details in db.execute("""SELECT created_at,changes FROM annotation_actions
        WHERE person=? AND undone=0 ORDER BY created_at,id""", (person,)):
        applied = json.loads(details)
        scoped = [(keys[0], keys[1]) for _, keys, _, _ in applied if keys[0] in changes]
        if scoped:
            events.append(datetime.fromisoformat(created))
            reviewed_targets.update(scoped)
    intervals = [(after - before).total_seconds() for before, after in zip(events, events[1:])]
    active = sum(delta for delta in intervals if 0 < delta <= 600)
    measured = sum(0 < delta <= 600 for delta in intervals)
    return {
        "recorded_actions": len(events), "distinct_targets_touched": len(reviewed_targets),
        "within_session_intervals": measured,
        "observed_active_seconds": round(active, 1) if measured else None,
        "actions_per_active_minute": round(measured * 60 / active, 2) if active else None,
    }


def _quality_metrics(counts, minimum):
    def ratio(numerator, denominator):
        return round(numerator / denominator, 4) if denominator else None

    return {
        **counts,
        "automatic_coverage": ratio(counts["automatic_targets"], counts["targets"]),
        "uncategorized_rate": ratio(counts["uncategorized_targets"], counts["targets"]),
        "reviewed_pair_precision": ratio(counts["true_positives"], counts["judged_predictions"])
        if counts["judged_predictions"] >= minimum else None,
        "reviewed_positive_recall": ratio(counts["true_positives"], counts["positives"])
        if counts["positives"] >= minimum else None,
        "top_k_hit_rate": ratio(counts["top_k_hits"], counts["positive_targets"])
        if counts["positive_targets"] >= minimum else None,
        "top_k_positive_recall": ratio(counts["top_k_positive_matches"], counts["positives"])
        if counts["positives"] >= minimum else None,
    }


def measure(db, person, encoder, settings, selection, held_out, registry, *, version, k, minimum, common):
    started = monotonic()
    np = semantic.numpy()
    metadata, vectors = semantic.evidence_matrix(db, encoder.model, np, version, selection)
    prototypes = semantic.category_vectors(db, encoder, registry, np, version) if metadata else {}
    keys = [key for key, item in registry.items() if not item["archived"]]
    category_items = {key: tuple(semantic.category_inputs(registry[key], version)) for key in keys}
    examples, _ = semantic.examples_for(db, person, metadata, registry, training_changes=selection - held_out)
    gold = defaultdict(dict)
    changes_by_target = {row[0]: (row[1], row[3]) for row in metadata}
    irrelevant = set(db.execute("SELECT target_id,fingerprint FROM evidence_reviews WHERE person=? AND status='irrelevant'",
                                (person,)))
    conflict = set()
    for target, change, key, decision, fingerprint in db.execute("""SELECT target_id,change_id,category_key,
        decision,fingerprint FROM evidence_annotations WHERE person=? AND relevance_reviewed=1 AND decision IN ('confirmed','rejected')""",
        (person,)):
        if (change not in held_out or changes_by_target.get(target) != (change, fingerprint)
                or (target, fingerprint) in irrelevant):
            continue
        category = store.canonical_category(registry, key)
        if category not in category_items:
            continue
        previous = gold[target].get(category)
        if previous is not None and previous != decision:
            conflict.add((target, category))
        gold[target][category] = decision
    for target, category in conflict:
        gold[target].pop(category)
    groups = np.asarray([row[1] for row in metadata])
    totals, common_totals, by_kind = Counter(), Counter(), defaultdict(Counter)
    for start in range(0, len(metadata), 128):
        stop = min(start + 128, len(metadata))
        if not any(row[1] in held_out for row in metadata[start:stop]):
            continue
        scores, _, _, _ = semantic.score_batch(np, vectors, start, stop, keys, category_items, prototypes, examples, groups)
        for i, (target, change, kind, fingerprint, _, omitted) in enumerate(metadata[start:stop]):
            if change not in held_out or (target, fingerprint) in irrelevant:
                continue
            ordered = np.argsort(-scores[i], kind="stable")
            ranking = [keys[j] for j in ordered[:k]]
            assigned = {keys[j] for j in ordered[:settings["max_candidates"]]
                        if scores[i, j] >= settings["auto_threshold"]}
            positives = {key for key, label in gold[target].items() if label == "confirmed"}
            judged = assigned & gold[target].keys()
            row = {
                "targets": 1, "sampled_targets": int(bool(omitted)),
                "automatic_targets": int(bool(assigned)), "automatic_labels": len(assigned),
                "uncategorized_targets": int(not any(score >= settings["display_threshold"] for score in scores[i])),
                "judged_predictions": len(judged), "true_positives": len(assigned & positives),
                "judgments": len(gold[target]), "positives": len(positives), "positive_targets": int(bool(positives)),
                "top_k_hits": int(bool(positives.intersection(ranking))),
                "top_k_positive_matches": len(positives.intersection(ranking)),
            }
            totals.update(row)
            by_kind[kind].update(row)
            if target in common:
                common_totals.update(row)
    return {
        "input_version": version, "available_indexed_targets": len(metadata),
        "ranking_seconds": round(monotonic() - started, 2),
        "conflicting_judgments_excluded": len(conflict),
        "metrics": _quality_metrics(totals, minimum),
        "common_targets": _quality_metrics(common_totals, minimum),
        "by_evidence_type": {kind: _quality_metrics(counts, minimum) for kind, counts in sorted(by_kind.items())},
    }


def evaluate(db, person, encoder, settings, *, limit, seed, k, minimum, build_index=True):
    selected = sample_changes(db, seed, limit)
    if len(selected) < 2:
        raise ValueError("Evaluation requires at least two collected changes.")
    ordered = sorted(selected, key=lambda key: opaque("held-out", seed, key))
    held_out = set(ordered[:max(1, len(ordered) // 5)])
    registry = {entry["key"]: entry for entry in store.categories(db)}
    versions = semantic.BASELINE_VERSION, semantic.INPUT_VERSION
    indexing = {version: semantic.index(db, encoder, selection=selected, version=version)
                for version in versions} if build_index else {}
    common = set.intersection(*(
        {row[0] for row in semantic.current_evidence_rows(db, encoder.model, version=version, selection=selected)}
        for version in versions
    ))
    results = []
    for version in versions:
        result = measure(db, person, encoder, settings, selected, held_out, registry,
                         version=version, k=k, minimum=minimum, common=common)
        results.append({**result, "indexing": indexing.get(version)})
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_rss_bytes = rss if sys.platform == "darwin" else rss * 1024
    except ImportError:
        peak_rss_bytes = None
    return {
        "seed": seed, "person": person, "selected_changes": len(selected), "training_changes": len(selected - held_out),
        "held_out_changes": len(held_out), "split_id": opaque(sorted(held_out)),
        "review_plan": {"training": sorted(selected - held_out), "held-out": sorted(held_out)},
        "model": encoder.model, "top_k": k, "minimum_judgments": minimum,
        "display_threshold": settings["display_threshold"], "auto_threshold": settings["auto_threshold"],
        "peak_process_rss_bytes": peak_rss_bytes,
        "variants": results, "annotation_productivity": productivity(db, person, selected),
    }
