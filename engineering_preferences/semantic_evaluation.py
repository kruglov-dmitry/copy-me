"""Reproducible, PR-held-out evaluation of the local similarity baseline."""

from collections import Counter, defaultdict
from datetime import datetime
import json
import sys
from time import monotonic

from . import annotation_store as store, semantic
from .evidence_targets import Attribution
from .records import opaque, saved_identities


def sample_changes(db, seed, limit, *, person=None, configuration=None, scope='all'):
    if scope not in {"all", "profile"}:
        raise ValueError("Choose profile or all for evaluation scope.")
    repositories = defaultdict(list)
    if scope == "profile":
        identities = saved_identities(db, person, configuration or {})
        rows = ((change, repository) for change, repository, provider, host, raw in db.execute(
            "SELECT id,repository_id,provider,host,payload FROM changes"
        ) if Attribution(provider, host, json.loads(raw), identities).involved)
    else:
        rows = db.execute("SELECT id,repository_id FROM changes")
    for change, repository in rows:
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
        scoped = [(keys[0], keys[1]) for _, keys, _, _ in applied if len(keys) > 1 and keys[0] in changes]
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


def measure(db, person, encoder, settings, selection, held_out, registry, *, version, k, minimum, common, frozen_ids):
    started = monotonic()
    np = semantic.numpy()
    metadata, vectors = semantic.evidence_matrix(db, encoder.model, np, version, selection)
    indices = [index for index, row in enumerate(metadata) if row[0] in frozen_ids]
    metadata = [metadata[index] for index in indices]
    vectors = vectors[indices]
    prototypes = semantic.category_vectors(db, encoder, registry, np, version) if metadata else {}
    keys = [key for key, item in registry.items() if not item["archived"]]
    category_items = {key: tuple(semantic.category_inputs(registry[key], version)) for key in keys}
    examples, _ = semantic.examples_for(db, person, metadata, registry, training_changes=selection - held_out)
    gold = defaultdict(dict)
    taxonomy = store.taxonomy_fingerprint(registry)
    held_targets = {row[0]: (row[1], row[3]) for row in metadata if row[1] in held_out}
    human = store.annotations_by_target(db, person, registry, targets=held_targets)
    reviews = {}
    for change in held_out:
        reviews.update(store.change_reviews(db, person, change))
    irrelevant = {
        (target, item["fingerprint"]) for target, item in reviews.items() if item["status"] == "irrelevant"
    }
    conflict_count = 0
    exhaustive = set()
    for target, (_, fingerprint) in held_targets.items():
        decisions = human.get(target, [])
        conflict = store.decision_conflicts(fingerprint, decisions)
        conflict_count += len(conflict)
        if (target, fingerprint) in irrelevant:
            continue
        if store.exhaustive_current(fingerprint, decisions, reviews.get(target), taxonomy):
            exhaustive.add(target)
            gold[target].update((key, "rejected") for key in keys)
        for item in store.usable_decisions(fingerprint, decisions):
            if item["effective_category"] in category_items:
                gold[target][item["effective_category"]] = item["decision"]
        for key in conflict:
            gold[target].pop(key, None)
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
                "exhaustively_judged_targets": int(target in exhaustive),
                "explicit_only_judged_targets": int(target not in exhaustive and bool(gold[target])),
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
        "conflicting_judgments_excluded": conflict_count,
        "metrics": _quality_metrics(totals, minimum),
        "common_targets": _quality_metrics(common_totals, minimum),
        "by_evidence_type": {kind: _quality_metrics(counts, minimum) for kind, counts in sorted(by_kind.items())},
    }


def source_versions(db, selected):
    versions = {}
    ordered = sorted(selected)
    for start in range(0, len(ordered), 200):
        batch = ordered[start:start + 200]
        for key, provider, host, repository, number, payload in db.execute(
            f"""SELECT id,provider,host,repository,number,payload FROM changes
                WHERE id IN ({','.join('?' for _ in batch)})""", batch,
        ):
            versions[key] = opaque(provider, host, repository, number, payload)
    return versions


def freeze_targets(db, selected, versions):
    population = {}
    for change in sorted(selected):
        row = db.execute("SELECT payload FROM changes WHERE id=?", (change,)).fetchone()
        if row is None:
            continue
        population[change] = {}
        for target in store.evidence_targets(change, json.loads(row[0])):
            inputs = {version: opaque(value) for version in versions
                      if (value := semantic.evidence_text(target, version))}
            if inputs:
                population[change][target.id] = {"fingerprint": target.fingerprint, "inputs": inputs}
    return population


def target_population(plan, selected):
    return {change: set(plan["targets"][change]) for change in selected}


def snapshot_model(encoder):
    return {"id": encoder.model, "provider": getattr(encoder, "provider", None),
            "pooling": getattr(encoder, "pooling", None), "threads": getattr(encoder, "threads", None),
            "input_versions": [semantic.BASELINE_VERSION, semantic.INPUT_VERSION],
            "ranking_version": semantic.RANKING_VERSION}


def read_plan(report, person):
    plan = report.get("evaluation_plan", report) if isinstance(report, dict) else None
    if not isinstance(plan, dict) or plan.get("person") != person or plan.get("version") != 2:
        raise ValueError("Regenerate the evaluation report for this profile to freeze individual evidence targets.")
    plan = dict(plan)
    checksum = plan.pop("checksum", None)
    if checksum != opaque(plan):
        raise ValueError("The evaluation plan checksum does not match.")
    splits = plan.get("splits")
    if not isinstance(splits, dict) or set(splits) != {"training", "held-out"} or any(
        not isinstance(keys, list) or not keys
        or any(not isinstance(key, str) or not store.DIGEST.fullmatch(key) for key in keys)
        or len(set(keys)) != len(keys)
        for keys in splits.values()
    ):
        raise ValueError("The evaluation plan must contain two valid PR splits.")
    training, held_out = set(splits["training"]), set(splits["held-out"])
    if (training & held_out or not isinstance(plan.get("sources"), dict)
            or set(plan["sources"]) != training | held_out or plan.get("scope") not in {"profile", "all"}):
        raise ValueError("The evaluation plan source map or scope is invalid.")
    if not isinstance(plan.get("targets"), dict) or set(plan["targets"]) != training | held_out:
        raise ValueError("The evaluation plan target map is invalid.")
    return {**plan, "checksum": checksum}


def validate_sources(db, plan, selected):
    versions = source_versions(db, selected)
    missing = selected - versions.keys()
    changed = {key for key, version in versions.items() if version != plan["sources"].get(key)}
    if missing or changed:
        affected = sorted(missing | changed)
        raise ValueError(f"Evaluation source changed or unavailable ({len(changed)} changed, {len(missing)} missing). "
                         f"Restore the frozen source or create a new plan. Affected: {', '.join(affected[:4])}")


def validate_plan(db, plan, selected, encoder=None):
    validate_sources(db, plan, selected)
    live = freeze_targets(db, selected, plan["model"]["input_versions"])
    for change in sorted(selected):
        for target, snapshot in plan["targets"][change].items():
            if live.get(change, {}).get(target) != snapshot:
                raise ValueError(f"Frozen target is missing or changed: {target}. Restore the frozen source or regenerate the plan.")
    if store.taxonomy_fingerprint(store.category_registry(db)) != plan["taxonomy"]:
        raise ValueError("The evaluation taxonomy has changed. Restore it or create a new plan.")
    if encoder is not None and snapshot_model(encoder) != plan["model"]:
        raise ValueError("The embedding model or ranking configuration differs from the evaluation plan.")


def evaluate(db, person, encoder, settings, *, limit, seed, k, minimum, build_index=True,
             configuration=None, scope="all", report=None):
    if report is None:
        selected = sample_changes(db, seed, limit, person=person, configuration=configuration, scope=scope)
        if len(selected) < 2:
            raise ValueError("Evaluation requires at least two collected changes in this scope.")
        ordered = sorted(selected, key=lambda key: opaque("held-out", seed, key))
        held_out = set(ordered[:max(1, len(ordered) // 5)])
        registry = store.category_registry(db)
        plan = {
            "version": 2, "frozen_at": store.now(), "person": person, "scope": scope, "seed": seed,
            "splits": {"training": sorted(selected - held_out), "held-out": sorted(held_out)},
            "sources": source_versions(db, selected), "taxonomy": store.taxonomy_fingerprint(registry),
            "registry": registry, "model": snapshot_model(encoder), "settings": settings,
            "top_k": k, "minimum_judgments": minimum,
        }
        plan["targets"] = freeze_targets(db, selected, plan["model"]["input_versions"])
        plan["checksum"] = opaque(plan)
    else:
        plan = read_plan(report, person)
        held_out = set(plan["splits"]["held-out"])
        selected = held_out | set(plan["splits"]["training"])
        validate_plan(db, plan, selected, encoder)
        registry, settings = plan["registry"], plan["settings"]
        seed, k, minimum = plan["seed"], plan["top_k"], plan["minimum_judgments"]
    versions = tuple(plan["model"]["input_versions"])
    frozen = {key: value for targets in plan["targets"].values() for key, value in targets.items()}
    indexing = {version: semantic.index(db, encoder, selection=selected, version=version,
                                       target_ids={key for key, snapshot in frozen.items() if version in snapshot["inputs"]})
                for version in versions} if build_index else {}
    indexed = {
        version: {row[0] for row in semantic.current_evidence_rows(db, encoder.model, version=version, selection=selected)
                  if row[0] in frozen and version in frozen[row[0]]["inputs"]}
        for version in versions
    }
    for version in versions:
        expected = {key for key, snapshot in frozen.items() if version in snapshot["inputs"]}
        if expected - indexed[version]:
            raise ValueError("The frozen evaluation cache is incomplete. Rerun without --cached-only.")
    common = set.intersection(*indexed.values())
    results = []
    for version in versions:
        result = measure(db, person, encoder, settings, selected, held_out, registry,
                         version=version, k=k, minimum=minimum, common=common, frozen_ids=indexed[version])
        results.append({**result, "indexing": indexing.get(version)})
    validate_plan(db, plan, selected, encoder)
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_rss_bytes = rss if sys.platform == "darwin" else rss * 1024
    except ImportError:
        peak_rss_bytes = None
    return {
        "seed": seed, "person": person, "selected_changes": len(selected), "training_changes": len(selected - held_out),
        "held_out_changes": len(held_out), "split_id": opaque(sorted(held_out)),
        "review_plan": plan["splits"], "evaluation_plan": plan,
        "model": encoder.model, "top_k": k, "minimum_judgments": minimum,
        "display_threshold": settings["display_threshold"], "auto_threshold": settings["auto_threshold"],
        "peak_process_rss_bytes": peak_rss_bytes,
        "variants": results, "annotation_productivity": productivity(db, person, selected),
    }
