"""Profile review filters, stable navigation, and structured source rendering."""

import json
from urllib.parse import urlencode

from . import annotation_store as store
from .dashboard import text
from .evidence_targets import Attribution
from .records import canonical, comment_id, saved_identities


PAGE_SIZE = 25
KINDS = {"change": "Changes", "thread": "Threads", "comment": "Comments and reviews",
         "file": "Files", "hunk": "Diff hunks"}
STATUSES = {"unreviewed": "Unreviewed", "partial": "Partial review", "complete": "Fully reviewed",
            "irrelevant": "Irrelevant", "rereview": "Needs re-review",
            "conflict": "Category conflicts", "inspected": "PR inspected", "uninspected": "PR inspection pending"}


def filters_for(db, person, params):
    row = db.execute("SELECT filters FROM annotation_workspace WHERE person=?", (person,)).fetchone()
    filters = json.loads(row[0]) if row else {"scope": "profile", "kind": "change"}
    if "filter" in params:
        filters = {name: params.get(name, [""])[0] for name in ("q", "scope", "category", "status", "kind")}
        filters["q"] = filters["q"][:200]
        filters["scope"] = "all" if filters["scope"] == "all" else "profile"
        filters["kind"] = filters["kind"] if filters["kind"] in KINDS else ""
        filters["status"] = filters["status"] if filters["status"] in STATUSES else ""
        remember(db, person, filters)
    return filters


def remember(db, person, filters, change=None, target=None):
    with db:
        db.execute("""INSERT INTO annotation_workspace VALUES (?,?,?,?)
            ON CONFLICT(person) DO UPDATE SET filters=excluded.filters,
              change_id=coalesce(excluded.change_id,annotation_workspace.change_id),
              target_id=coalesce(excluded.target_id,annotation_workspace.target_id)""",
            (person, canonical(filters), change, target))


def location(change, target):
    return f"/changes/{change}?{urlencode({'focus': target})}#evidence-{target}"


def searchable_source(target):
    source = target.source
    if target.kind == "thread":
        return " ".join(searchable_comment(record) for _, record in source)
    if target.kind == "comment":
        return searchable_comment(source)
    if target.kind == "hunk":
        return " ".join((source["filename"], source["header"], *(row[3] for row in source["rows"])))
    if target.kind == "file":
        return f'{source["filename"]} {source.get("patch") or ""}'
    return source["pull"].get("body") or ""


def searchable_comment(record):
    return " ".join(record.get(field) or "" for field in ("path", "body", "diff_hunk"))


def browse(db, person, configuration, filters, *, boundary=None, reverse=False, selection=None):
    registry = {entry["key"]: entry for entry in store.categories(db)}
    category = filters.get("category")
    if category:
        category = store.canonical_category(registry, category)
    scope_all = filters.get("scope") == "all" or configuration is None or selection is not None
    identities = saved_identities(db, person, configuration or {})
    kind, status = filters.get("kind"), filters.get("status")
    query = filters.get("q", "").casefold().split()
    predicates, parameters = [], []
    if boundary:
        predicates.append("c.id <= ?" if reverse else "c.id >= ?")
        parameters.append(boundary[0])
    if selection is not None:
        if not selection:
            return
        predicates.append(f"c.id IN ({','.join('?' for _ in selection)})")
        parameters.extend(selection)
    if category:
        sources = [key for key in registry if store.canonical_category(registry, key) == category]
        if not sources:
            return
        placeholders = ",".join("?" for _ in sources)
        predicates.append(f"""EXISTS (SELECT 1 FROM evidence_annotations a
            WHERE a.person=? AND a.change_id=c.id AND a.decision='confirmed'
              AND a.relevance_reviewed=1 AND a.category_key IN ({placeholders}))""")
        parameters.extend((person, *sources))
    elif status in {"partial", "complete", "irrelevant", "rereview", "conflict"}:
        predicates.append("""(EXISTS (SELECT 1 FROM evidence_annotations a WHERE a.person=? AND a.change_id=c.id)
                       OR EXISTS (SELECT 1 FROM evidence_reviews r WHERE r.person=? AND r.change_id=c.id))""")
        parameters.extend((person, person))
    clause = "WHERE " + " AND ".join(predicates) if predicates else ""
    order = "DESC" if reverse else "ASC"
    for change, provider, host, repo, number, serialized in db.execute(
        f"SELECT c.id,c.provider,c.host,c.repository,c.number,c.payload FROM changes c {clause} ORDER BY c.id {order}",
        parameters,
    ):
        payload = json.loads(serialized)
        attribution = Attribution(provider, host, payload, identities)
        if not scope_all and not attribution.involved:
            continue
        kind_label = "MR" if provider == "gitlab" else "PR"
        description = f"{host}/{repo} · {kind_label} #{number} · {payload['pull'].get('title') or 'Collected change'}"
        decisions = {}
        for item in store.annotations_for_change(db, person, change, registry):
            decisions.setdefault(item["target_id"], []).append(item)
        reviews = store.change_reviews(db, person, change)
        targets = {target.id: target for target in store.evidence_targets(change, payload)}
        # Follow the same PR, thread-with-replies, file-and-hunks order as the detail page.
        identifiers = [change]
        for target in targets.values():
            if target.kind == "thread":
                identifiers.append(target.id)
                identifiers.extend(comment_id(change, group, item["id"]) for group, item in target.source)
        identifiers.extend(target.id for target in targets.values() if target.kind in {"file", "hunk"})
        if status == "rereview" and not kind and not category:
            identifiers.extend(sorted((reviews.keys() | decisions.keys()) - targets.keys()))
        if status in {"inspected", "uninspected"}:
            inspected = db.execute("SELECT fingerprint FROM evidence_inspections WHERE person=? AND change_id=?",
                                   (person, change)).fetchone()
            fresh = inspected and inspected[0] == targets[change].fingerprint
            if (status == "inspected") != bool(fresh):
                continue
            identifiers = [change]
        if reverse:
            identifiers.reverse()
        if boundary and change == boundary[0] and boundary[1] in identifiers:
            identifiers = identifiers[identifiers.index(boundary[1]) + 1:]
        for identifier in identifiers:
            target = targets.get(identifier)
            if target is None:
                if all(word in description.casefold() for word in query):
                    yield change, identifier, description, "Unavailable target", "rereview", "Stored review retained"
                continue
            if kind and kind != target.kind and status not in {"inspected", "uninspected"}:
                continue
            human = decisions.get(target.id, [])
            if category and not any(item["effective_category"] == category and item["decision"] == "confirmed"
                                    for item in store.current_decisions(target, human)):
                continue
            state, stale = store.review_summary(target, human, reviews.get(target.id))
            if status == "conflict" and not store.decision_conflicts(target.fingerprint, human):
                continue
            if status and status not in {"inspected", "uninspected", "conflict", "rereview" if stale else state}:
                continue
            if query:
                body = f"{description}\n{searchable_source(target)}".casefold()
                if not all(word in body for word in query):
                    continue
            display_status = status if status in {"inspected", "uninspected", "conflict"} else ("rereview" if stale else state)
            yield change, target.id, description, target.kind, display_status, attribution.label(target)


def next_target(db, person, configuration, filters, change, target, *, reverse=False, selection=None):
    return next(browse(db, person, configuration, filters, boundary=(change, target),
                       reverse=reverse, selection=selection), None)


def select(name, choices, current, *, placeholder=None):
    options = f'<option value="">{text(placeholder)}</option>' if placeholder else ""
    options += "".join(
        f'<option value="{text(key)}"{" selected" if key == current else ""}>{text(label)}</option>'
        for key, label in choices.items()
    )
    return f'<select name="{name}">{options}</select>'


def stats(db, person):
    counts = dict(db.execute("SELECT status,count(*) FROM evidence_reviews WHERE person=? GROUP BY status", (person,)))
    inspections = db.execute("SELECT count(*) FROM evidence_inspections WHERE person=?", (person,)).fetchone()[0]
    return (f'{inspections} PR inspections recorded · {counts.get("complete", 0)} recorded complete · {counts.get("irrelevant", 0)} marked irrelevant · '
            f'{counts.get("partial", 0)} explicitly partial')


def render_diff(hunk):
    rows = []
    for old, new, kind, value in hunk["rows"]:
        prefix = {"addition": "+", "deletion": "-", "context": " ", "metadata": ""}[kind]
        rows.append(f'<tr class="diff-{kind}"><td>{old if old is not None else ""}</td>'
                    f'<td>{new if new is not None else ""}</td><td><code>{prefix}{text(value)}</code></td></tr>')
    notice = "<p>Truncated or incomplete hunk.</p>" if hunk["incomplete"] else ""
    return (f'{notice}<div class="diff-scroll"><table class="annotation-diff">'
            '<thead><tr><th scope="col">Old</th><th scope="col">New</th><th scope="col">Code</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def related_hunks(record, targets):
    """Match provider line positions when known and fall back to the file when they are not."""
    path = record.get("path")
    if not path:
        return []
    position = record.get("position")
    position = position if isinstance(position, dict) else {}
    old_line = position.get("old_line") or (record.get("line") if record.get("side") == "LEFT" else None)
    new_line = position.get("new_line") or (record.get("line") if record.get("side") != "LEFT" else None)
    if record.get("start_side") == "LEFT":
        old_start = record.get("start_line") or old_line
    else:
        old_start = old_line
    new_start = record.get("start_line") if record.get("start_side") != "LEFT" else None
    new_start = new_start or new_line
    def in_range(line, start, end):
        return all(isinstance(value, int) for value in (line, start, end)) and start <= line <= end

    matched, files = [], []
    for item in targets.values():
        if item.kind not in {"file", "hunk"} or path not in (item.source.get("filename"), item.source.get("previous_filename")):
            continue
        if item.kind == "file":
            files.append(item.id)
        elif any(in_range(old, old_start, old_line) or in_range(new, new_start, new_line)
                 for old, new, _, _ in item.source["rows"]):
            matched.append(item.id)
    return matched or files
