"""Profile review filters, stable navigation, and structured source rendering."""

import json
import re
from urllib.parse import urlencode

from . import annotation_store as store
from .dashboard import text
from .evidence_targets import Attribution, account_name
from .records import canonical, comment_id, opaque, saved_identities, timestamp


PAGE_SIZE = 25
REVIEW_POLICY_VERSION = 6
KINDS = {"change": "Changes", "thread": "Threads", "comment": "Comments and reviews",
         "file": "Files", "hunk": "Diff hunks"}
STATUSES = {"unreviewed": "Unreviewed", "partial": "Partial review", "complete": "Fully reviewed",
            "irrelevant": "Irrelevant", "rereview": "Needs re-review",
            "conflict": "Category conflicts", "inspected": "PR inspected", "uninspected": "PR inspection pending"}
SORTS = {"": "Review order", "recent": "Recently updated", "repository": "Repository"}
REACTION = re.compile(
    r"(?:\s|:[A-Za-z0-9_+-]+:|[\U0001F000-\U0001FAFF\u2600-\u27BF"
    r"\u200d\u20e3\ufe0e\ufe0f\U000E0020-\U000E007F]|[0-9#*]\ufe0f?\u20e3)*"
)


GITLAB_PUSH_NOTE = re.compile(r"^added [1-9]\d* commits?\b", re.IGNORECASE)
GITLAB_PUSH_COMMIT = re.compile(r"(?:<li>\s*|^\s*[*-]\s*)([a-f0-9]{7,40})(?![a-f0-9]|\s*\.\.)", re.MULTILINE)


def comment_time(record):
    return timestamp(record.get("created_at") or record.get("submitted_at"))


def observed_pushes(payload):
    """Use provider-observed push times rather than dates embedded in commits."""
    revisions = {}
    timeline = payload.get("timeline", [])
    for record in (*payload.get("commits", []), *timeline):
        if record.get("sha") and isinstance(record.get("parents"), list):
            revisions.setdefault(record["sha"], set()).add(len(record["parents"]))
    pull = payload["pull"]
    integration_commits = {pull.get("merge_commit_sha"), pull.get("squash_commit_sha")} if (
        pull.get("merged") or pull.get("state") == "merged"
    ) else set()
    pushes = set()
    for event in timeline:
        when = timestamp(event.get("created_at"))
        if not when:
            continue
        identifiers = []
        if event.get("event") in {"head_ref_force_pushed", "head_ref_pushed", "pushed", "push"}:
            branch = (pull.get("head") or {}).get("ref")
            ref = event.get("ref")
            if not ref or (branch and ref in {branch, f"refs/heads/{branch}"}):
                identifiers = [event.get("commit_id") or event.get("after")]
        elif event.get("system") and GITLAB_PUSH_NOTE.match(event.get("body") or ""):
            identifiers = GITLAB_PUSH_COMMIT.findall(event["body"])
        for identifier in filter(None, identifiers):
            matches = [sha for sha in revisions if sha.startswith(identifier)]
            if len(matches) == 1 and revisions[matches[0]] == {1} and matches[0] not in integration_commits:
                pushes.add((when, matches[0]))
    return sorted(pushes)


def later_push(record, pushes):
    commented = comment_time(record)
    original = record.get("original_commit_id") or record.get("commit_id")
    if commented:
        return next(((when, sha) for when, sha in pushes if when > commented and sha != original), None)
    return None


def labelable_discussions(payload, targets, *, attribution=None, signals=None, context=None, followups=None):
    """Keep target-authored comments with a substantive reply or verified follow-up."""
    eligible = set()
    pushes = observed_pushes(payload)
    change_id = next(item.id for item in targets.values() if item.kind == "change")
    for thread in (item for item in targets.values() if item.kind == "thread"):
        entries = [(group, record) for group, record in thread.source
                   if (not record.get("system") and (record.get("user") or {}).get("type") != "Bot"
                       and not (record.get("user") or {}).get("bot")
                       and not account_name(record).casefold().endswith("[bot]")
                       and not REACTION.fullmatch(record.get("body") or ""))]
        qualified = set()
        for index, (group, record) in enumerate(entries):
            if attribution is not None and not attribution.is_target(record):
                continue
            if signals is not None:
                signals.add("substantive_comment")
            author = account_name(record).casefold()
            identifier = comment_id(change_id, group, record["id"])
            replies = {}
            anchor_time = comment_time(record)
            for other_index, (other_group, other) in enumerate(entries):
                reply_time = comment_time(other)
                follows = reply_time > anchor_time if anchor_time and reply_time else other_index > index
                if not follows:
                    continue
                other_author = account_name(other).casefold()
                explicit = other.get("in_reply_to_id") == record["id"]
                threaded = record.get("thread_id") and record["thread_id"] == other.get("thread_id")
                if (explicit or threaded) and (not author or not other_author or author != other_author):
                    replies[comment_id(change_id, other_group, other["id"])] = reply_time
            if replies:
                qualified.add(identifier)
                if attribution is None:
                    qualified.update(replies)
                if context is not None:
                    context.update(replies)
                if signals is not None:
                    signals.add("substantive_reply")
                if followups is not None:
                    followups.extend((identifier, "substantive_reply", ref, when.isoformat() if when else None)
                                     for ref, when in replies.items())
            if push := later_push(record, pushes):
                when, sha = push
                qualified.add(identifier)
                if signals is not None:
                    signals.add("verified_non_merge_push")
                if followups is not None:
                    followups.append((identifier, "verified_non_merge_push", sha, when.isoformat()))
        if qualified:
            eligible.update(qualified)
            eligible.add(thread.id)
    return eligible


def identity_fingerprint(identities):
    return opaque(sorted(identities) if identities is not None else None)


def scan_review_eligibility(db, person, configuration=None):
    """Persist current policy decisions in short batches and reuse unchanged flags."""
    identities = saved_identities(db, person, configuration) if configuration is not None else None
    identity_key = identity_fingerprint(identities)
    cursor, scanned = "", 0
    while True:
        with db:
            db.execute("BEGIN IMMEDIATE")
            changes = db.execute("""SELECT c.id,c.provider,c.host,c.payload FROM changes c
                WHERE c.id>? AND NOT EXISTS (
                    SELECT 1 FROM profile_review_eligibility f
                    WHERE f.change_id=c.id AND f.policy_version=? AND f.person=? AND f.identity_key=?
                ) ORDER BY c.id LIMIT 32""", (cursor, REVIEW_POLICY_VERSION, person, identity_key)).fetchall()
            if not changes:
                break
            flags, proofs = [], []
            evaluated = store.now()
            for change, provider, host, raw in changes:
                payload = json.loads(raw)
                targets = {item.id: item for item in store.evidence_targets(change, payload)}
                signals = set()
                attribution = Attribution(provider, host, payload, identities) if identities is not None else None
                followups = []
                eligible = labelable_discussions(
                    payload, targets, signals=signals, attribution=attribution, followups=followups,
                )
                proofs.extend((person, change, *item) for item in followups)
                if eligible:
                    reason = "+".join(sorted(signals - {"substantive_comment"}))
                else:
                    reason = "no_substantive_target_comment" if identities is not None else "no_substantive_discussion"
                    if "substantive_comment" in signals:
                        reason = "no_qualifying_followup"
                threads = sum(targets[key].kind == "thread" for key in eligible)
                flags.append((person, change, identity_key, REVIEW_POLICY_VERSION, int(bool(eligible)), reason,
                              threads, evaluated, int("verified_non_merge_push" in signals),
                              int("substantive_reply" in signals)))
            db.executemany("DELETE FROM profile_review_followups WHERE person=? AND change_id=?",
                           ((person, change[0]) for change in changes))
            db.executemany("""INSERT OR REPLACE INTO profile_review_eligibility
                (person,change_id,identity_key,policy_version,eligible,reason,qualifying_threads,evaluated_at,
                 changes_after,discussion_after) VALUES (?,?,?,?,?,?,?,?,?,?)""", flags)
            db.executemany("INSERT OR IGNORE INTO profile_review_followups VALUES (?,?,?,?,?,?)", proofs)
            cursor = changes[-1][0]
            scanned += len(changes)
    scope = REVIEW_POLICY_VERSION, person, identity_key
    summary = db.execute("""SELECT eligible,reason,count(*) FROM profile_review_eligibility
                            WHERE policy_version=? AND person=? AND identity_key=? GROUP BY eligible,reason""",
                         scope).fetchall()
    changes_after, discussion_after = db.execute(
        """SELECT coalesce(sum(changes_after),0),coalesce(sum(discussion_after),0)
           FROM profile_review_eligibility WHERE policy_version=? AND person=? AND identity_key=?""", scope,
    ).fetchone()
    total = sum(row[2] for row in summary)
    eligible_count = sum(count for eligible, _, count in summary if eligible)
    return {
        "person": person, "policy_version": REVIEW_POLICY_VERSION, "scanned": scanned, "flagged": total,
        "eligible": eligible_count, "ineligible": total - eligible_count,
        "pending": db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] - total,
        "changes_after": changes_after, "discussion_after": discussion_after,
        "reasons": {reason: count for _, reason, count in summary},
    }


def can_label(db, change, target, *, planned=False, identities=None):
    row = db.execute("SELECT provider,host,payload FROM changes WHERE id=?", (change,)).fetchone()
    if not row:
        return False
    payload = json.loads(row[2])
    targets = {item.id: item for item in store.evidence_targets(change, payload)}
    item = targets.get(target)
    if not item:
        return False
    attribution = Attribution(*row[:2], payload, identities) if identities is not None else None
    discussions = labelable_discussions(payload, targets, attribution=attribution)
    if item.kind in {"thread", "comment"}:
        return target in discussions
    return bool(discussions) or planned


def filters_for(db, person, params):
    row = db.execute("SELECT filters FROM annotation_workspace WHERE person=?", (person,)).fetchone()
    filters = json.loads(row[0]) if row else {"scope": "profile", "kind": "thread"}
    if "filter" in params:
        filters = {name: params.get(name, [""])[0] for name in ("q", "scope", "category", "status", "kind", "sort")}
        filters["q"] = filters["q"][:200]
        filters["scope"] = "all" if filters["scope"] == "all" else "profile"
        filters["kind"] = filters["kind"] if filters["kind"] in KINDS else ""
        filters["status"] = filters["status"] if filters["status"] in STATUSES else ""
        filters["sort"] = filters["sort"] if filters["sort"] in SORTS else ""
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


def browse(db, person, configuration, filters, *, boundary=None, reverse=False, selection=None, population=None,
           row_details=None):
    registry = {entry["key"]: entry for entry in store.categories(db)}
    category = filters.get("category")
    if category:
        category = store.canonical_category(registry, category)
    scope_all = filters.get("scope") == "all" or configuration is None or selection is not None
    identities = saved_identities(db, person, configuration or {})
    kind, status = filters.get("kind"), filters.get("status")
    query = filters.get("q", "").casefold().split()
    predicates, parameters = [], []
    sort = filters.get("sort") if selection is None else ""
    sort_column = {"recent": "coalesce(julianday(updated_at),0)", "repository": "repository"}.get(sort)
    descending = reverse != (sort == "recent")
    if boundary:
        comparison = "<=" if descending else ">="
        if sort_column:
            predicates.append(f"({sort_column},c.id) {comparison} (SELECT {sort_column},id FROM changes WHERE id=?)")
        else:
            predicates.append(f"c.id {comparison} ?")
        parameters.append(boundary[0])
    if selection is not None:
        if not selection:
            return
        predicates.append(f"c.id IN ({','.join('?' for _ in selection)})")
        parameters.extend(selection)
    else:
        predicates.append("""NOT EXISTS (SELECT 1 FROM profile_review_eligibility f
            WHERE f.change_id=c.id AND f.policy_version=? AND f.person=? AND f.identity_key=?
              AND f.changes_after=0 AND f.discussion_after=0)""")
        parameters.extend((REVIEW_POLICY_VERSION, person, identity_fingerprint(identities if configuration is not None else None)))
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
    order = "DESC" if descending else "ASC"
    order_by = f"{sort_column} {order},c.id {order}" if sort_column else f"c.id {order}"
    for change, provider, host, repo, number, serialized in db.execute(
        f"SELECT c.id,c.provider,c.host,c.repository,c.number,c.payload FROM changes c {clause} ORDER BY {order_by}",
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
        discussions = labelable_discussions(payload, targets, attribution=attribution if configuration is not None else None)
        if not discussions and selection is None:
            continue
        # Follow the same PR, thread-with-replies, file-and-hunks order as the detail page.
        identifiers = [change]
        for target in targets.values():
            if target.kind == "thread":
                identifiers.append(target.id)
                identifiers.extend(comment_id(change, group, item["id"]) for group, item in target.source)
        identifiers.extend(target.id for target in targets.values() if target.kind in {"file", "hunk"})
        if status == "rereview" and not kind and not category and population is None:
            identifiers.extend(sorted((reviews.keys() | decisions.keys()) - targets.keys()))
        if status in {"inspected", "uninspected"}:
            inspected = db.execute("SELECT fingerprint FROM evidence_inspections WHERE person=? AND change_id=?",
                                   (person, change)).fetchone()
            fresh = inspected and inspected[0] == targets[change].fingerprint
            if (status == "inspected") != bool(fresh):
                continue
            identifiers = [change]
        if population is not None:
            identifiers = [identifier for identifier in identifiers if identifier in population[change]]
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
            if population is None and target.kind in {"thread", "comment"} and target.id not in discussions:
                continue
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
            if row_details is not None and change not in row_details:
                eligible = [item for item in targets.values()
                            if item.kind not in {"thread", "comment"} or item.id in discussions] if population is None else []
                reviewed = sum(
                    state in {"complete", "irrelevant"} and not stale
                    for state, stale in (store.review_summary(item, decisions.get(item.id, []), reviews.get(item.id))
                                         for item in eligible)
                )
                comments = sum(attribution.is_target(record) and bool((record.get("body") or "").strip())
                               for group in ("inline", "discussion", "reviews") for record in payload.get(group, []))
                counts = {}
                positions = {}
                for item in targets.values():
                    counts[item.kind] = counts.get(item.kind, 0) + 1
                    positions[item.id] = counts[item.kind]
                row_details[change] = {
                    "title": payload["pull"].get("title") or "Collected change", "repo": repo,
                    "path": f"{host}/{repo}", "number": f"{kind_label} #{number}",
                    "authored": attribution.authored, "commits": attribution.commits,
                    "comments": comments, "eligible": len(eligible), "reviewed": reviewed, "positions": positions,
                }
            display_status = status if status in {"inspected", "uninspected", "conflict"} else ("rereview" if stale else state)
            yield change, target.id, description, target.kind, display_status, attribution.label(target)


def next_target(db, person, configuration, filters, change, target, *, reverse=False, selection=None, population=None):
    return next(browse(db, person, configuration, filters, boundary=(change, target),
                       reverse=reverse, selection=selection, population=population), None)


def select(name, choices, current, *, placeholder=None):
    options = f'<option value="">{text(placeholder)}</option>' if placeholder else ""
    options += "".join(
        f'<option value="{text(key)}"{" selected" if key == current else ""}>{text(label)}</option>'
        for key, label in choices.items()
    )
    return f'<select name="{name}">{options}</select>'


def stats(db, person):
    counts = dict(db.execute("""SELECT status,count(*) FROM evidence_reviews JOIN changes ON id=change_id
                              WHERE person=? GROUP BY status""", (person,)))
    inspections = db.execute("""SELECT count(*) FROM evidence_inspections JOIN changes ON id=change_id
                                WHERE person=?""", (person,)).fetchone()[0]
    return {"changes": db.execute("SELECT count(*) FROM changes").fetchone()[0], "inspections": inspections, **counts}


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
