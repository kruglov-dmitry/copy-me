"""Read local predictions and turn explicit explorer actions into human decisions."""

import json

from . import annotation_store as store, review_workspace as workspace, semantic
from .dashboard import text
from .records import canonical, opaque


STATES = {"suggested": "Suggestions", "auto": "Machine labels",
          "ambiguous": "Ambiguous", "uncategorized": "Uncategorized"}
PAGE_SIZE = 15
MAX_SELECTIONS = 20


def run_info(db, person):
    return db.execute("SELECT model,input_version,ranked_at,settings FROM semantic_runs WHERE person=?",
                      (person,)).fetchone()


def active_registry(db):
    return {entry["key"]: entry for entry in store.categories(db) if not entry["archived"]}


def selection(target, change, category, fingerprint, category_hash, prediction=None):
    fields = [target, change, category, fingerprint, category_hash]
    return text(canonical(fields if prediction is None else [*fields, opaque(prediction)]))


def record_selection(db, person, selections, decision, *, identities=None):
    if decision not in {"confirmed", "rejected"} or not 1 <= len(selections) <= MAX_SELECTIONS:
        raise ValueError("Select one or more evidence items to review.")
    parsed = [json.loads(item) for item in selections]
    if any(not isinstance(item, list) or len(item) not in {5, 6} or not all(isinstance(value, str) for value in item)
           or any(not store.DIGEST.fullmatch(item[index]) for index in (0, 1, 3, 4))
           or (len(item) == 6 and not store.DIGEST.fullmatch(item[-1]))
           for item in parsed):
        raise ValueError("Invalid suggestion selection.")
    saved, skipped = 0, 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        provenance = store.human_provenance(db)
        full_registry = {entry["key"]: entry for entry in store.categories(db)}
        changes = []
        for target, change, category, source_hash, category_hash, *prediction in parsed:
            category_entry = full_registry.get(category)
            if (not category_entry or category_entry["archived"]
                    or semantic.category_signature(category_entry) != category_hash):
                skipped += 1
                continue
            try:
                current = store.target_for(db, change, target)
            except ValueError:
                skipped += 1
                continue
            if (current.fingerprint != source_hash or not workspace.can_label(db, change, target, identities=identities)
                    or category not in eligible_categories(db, person, change, current, full_registry, [category])):
                skipped += 1
                continue
            if prediction:
                row = db.execute("""SELECT candidates FROM semantic_predictions WHERE person=? AND target_id=?
                                     AND change_id=? AND source_hash=?""",
                                 (person, target, change, source_hash)).fetchone()
                if not row or not any(
                    item["category"] == category and opaque(item) == prediction[0]
                    and examples_current(db, person, full_registry, item, {})
                    for item in json.loads(row[0])
                ):
                    skipped += 1
                    continue
            changes.append(store.annotation_at(db, person, change, current, category, decision, provenance))
            saved += 1
        store.remember(db, person, changes)
    return saved, skipped


def eligible_categories(db, person, change, target, registry, candidates, decisions=None, review=None):
    if decisions is None:
        decisions = [item for item in store.annotations_for_change(db, person, change, registry)
                     if item["target_id"] == target.id]
    if review is None:
        review = store.change_reviews(db, person, change).get(target.id)
    status, _ = store.review_summary(target, decisions, review)
    if status in {"complete", "irrelevant"}:
        return set()
    prior = {item["effective_category"] for item in store.current_decisions(target, decisions)}
    prior.update(store.decision_conflicts(target.fingerprint, decisions))
    return set(candidates) - prior


def examples_current(db, person, registry, candidate, cache):
    for label in ("confirmed", "rejected"):
        example = candidate.get(label)
        if not example:
            continue
        key = example["change"], example["target"], example.get("fingerprint"), candidate["category"], label
        if key not in cache:
            try:
                target = store.target_for(db, key[0], key[1])
            except ValueError:
                cache[key] = False
            else:
                decisions = [item for item in store.annotations_for_change(db, person, key[0], registry)
                             if item["target_id"] == key[1]]
                review = store.change_reviews(db, person, key[0]).get(key[1])
                cache[key] = (
                    target.fingerprint == key[2]
                    and store.review_summary(target, decisions, review)[0] != "irrelevant"
                    and any(item["effective_category"] == key[3] and item["decision"] == label
                            for item in store.current_decisions(target, decisions))
                )
        if not cache[key]:
            return False
    return True


def actionable_candidates(db, person, change, target, registry, candidates, *, decisions=None, review=None, cache=None):
    cache = {} if cache is None else cache
    current = {
        item["category"]: item for item in candidates
        if item["category"] in registry and not registry[item["category"]]["archived"]
        and item["category_hash"] == semantic.category_signature(registry[item["category"]])
        and examples_current(db, person, registry, item, cache)
    }
    eligible = eligible_categories(db, person, change, target, registry, current, decisions, review)
    return [item for key, item in current.items() if key in eligible]


def evidence_link(change, target, label):
    return f'<a href="/changes/{text(change)}?focus={text(target)}#evidence-{text(target)}">{text(label)}</a>'


def titles(db, ids):
    if not ids:
        return {}
    return dict(db.execute(
        f"SELECT id,json_extract(payload,'$.pull.title') FROM changes WHERE id IN ({','.join('?' for _ in ids)})",
        tuple(ids),
    ))


def explain(item, registry):
    category = registry[item["category"]]["label"]
    badge = " · machine label" if item["machine"] else ""
    reason = f'{text(category)}{badge} · score {item["score"]:.3f} · category cosine {item["cosine"]:.3f}'
    if "counterexample_cosine" in item:
        reason += f' · category counterexample cosine {item["counterexample_cosine"]:.3f}'
    for decision, label in (("confirmed", "Confirmed example"), ("rejected", "Rejected example")):
        if decision in item:
            example = item[decision]
            link = evidence_link(example["change"], example["target"], label)
            reason += f' · {link} {example["cosine"]:.3f}'
    return reason


def form_start(token):
    return ('<form class="annotation-form" action="/suggestions/decide" method="post">'
            f'<input type="hidden" name="token" value="{token}">')


def detail_suggestions(db, person, change_id, targets, token, human):
    run = run_info(db, person)
    if run is None:
        return {}
    if run[1] != semantic.INPUT_VERSION or json.loads(run[3]).get("algorithm") != semantic.RANKING_VERSION:
        return {target: "<p>Update the semantic index and run suggestions again.</p>" for target in targets}
    model, version, time, settings = run
    settings = json.loads(settings)
    registry = active_registry(db)
    all_categories = {entry["key"]: entry for entry in store.categories(db)}
    output = {}
    reviews = store.change_reviews(db, person, change_id)
    cache = {}
    omitted = dict(db.execute("""SELECT target_id,omitted_tokens FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id=?""", (model, version, change_id)))
    for target, fingerprint, state, candidates in db.execute("""SELECT target_id,source_hash,state,candidates
        FROM semantic_predictions WHERE person=? AND change_id=?""", (person, change_id)):
        if target not in targets:
            continue
        if fingerprint != targets[target].fingerprint:
            output[target] = "<p>Machine suggestions are stale. Update the index and rank again.</p>"
            continue
        human_state, _ = store.review_summary(targets[target], human.get(target, []), reviews.get(target))
        if human_state in {"complete", "irrelevant"}:
            continue
        items = []
        available = actionable_candidates(db, person, change_id, targets[target], all_categories,
                                          json.loads(candidates), decisions=human.get(target, []),
                                          review=reviews.get(target, {}), cache=cache)
        state = semantic.ranking_state(available, settings)
        for item in available:
            key = item["category"]
            value = selection(target, change_id, key, fingerprint, item["category_hash"], item)
            items.append(
                '<li>' + explain(item, registry) + form_start(token)
                + f'<input type="hidden" name="selection" value="{value}">'
                + f'<input type="hidden" name="return_change" value="{change_id}">'
                + '<button name="decision" value="confirmed">Confirm</button>'
                + '<button name="decision" value="rejected">Reject</button></form></li>'
            )
        low = " · below the display threshold" if state == "uncategorized" and items else ""
        sampled = f' · {omitted[target]} input tokens omitted across sampled windows' if omitted.get(target) else ""
        alike = f'<a href="/suggestions/similar?target={target}">Find similar evidence</a>'
        output[target] = (
            f'<details><summary>Machine suggestions · {STATES[state]}{low}</summary>'
            f'<p>{text(model)} · {text(settings["algorithm"])} · {text(time)}{sampled}</p>'
            f'<p>Scores are similarities, not probabilities. {alike}</p>'
            + (f'<ul>{"".join(items)}</ul>' if items else '<p>No pending suggestions.</p>') + '</details>'
        )
    return output


def queue(db, person, state, offset, token, feedback="", *, identities=None, scope_all=False):
    from .evidence_targets import Attribution

    state = state if state in STATES else "suggested"
    registry = {entry["key"]: entry for entry in store.categories(db)}
    scope_all = scope_all or identities is None
    scope = "&scope=all" if scope_all else ""
    links = " · ".join(f'<a href="/suggestions?state={key}{text(scope)}">{text(label)}</a>'
                       for key, label in STATES.items())
    run = run_info(db, person)
    if not run or run[1] != semantic.INPUT_VERSION or json.loads(run[3]).get("algorithm") != semantic.RANKING_VERSION:
        return f'<p>{links}</p><p>Run semantic index and semantic suggest to populate this queue.</p>'
    settings = json.loads(run[3])
    rows = db.execute("""SELECT target_id,change_id,source_hash,candidates
                        FROM semantic_predictions WHERE person=? ORDER BY change_id,target_id""", (person,))
    items, actionable = [], 0
    previous, payload, targets = None, None, {}
    decisions, reviews = {}, {}
    cache = {}
    for target, change, fingerprint, serialized in rows:
        if change != previous:
            previous = change
            row = db.execute("SELECT provider,host,payload FROM changes WHERE id=?", (change,)).fetchone()
            payload = json.loads(row[2]) if row else None
            if payload is None:
                targets = {}
                continue
            attribution = Attribution(*row[:2], payload, identities) if identities is not None else None
            if not scope_all and not attribution.involved:
                targets = {}
                continue
            targets = {item.id: item for item in store.evidence_targets(change, payload)}
            discussions = workspace.labelable_discussions(payload, targets, attribution=attribution)
            targets = {key: item for key, item in targets.items()
                       if discussions and (item.kind not in {"thread", "comment"} or key in discussions)}
            reviews = store.change_reviews(db, person, change)
            decisions = {}
            for entry in store.annotations_for_change(db, person, change, registry):
                decisions.setdefault(entry["target_id"], []).append(entry)
        current = targets.get(target)
        if current is None or current.fingerprint != fingerprint:
            continue
        human, review = decisions.get(target, []), reviews.get(target, {})
        if store.review_summary(current, human, review)[0] in {"complete", "irrelevant"}:
            continue
        raw = json.loads(serialized)
        candidates = actionable_candidates(db, person, change, current, registry, raw,
                                           decisions=human, review=review, cache=cache)
        if raw and not candidates:
            continue
        if semantic.ranking_state(candidates, settings) != state:
            continue
        actionable += 1
        if actionable <= offset:
            continue
        suggestions = []
        for item in candidates:
            key = item["category"]
            value = selection(target, change, key, fingerprint, item["category_hash"], item)
            suggestions.append(f'<li><label><input type="checkbox" name="selection" value="{value}">'
                               f'{explain(item, registry)}</label></li>')
        label = f'{payload["pull"].get("title") or "Collected change"} · {current.kind}'
        items.append(f'<li>{evidence_link(change, target, label)}'
                     + (f'<ul>{"".join(suggestions)}</ul>' if suggestions else '') + '</li>')
        if len(items) > PAGE_SIZE:
            break
    back = f'<a href="/suggestions?state={state}&amp;offset={max(0, offset - PAGE_SIZE)}{text(scope)}">Previous</a>'
    forward = f'<a href="/suggestions?state={state}&amp;offset={offset + PAGE_SIZE}{text(scope)}">Next</a>'
    navigation = " · ".join(link for enabled, link in ((offset, back), (len(items) > PAGE_SIZE, forward)) if enabled)
    return (
        f'<p>{links} · <a href="/suggestions?state={state}&amp;scope=all">All evidence</a></p>{feedback}'
        '<p>Select up to 20 suggestions. Scores describe semantic similarity.</p>'
        + (form_start(token) + f'<ul>{"".join(items[:PAGE_SIZE])}</ul>'
           f'<input type="hidden" name="return_state" value="{state}">'
           f'<input type="hidden" name="scope" value="{"all" if scope_all else "profile"}">'
           '<button name="decision" value="confirmed">Confirm selected</button></form>'
           if items else '<p>No current items on this page.</p>')
        + f'<nav>{navigation}</nav>'
    )


def matches_page(db, matches, token, *, category=None, person=None, identities=None):
    labels = titles(db, {item["change"] for item in matches})
    items = []
    signature = semantic.category_signature(category) if category else None
    registry = {entry["key"]: entry for entry in store.categories(db)} if category else {}
    for item in matches:
        target, change = item["target"], item["change"]
        link = evidence_link(change, target, labels.get(change) or "Collected change")
        checkbox = ""
        if category:
            current = store.target_for(db, change, target)
            if not workspace.can_label(db, change, target, identities=identities):
                continue
            if eligible_categories(db, person, change, current, registry, [category["key"]]):
                value = selection(target, change, category["key"], item["fingerprint"], signature)
                checkbox = f'<label><input type="checkbox" name="selection" value="{value}"> Select</label> '
        omitted = f' · {item["omitted_tokens"]} input tokens omitted' if item["omitted_tokens"] else ""
        items.append(f'<li>{checkbox}{link} · {item["kind"]} · cosine {item["score"]:.3f}{omitted}</li>')
    if not items:
        return "<p>No current indexed matches.</p>"
    listing = f'<ul>{"".join(items)}</ul>'
    if category:
        return (form_start(token) + listing
                + '<button name="decision" value="confirmed">Confirm selected</button></form>')
    return listing
