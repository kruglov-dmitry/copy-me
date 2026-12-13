"""Read local predictions and turn explicit explorer actions into human decisions."""

import json
from urllib.parse import urlencode

from . import annotation_store as store, semantic
from .dashboard import text
from .records import canonical


STATES = {"suggested": "Suggestions", "auto": "Machine labels",
          "ambiguous": "Ambiguous", "uncategorized": "Uncategorized"}
PAGE_SIZE = 15
MAX_SELECTIONS = 20


def run_info(db, person):
    return db.execute("SELECT model,input_version,ranked_at,settings FROM semantic_runs WHERE person=?",
                      (person,)).fetchone()


def active_registry(db):
    return {entry["key"]: entry for entry in store.categories(db) if not entry["archived"]}


def selection(target, change, category, fingerprint, category_hash):
    return text(canonical([target, change, category, fingerprint, category_hash]))


def record_selection(db, person, selections, decision):
    if decision not in {"confirmed", "rejected"} or not 1 <= len(selections) <= MAX_SELECTIONS:
        raise ValueError("Select one or more evidence items to review.")
    parsed = [json.loads(item) for item in selections]
    if any(not isinstance(item, list) or len(item) != 5 or not all(isinstance(value, str) for value in item)
           or any(not store.DIGEST.fullmatch(item[index]) for index in (0, 1, 3, 4))
           for item in parsed):
        raise ValueError("Invalid suggestion selection.")
    saved, skipped = 0, 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        provenance = store.human_provenance(db)
        registry = active_registry(db)
        full_registry = {entry["key"]: entry for entry in store.categories(db)}
        for target, change, category, source_hash, category_hash in parsed:
            category_entry = registry.get(category)
            if not category_entry or semantic.category_signature(category_entry) != category_hash:
                skipped += 1
                continue
            try:
                current = store.target_for(db, change, target)
            except ValueError:
                skipped += 1
                continue
            prior = db.execute(
                "SELECT category_key FROM evidence_annotations WHERE person=? AND change_id=? AND target_id=?",
                (person, change, target),
            )
            if current.fingerprint != source_hash or any(
                store.canonical_category(full_registry, key) == category for (key,) in prior
            ):
                skipped += 1
                continue
            db.execute("INSERT INTO evidence_annotations VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (person, change, target, category, decision, store.now(), "", "", source_hash, provenance))
            saved += 1
    return saved, skipped


def evidence_link(change, target, label):
    return f'<a href="/changes/{text(change)}#evidence-{text(target)}">{text(label)}</a>'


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
    model, version, time, settings = run
    settings = json.loads(settings)
    registry = active_registry(db)
    all_categories = {entry["key"]: entry for entry in store.categories(db)}
    output = {}
    omitted = dict(db.execute("""SELECT target_id,omitted_tokens FROM semantic_embeddings
        WHERE model=? AND input_version=? AND change_id=?""", (model, version, change_id)))
    for target, fingerprint, state, candidates in db.execute("""SELECT target_id,source_hash,state,candidates
        FROM semantic_predictions WHERE person=? AND change_id=?""", (person, change_id)):
        if target not in targets:
            continue
        if fingerprint != targets[target].fingerprint:
            output[target] = "<p>Machine suggestions are stale. Update the index and rank again.</p>"
            continue
        decisions = {store.canonical_category(all_categories, entry["category_key"]) for entry in human.get(target, [])}
        items = []
        for item in json.loads(candidates):
            key = item["category"]
            if key not in registry or key in decisions or item["category_hash"] != semantic.category_signature(registry[key]):
                continue
            value = selection(target, change_id, key, fingerprint, item["category_hash"])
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


def queue(db, person, state, offset, token, feedback=""):
    state = state if state in STATES else "suggested"
    registry = active_registry(db)
    category_hashes = {key: semantic.category_signature(entry) for key, entry in registry.items()}
    full_registry = {entry["key"]: entry for entry in store.categories(db)}
    rows = db.execute("""SELECT p.target_id,p.change_id,p.source_hash,p.candidates,c.payload
        FROM semantic_predictions p JOIN changes c ON c.id=p.change_id
        WHERE p.person=? AND p.state=? ORDER BY p.target_id LIMIT ? OFFSET ?""",
        (person, state, PAGE_SIZE + 1, offset)).fetchall()
    links = " · ".join(f'<a href="/suggestions?state={key}">{text(label)}</a>' for key, label in STATES.items())
    items = []
    for target, change, fingerprint, candidates, payload in rows[:PAGE_SIZE]:
        payload = json.loads(payload)
        current = next((item for item in store.evidence_targets(change, payload) if item.id == target), None)
        if current is None or current.fingerprint != fingerprint:
            continue
        prior = {store.canonical_category(full_registry, key) for (key,) in db.execute(
            "SELECT category_key FROM evidence_annotations WHERE person=? AND target_id=?", (person, target),
        )}
        suggestions = []
        for item in json.loads(candidates):
            key = item["category"]
            if key in prior or category_hashes.get(key) != item["category_hash"]:
                continue
            value = selection(target, change, key, fingerprint, item["category_hash"])
            suggestions.append(f'<li><label><input type="checkbox" name="selection" value="{value}">'
                               f'{explain(item, registry)}</label></li>')
        label = f'{payload["pull"].get("title") or "Collected change"} · {current.kind}'
        items.append(f'<li>{evidence_link(change, target, label)}'
                     + (f'<ul>{"".join(suggestions)}</ul>' if suggestions else '')
                     + '</li>')
    back = f'<a href="/suggestions?{text(urlencode({"state": state, "offset": max(0, offset - PAGE_SIZE)}))}">Previous</a>'
    forward = f'<a href="/suggestions?{text(urlencode({"state": state, "offset": offset + PAGE_SIZE}))}">Next</a>'
    navigation = " · ".join(link for enabled, link in ((offset, back), (len(rows) > PAGE_SIZE, forward)) if enabled)
    return (
        f'<p>{links}</p>{feedback}'
        '<p>Select up to 20 suggestions. Scores describe semantic similarity.</p>'
        + (form_start(token) + f'<ul>{"".join(items)}</ul>'
           f'<input type="hidden" name="return_state" value="{state}">'
           '<button name="decision" value="confirmed">Confirm selected</button></form>'
           if items else '<p>No current items on this page.</p>')
        + f'<nav>{navigation}</nav>'
    )


def matches_page(db, matches, token, *, category=None):
    labels = titles(db, {item["change"] for item in matches})
    items = []
    signature = semantic.category_signature(category) if category else None
    for item in matches:
        target, change = item["target"], item["change"]
        link = evidence_link(change, target, labels.get(change) or "Collected change")
        checkbox = ""
        if category:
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
