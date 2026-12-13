"""Browse collected evidence and record human decisions in local SQLite."""

from contextlib import closing
from hmac import compare_digest
from itertools import islice
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from secrets import token_urlsafe
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit

from . import annotation_store as store, review_workspace as workspace, semantic, semantic_ui
from .dashboard import ASSETS, github_link, page, render_comment, text
from .evidence import connect
from .evidence_targets import Attribution, patch_availability
from .records import comment_id, saved_identities


COMMENT_GROUPS = {"inline": "Inline comment", "reviews": "Review", "discussion": "Discussion comment"}
REVIEW_LABELS = {
    "unreviewed": "Not yet reviewed", "partial": "Partially reviewed",
    "complete": "Fully reviewed", "irrelevant": "Irrelevant",
}
PAGE_SIZE = 30
ASSET_FILES = {
    "/assets/annotation.js": ("annotation.js", "text/javascript; charset=utf-8"),
    "/assets/profile.css": ("profile.css", "text/css; charset=utf-8"),
    "/assets/fonts/pixelify-sans.ttf": ("fonts/pixelify-sans.ttf", "font/ttf"),
}


def get_change(db, change_id):
    row = db.execute(
        "SELECT provider,host,repository,number,payload FROM changes WHERE id=?", (change_id,),
    ).fetchone()
    if row:
        provider, host, repository, number, payload = row
        return provider, host, repository, number, json.loads(payload)


def workspace_page(title, intro, content):
    return page(title, intro, content, asset_prefix="/", site_label="Evidence annotations")


def plan_population(plan, selection):
    if not plan:
        return None
    return {change: plan["targets"][change] for change in selection}


def landing_location(**params):
    return "/" + ("?" + urlencode(params) if params else "")


def page_cursor(value):
    parts = value.split(":")
    return tuple(parts) if len(parts) == 2 and all(store.DIGEST.fullmatch(part) for part in parts) else None


def landing_url(filters):
    return landing_location(**filters.get("page", {}))


def landing_overview(db, person, plan, selection):
    def metric(label, count, total=None):
        value = f"{count:,}" if total is None else f"{count:,} / {total:,}"
        bar = (f'<progress aria-label="{label}" value="{count}" max="{total}"></progress>' if total else "")
        return f'<div class="landing-metric"><dt>{label}</dt><dd>{value}{bar}</dd></div>'

    breakdown = ""
    if plan:
        membership = plan_population(plan, selection)
        total = sum(map(len, membership.values()))
        reviewed = sum(
            review["fingerprint"] == membership[change][target]["fingerprint"]
            and review["status"] in {"complete", "irrelevant"}
            for change in selection for target, review in store.change_reviews(db, person, change).items()
            if target in membership[change]
        )
        metrics = metric("Frozen changes", len(selection)) + metric("Evidence targets reviewed", reviewed, total)
    else:
        stats = workspace.stats(db, person)
        completed, irrelevant, partial = (stats.get(key, 0) for key in ("complete", "irrelevant", "partial"))
        metrics = (metric("Change inspections", stats["inspections"], stats["changes"])
                   + metric("Evidence targets reviewed", completed + irrelevant))
        breakdown = (f'<p>Completed <strong>{completed:,}</strong> · Irrelevant <strong>{irrelevant:,}</strong>'
                     f' · Partial <strong>{partial:,}</strong></p>')
    return f'<section class="landing-overview" aria-label="Review coverage"><dl>{metrics}</dl>{breakdown}</section>'


def landing_filters(filters, registry, plan):
    fields = {"q": filters.get("q", ""), "kind": filters.get("kind", ""), "status": filters.get("status", ""),
              "scope": filters.get("scope", "profile"), "category": filters.get("category", ""), "sort": filters.get("sort", "")}
    names = {"q": fields["q"], "status": workspace.STATUSES.get(fields["status"]),
             "scope": "All collected evidence" if fields["scope"] == "all" else None,
             "category": registry.get(fields["category"]), "sort": workspace.SORTS.get(fields["sort"]) if fields["sort"] else None}
    chips = []
    for key, label in names.items():
        if label:
            link = landing_location(filter=1, **{**fields, key: ""})
            chips.append(f'<a href="{text(link)}" aria-label="Remove filter {text(label)}">{text(label)} ×</a>')
    advanced = (
        '<details class="landing-advanced"><summary>More filters</summary><div>'
        f'<label>Scope {workspace.select("scope", {"profile": "Target profile", "all": "All collected evidence"}, fields["scope"])}</label>'
        f'<label>Confirmed category {workspace.select("category", registry, fields["category"], placeholder="All categories")}</label>'
        '</div></details>' if not plan else f'<input type="hidden" name="scope" value="{text(plan["scope"])}">'
    )
    controls = "" if plan else (
        f'<label>Evidence type {workspace.select("kind", workspace.KINDS, fields["kind"], placeholder="All types")}</label>'
        f'<label>Review status {workspace.select("status", workspace.STATUSES, fields["status"], placeholder="All statuses")}</label>'
        f'<label>Sort {workspace.select("sort", workspace.SORTS, fields["sort"])}</label>'
    )
    return (
        '<form class="annotation-form landing-filters" action="/" method="get"><input type="hidden" name="filter" value="1">'
        f'<label class="landing-search">Search <input name="q" type="search" value="{text(fields["q"])}" '
        f'placeholder="Search discussions and diffs"></label>{controls}{advanced}<button>Apply</button></form>'
        + (f'<nav class="landing-chips" aria-label="Active filters">{"".join(chips)}</nav>' if chips else "")
    )


def landing_rows(results, metadata, plan, *, changes_only=False):
    if not results:
        return "<p>No matching changes or evidence.</p>"
    items = []
    for change, target, label, kind, status, _ in results:
        row = metadata.get(change)
        if row:
            title = text(row["title"])
            identity = (f'<details class="landing-repository"><summary>{text(row["repo"].rsplit("/", 1)[-1])} · '
                        f'{text(row["number"])}</summary><span>{text(row["path"])}</span></details>')
            role = "Authored" if row["authored"] else "Committed" if row["commits"] else ""
            comments = row["comments"]
            participation = " · ".join(filter(None, (role, f"{comments} comment{'s' if comments != 1 else ''}" if comments else "")))
        else:
            title, identity, participation = text(label.split(" · ")[-1]), "", ""
        evidence = {"thread": "Thread", "comment": "Comment", "file": "File", "hunk": "Hunk"}.get(kind)
        if evidence and row:
            evidence = f'{evidence} {row["positions"][target]}'
        else:
            evidence = evidence or ("Change" if kind == "change" else kind)
        state = text(workspace.STATUSES.get(status, status))
        progress = (f'{row["reviewed"]} / {row["eligible"]}' if row and row["eligible"] else "—")
        judgments = f'<td>{state}</td><td>{progress}</td>' if not plan else ""
        evidence_cell = "" if changes_only else f'<td>{text(evidence)}</td>'
        items.append(
            f'<tr><td><a class="landing-title" href="{text(workspace.location(change, target))}">{title}</a>{identity}</td>'
            f'{evidence_cell}<td>{text(participation or "—")}</td>{judgments}<td aria-hidden="true">›</td></tr>'
        )
    headings = '<th scope="col">Status</th><th scope="col">Change progress</th>' if not plan else ""
    evidence_heading = "" if changes_only else '<th scope="col">Evidence</th>'
    return (f'<table class="landing-results"><thead><tr><th scope="col">Change</th>{evidence_heading}'
            f'<th scope="col">Target contributions</th>{headings}<td></td></tr></thead><tbody>{"".join(items)}</tbody></table>')


def index_page(db, person, configuration, filters, boundary, token, selection=None, plan=None, *,
               reverse=False, coverage=False, position_key=None):
    population = plan_population(plan, selection)
    registry = ({entry["key"]: entry["label"] for entry in store.categories(db) if not entry["merged_into"]}
                if not plan else {})
    metadata = {}
    results = [] if coverage else list(islice(
        workspace.browse(db, person, configuration, filters, boundary=boundary, reverse=reverse,
                         selection=selection, population=population, row_details=metadata), PAGE_SIZE + 1))
    visible = results[:PAGE_SIZE]
    if reverse:
        visible.reverse()
    links = []
    if visible:
        if (reverse and len(results) > PAGE_SIZE) or (boundary and not reverse):
            links.append(f'<a rel="prev" href="{text(landing_location(before=":".join(visible[0][:2])))}">Previous page</a>')
        if (not reverse and len(results) > PAGE_SIZE) or (reverse and boundary):
            links.append(f'<a rel="next" href="{text(landing_location(after=":".join(visible[-1][:2])))}">Next page</a>')
    if boundary:
        links.insert(0, '<a href="/">First page</a>')
    pagination = f'<nav class="landing-pagination" aria-label="Evidence pages">{"".join(links)}</nav>' if links else ""
    last = db.execute("SELECT change_id,target_id FROM annotation_workspace WHERE person=?", (position_key or person,)).fetchone()
    resume = False
    if last and all(last) and not any(filters.get(key) for key in ("q", "status", "category")):
        if population is not None:
            resume = last[1] in population.get(last[0], {})
        else:
            identities = saved_identities(db, person, configuration) if configuration is not None else None
            resume = workspace.can_label(db, *last, identities=identities)
    start = visible[0][:2] if visible else None
    if coverage or boundary:
        first = next(workspace.browse(db, person, configuration, filters, selection=selection, population=population), None)
        start = first[:2] if first else None
    primary = (f'<a class="landing-primary" href="{text(workspace.location(*(last if resume else start)))}">'
               f'{"Resume review" if resume else "Start review"}</a>' if resume or start else "")
    queues = {"unreviewed": ("Unreviewed", "thread"), "rereview": ("Needs re-review", ""),
              "conflict": ("Category conflicts", "")}
    active_queue = filters.get("status") if not coverage and not plan else None
    routine_nav = ""
    if not plan:
        queue_links = []
        for key, (label, kind) in queues.items():
            active = ' aria-current="page"' if key == active_queue else ""
            link = text(landing_location(filter=1, scope="profile", kind=kind, status=key))
            exact = (active and not boundary and len(results) <= PAGE_SIZE and not filters.get("q")
                     and not filters.get("category") and filters.get("scope") == "profile" and filters.get("kind") == kind)
            count = f'<span class="landing-queue-count">{len(results):,}</span>' if exact else ""
            queue_links.append(f'<a href="{link}"{active}>{label}{count}</a>')
        routine_nav = ('<details open><summary>Review queues</summary>' + "".join(queue_links)
                       + '<a href="/suggestions">Machine suggestions</a></details>')
    sidebar = (
        f'<details class="landing-sidebar" data-landing-sidebar data-token="{token}"'
        + (' open' if review_layout(db, person)["app-sidebar"] == "on" else '') + '>'
        '<summary title="Toggle application navigation">Menu</summary>'
        f'<nav aria-label="Application"><a href="{text(landing_url(filters))}"'
        + ('' if coverage or active_queue in queues else ' aria-current="page"') + '>Evidence</a>'
        f'{routine_nav}<a href="/categories">{"Frozen categories" if plan else "Categories"}</a>'
        f'<a href="/?view=coverage"{" aria-current=page" if coverage else ""}>Coverage</a></nav>'
        '<p data-landing-message role="status"></p></details>'
    )
    unavailable = 0
    if filters.get("status") == "rereview":
        unavailable = db.execute("""SELECT count(*) FROM (
            SELECT change_id,target_id FROM evidence_annotations WHERE person=?
            UNION SELECT change_id,target_id FROM evidence_reviews WHERE person=?
        ) refs LEFT JOIN changes c ON c.id=refs.change_id WHERE c.id IS NULL""", (person, person)).fetchone()[0]
    missing = f'<p>{unavailable} reviewed targets belong to changes unavailable in this database.</p>' if unavailable else ""
    listing = "" if coverage else (
        landing_filters(filters, registry, plan) + missing
        + landing_rows(visible, metadata, plan, changes_only=filters.get("kind") == "change") + pagination
    )
    undo = (f'<form class="annotation-form" action="/review/undo" method="post"><input type="hidden" name="token" value="{token}">'
            '<button>Undo last review action</button></form>') if not coverage else ""
    return workspace_page(
        "Review coverage" if coverage else "Collected evidence", "",
        '<script src="/assets/annotation.js" defer></script>'
        f'<div class="evidence-landing">{sidebar}<section class="landing-content" aria-label="Evidence workspace">'
        f'<div class="landing-heading"><p>{"Held-out review" if plan else "Profile"} · {text(person)}</p>{primary}</div>'
        f'{landing_overview(db, person, plan, selection)}{listing}{undo}</section></div>',
    )


def category_preferences(db, person, registry):
    def active(ids):
        result = []
        for key in ids:
            key = store.canonical_category(registry, key)
            if key in registry and not registry[key]["archived"] and key not in result:
                result.append(key)
        return result

    row = db.execute("SELECT value FROM dataset_metadata WHERE key=?", ("review-pins:" + person,)).fetchone()
    pins = active(json.loads(row[0])) if row else []
    recent = active(key for (key,) in db.execute(
        """SELECT category_key FROM evidence_annotations WHERE person=? AND decision!='unreviewed'
           ORDER BY updated_at DESC LIMIT 50""", (person,),
    ))[:8]
    return {"pins": pins, "recent": recent}


def update_category_pin(db, person, category, pinned):
    with db:
        db.execute("BEGIN IMMEDIATE")
        registry = store.category_registry(db)
        if category not in registry or registry[category]["archived"]:
            raise ValueError("This category is no longer active.")
        pins = category_preferences(db, person, registry)["pins"]
        if pinned and category not in pins:
            pins.append(category)
        elif not pinned and category in pins:
            pins.remove(category)
        db.execute("INSERT OR REPLACE INTO dataset_metadata VALUES (?,?)",
                   ("review-pins:" + person, json.dumps(pins)))
    return pins


REVIEW_LAYOUT_DEFAULTS = {"queue-wide": "on", "queue-narrow": "off", "queue-width": "224", "hints": "on", "app-sidebar": "on"}


def review_layout(db, person):
    prefix = f"review-layout:{person}:"
    return {
        **REVIEW_LAYOUT_DEFAULTS,
        **{key[len(prefix):]: value for key, value in db.execute(
            "SELECT key,value FROM dataset_metadata WHERE substr(key,1,?)=?",
            (len(prefix), prefix),
        ) if key[len(prefix):] in REVIEW_LAYOUT_DEFAULTS},
    }


def detail_page(db, person, change_id, change, token, *, configuration=None, focus=None, filters=None, selection=None, plan=None, full_view=False):
    provider, host, repository, number, payload = change
    pull = payload["pull"]
    identities = saved_identities(db, person, configuration or {})
    attribution = Attribution(provider, host, payload, identities)
    filters = filters or {"scope": "profile"}
    kind = "MR" if provider == "gitlab" else "PR"
    registry = plan["registry"] if plan else store.category_registry(db)
    definitions = {key: store.definition_fingerprint(entry) for key, entry in registry.items()}
    preferences = category_preferences(db, person, registry) if not plan else None
    targets = {target.id: target for target in store.evidence_targets(change_id, payload)}
    decisions = {}
    for item in store.get_annotations(db, person, change_id):
        decisions.setdefault(item["target_id"], []).append(item)
    reviews = store.change_reviews(db, person, change_id)
    context, followups = set(), []
    discussions = workspace.labelable_discussions(
        payload, targets, attribution=attribution if configuration is not None else None,
        context=context, followups=followups if not plan else None,
    )
    if not discussions and selection is None:
        return workspace_page(
            "Change excluded from labeling", "",
            '<p>No substantive discussion with a reply or verified follow-up edit.</p>'
            '<p><a href="/">Browse labelable changes</a></p>',
        )
    source_targets = targets
    population = plan_population(plan, selection)
    if plan:
        targets = {key: item for key, item in targets.items() if key in population[change_id]}
        discussions = set(targets)
        context = {key for key, item in source_targets.items() if item.kind == "comment" and key not in targets}
    else:
        targets = {key: item for key, item in targets.items()
                   if item.kind not in {"thread", "comment"} or key in discussions}
    focused = focus if focus in targets else next(iter(targets), None)
    if focused is None:
        return workspace_page("No frozen targets", "", '<p><a href="/">Browse the review queue</a></p>')
    if plan:
        decisions = {focused: decisions.get(focused, [])}
        reviews = {focused: reviews[focused]} if focused in reviews else {}

    suggestions = semantic_ui.detail_suggestions(
        db, person, change_id, {focused: targets[focused]} if focus in targets else targets, token, decisions,
    ) if selection is None else {}
    previous = workspace.next_target(db, person, configuration, filters, change_id, focused,
                                     reverse=True, selection=selection, population=population)
    following = workspace.next_target(db, person, configuration, filters, change_id, focused,
                                      selection=selection, population=population)
    navigation = [
        f'<a href="{text(workspace.location(*item[:2]))}" data-review-nav="{key}">{label}</a>'
        for item, label, key in ((previous, "Previous evidence", "previous"),
                                 (following, "Next evidence", "next")) if item
    ]
    pr_filters = {**filters, "kind": "change", "status": "", "q": "", "category": ""}
    next_pr = workspace.next_target(db, person, configuration, pr_filters, change_id, change_id,
                                    selection=selection, population=population)
    if next_pr:
        navigation.append(f'<a href="/changes/{next_pr[0]}">Next PR or MR</a>')
    inspected = db.execute("SELECT fingerprint FROM evidence_inspections WHERE person=? AND change_id=?",
                           (person, change_id)).fetchone()
    inspection = ("PR inspected" if kind == "PR" else "MR inspected") if inspected else "Inspection pending"
    if inspected and inspected[0] != source_targets[change_id].fingerprint:
        inspection = "Source changed since inspection"
    completed = sum(store.review_summary(item, decisions.get(item.id, []), reviews.get(item.id))[0]
                    in {"complete", "irrelevant"} for item in targets.values())
    progress = "" if plan else f'<p>{text(inspection)} · {completed}/{len(targets)} evidence targets reviewed</p>'
    nav = ('<nav class="annotation-navigation">' + " · ".join(navigation) + '</nav>'
           f'{progress}'
           f'<form class="annotation-form" action="/changes/{change_id}" method="post">'
           f'<input type="hidden" name="token" value="{token}"><input type="hidden" name="target" value="{change_id}">'
           f'<input type="hidden" name="fingerprint" value="{source_targets[change_id].fingerprint}">'
           '<button name="move" value="inspect">Mark change inspected</button></form>'
           f'<form id="review-undo" action="/review/undo" method="post">'
           f'<input type="hidden" name="token" value="{token}"></form>')

    def form(target, *, editable=True, pane=False):
        items = decisions.get(target.id, [])
        status, stale = store.review_summary(target, items, reviews.get(target.id))
        conflict = store.decision_conflicts(target.fingerprint, items)
        hidden = (f'<input type="hidden" name="token" value="{token}">'
                  f'<input type="hidden" name="target" value="{target.id}">'
                  f'<input type="hidden" name="revision" value="{store.review_revision(items, reviews.get(target.id))}">'
                  f'<input type="hidden" name="fingerprint" value="{target.fingerprint}">')
        action = f'/changes/{change_id}'
        existing = []
        for item in items:
            key = item["category_key"]
            changed = " · source changed or unverified" if item["fingerprint"] != target.fingerprint else ""
            if not item["relevance_reviewed"] or item["definition_stale"] or item["redirect_stale"]:
                changed += " · category meaning needs review"
            if item["effective_category"] in conflict:
                changed += " · conflicting merged decisions"
            location = f'<p>Source location · {text(item["location"])}</p>' if item["location"] else ""
            note = f'<p>{text(item["note"])}</p>' if item["note"] else ""
            decision = "not yet reviewed" if item["decision"] == "unreviewed" else item["decision"]
            position = f' · position: {text(item["position"])}' if item["position"] else ""
            editor = ""
            if editable and pane:
                decision_options = workspace.select("decision", {
                    "confirmed": "Relevant", "rejected": "Irrelevant to category", "unreviewed": "Unreviewed",
                }, item["decision"])
                position_options = workspace.select("position", {
                    "": "Unspecified", "supports": "Supports", "challenges": "Challenges", "mixed": "Mixed",
                }, item["position"])
                editor = (
                    f'<details><summary>Edit {text(item["label"])}</summary>'
                    f'<p>{text(registry.get(key, {}).get("description"))}</p>'
                    f'<form class="annotation-form" data-review-form action="{action}" method="post">{hidden}'
                    f'<input type="hidden" name="category" value="{text(key)}">'
                    f'<input type="hidden" name="definitions" value="{text(json.dumps({key: definitions.get(key)}))}">'
                    f'<label>Relevance {decision_options}</label>'
                    f'<label>Notes <textarea name="note" rows="2">{text(item["note"])}</textarea></label>'
                    f'<label>Source location <input name="location" value="{text(item["location"])}"></label>'
                    f'<label>Position {position_options}</label>'
                    '<button name="metadata" value="edit">Save category decision</button></form></details>'
                )
            existing.append(f'<li>{text(item["label"])} · {decision}{position}{changed}{location}{note}{editor}</li>')
        labels = f'<ul class="annotation-decisions">{"".join(existing)}</ul>' if existing else ""
        if not editable:
            return f'<p class="attribution">{text(attribution.label(target))} · reply context</p>{labels}'
        if not pane:
            if plan:
                return f'<p><a href="{text(workspace.location(change_id, target.id))}">Review this evidence</a></p>'
            label = "Needs re-review" if stale else REVIEW_LABELS[status]
            return (f'<p class="attribution">{text(attribution.label(target))}</p>'
                    f'<p>{label} · <a href="{text(workspace.location(change_id, target.id))}">Review this evidence</a></p>')
        assigned = {item["category_key"] for item in items}
        options = []
        for entry in sorted(registry.values(), key=lambda item: (item["label"].casefold(), item["key"])):
            key = entry["key"]
            if entry["archived"] and (plan or key not in assigned):
                continue
            aliases = ", ".join(entry["aliases"])
            pin = (f'<button type="button" data-pin-category="{text(key)}" '
                   f'aria-label="Pin {text(entry["label"])}" aria-pressed="false">Pin</button>'
                   if preferences is not None and not entry["archived"] else "")
            options.append(
                f'<div data-category-option data-category-name="{text(entry["label"])}">'
                f'<label><input type="checkbox" name="category" value="{text(key)}">{text(entry["label"])}</label>'
                f'{pin}<details class="category-definition"><summary aria-label="Definition of {text(entry["label"])}" '
                f'title="Show definition">ⓘ</summary><small>{text(entry["description"])}</small>'
                + (f'<small>Aliases · {text(aliases)}</small>' if aliases else "") + "</details></div>"
            )
        quick = (
            f'<div data-category-shortcuts data-preferences="{text(json.dumps(preferences))}">'
            '<div data-pinned-categories></div><div data-recent-categories></div></div>'
            if preferences is not None else ""
        )
        statuses = "".join(
            f'<option value="{state}"{" selected" if state == status else ""}>{label}</option>'
            for state, label in REVIEW_LABELS.items()
        )
        warning = " · decisions need re-review" if stale else ""
        exhaustive = ""
        if plan:
            snapshot = "Exhaustive review recorded" if store.exhaustive_current(
                target.fingerprint, items, reviews.get(target.id), plan["taxonomy"]
            ) else "Exhaustive review pending"
            exhaustive = (
                f'<p>{snapshot}. Record an exhaustive review only after checking every category in this plan.'
                ' Unassigned categories will count as irrelevant.</p>'
                '<button name="exhaustive" value="1">Record exhaustive review</button>'
            )
        machine = suggestions.get(target.id, "")
        saved_labels = " · ".join(f'{item["label"]} ({item["decision"]})' for item in items)
        return (
            (f'<details class="review-options"><summary class="saved-category-summary" title="{text(saved_labels)}">'
             f'Saved · {text(saved_labels)}</summary>{labels}</details>' if labels else "")
            + (f'<details class="review-options"><summary>Machine suggestions</summary>{machine}</details>' if machine else "")
            + '<details class="review-options"><summary>Evidence review status</summary>'
            f'<form id="review-disposition" class="annotation-form" data-review-form action="{action}" method="post">{hidden}'
            f'<label>Evidence review <select name="review">{statuses}</select></label>'
            f'<button>Save review</button>{exhaustive}</form></details>'
            f'<form id="review-categories" class="annotation-form" data-review-form action="{action}" method="post">{hidden}'
            f'<div class="category-toolbar"><p class="review-state">{REVIEW_LABELS[status]}{warning}</p>'
            '<label><span class="review-sr-only">Search categories</span>'
            '<input type="search" placeholder="Search categories" data-category-search></label>'
            '<div class="selected-categories" aria-label="Selected draft categories" data-selected-categories hidden></div></div>'
            + (f'<details class="review-options"><summary>Pinned and recent</summary>{quick}</details>' if quick else "")
            + '<details class="review-options" data-review-metadata><summary>Category actions and notes</summary>'
            + ('<label>New category <input name="new_category" maxlength="80"></label>'
               '<p data-duplicate-category role="status"></p>' if not plan else "") +
            f'<input type="hidden" name="definitions" value="{text(json.dumps(definitions))}">'
            '<label><input type="checkbox" name="replace_note"> Clear existing notes if blank</label>'
            '<label>Notes <textarea name="note" rows="2"></textarea></label>'
            '<label><input type="checkbox" name="replace_location"> Clear existing source locations if blank</label>'
            '<label>Source location <input name="location" placeholder="e.g. new lines 34–40"></label>'
            '<label><input type="checkbox" name="replace_position"> Clear existing positions if unspecified</label>'
            '<label>Position <select name="position"><option value="">Unspecified</option>'
            '<option value="supports">Supports</option><option value="challenges">Challenges</option>'
            '<option value="mixed">Mixed</option></select></label>'
            '<div class="annotation-actions">'
            '<button name="decision" value="confirmed">Confirm relevance</button>'
            '<button name="decision" value="rejected">Reject relevance</button>'
            '<button name="decision" value="unreviewed">Mark unreviewed</button>'
            '</div></details>'
            f'<fieldset class="annotation-category-options"><legend class="review-sr-only">Categories</legend>{"".join(options)}</fieldset></form>'
        )


    threads, focus_thread, focused_hunks = [], "", set()
    hunk_discussions = {}
    commit_urls = {item["sha"]: item.get("html_url") for item in payload.get("commits", []) if item.get("sha")}
    commit_urls.update({item["sha"]: item["html_url"] for item in payload.get("timeline", [])
                        if item.get("sha") and item.get("html_url")})
    for index, target in enumerate((item for item in targets.values() if item.kind == "thread"), 1):
        comments = []
        members = {comment_id(change_id, group, record["id"]) for group, record in target.source}
        is_focus = focused == target.id or focused in members
        for group, record in sorted(target.source, key=lambda member: member[1].get("created_at")
                                    or member[1].get("submitted_at") or ""):
            identifier = comment_id(change_id, group, record["id"])
            if identifier not in discussions and identifier not in context:
                continue
            related = workspace.related_hunks(record, targets)
            for diff in related:
                hunk_discussions.setdefault(diff, []).append(identifier)
                if is_focus and (focused == target.id or focused == identifier) and targets[diff].kind == "hunk":
                    focused_hunks.add(diff)
            links = ("<p>Related patch · " + " · ".join(
                f'<a data-related-diff href="#evidence-{diff}">{text(targets[diff].source["filename"])}</a>' for diff in related
            ) + "</p>") if related else ""
            highlight = " target-contribution" if attribution.is_target(record) else ""
            comments.append(
                f'<section class="panel{highlight}" id="evidence-{identifier}">'
                f'{render_comment(record, COMMENT_GROUPS[group], source_label="Open original comment")}'
                f'{links}{form(source_targets[identifier], editable=identifier in discussions)}</section>'
            )
        reasons = []
        if is_focus and not plan:
            for origin, trigger, reference, when in followups:
                if origin not in members or (focused in members and origin != focused):
                    continue
                stamp = f" · {text(when)}" if when else ""
                if trigger == "substantive_reply":
                    reasons.append(f'<a href="#evidence-{reference}">Substantive reply</a>{stamp}')
                else:
                    commit = github_link(commit_urls.get(reference), f"Commit {reference[:12]}")
                    reasons.append(f"Verified non-merge push · {commit}{stamp}")
        proof = ""
        if reasons:
            entries = "".join(f"<li>{reason}</li>" for reason in dict.fromkeys(reasons))
            explanation = ("<p>Push timing establishes sequence. A push may touch unrelated code.</p>"
                           if any("Verified non-merge push" in reason for reason in reasons) else "")
            proof = f'<div class="review-qualification"><h4>Why this discussion qualified</h4><ul>{entries}</ul>{explanation}</div>'
        thread = (f'<section class="panel" id="evidence-{target.id}"><h3>Thread {index}</h3>'
                  f'{proof}{form(target)}{"".join(comments)}</section>')
        if is_focus and not full_view:
            focus_thread = thread
        else:
            threads.append(thread)
    patches = []
    hunks_by_file = {}
    for target in targets.values():
        if target.kind == "hunk":
            hunks_by_file.setdefault(target.source["file_id"], []).append(target)
    for target in (item for item in targets.values() if item.kind == "file"):
        item = target.source
        name, old_name = item["filename"], item.get("previous_filename")
        title = f"{old_name} → {name}" if old_name and old_name != name else name
        hunks = hunks_by_file.get(target.id, [])
        availability = patch_availability(item, [hunk.source for hunk in hunks])
        sections = []
        for hunk in hunks:
            links = " · ".join(f'<a href="#evidence-{comment}">Related comment {index}</a>'
                               for index, comment in enumerate(hunk_discussions.get(hunk.id, []), 1))
            sections.append(f'<section class="panel" id="evidence-{hunk.id}">'
                            f'<h4><code>{text(hunk.source["header"])}</code></h4>'
                            f'{workspace.render_diff(hunk.source)}{links}{form(hunk)}</section>')
        raw = ""
        if not hunks and item.get("patch"):
            raw = f'<pre>{text(item["patch"])}</pre>'
        links = " · ".join(f'<a href="#evidence-{comment}">Related comment {index}</a>'
                           for index, comment in enumerate(hunk_discussions.get(target.id, []), 1))
        patches.append(
            f'<section class="panel" id="evidence-{target.id}"><h3>{text(title)}</h3>'
            f'<p>{text(availability)}</p>{links}{form(target)}{raw}{"".join(sections)}</section>'
        )
    unavailable = (decisions.keys() | reviews.keys()) - source_targets.keys()
    orphaned = ""
    if unavailable:
        retained = [
            f'<li><code>{text(key)}</code> · '
            f'{text(", ".join(item["label"] + " (" + item["decision"] + ")" for item in decisions.get(key, [])))}'
            '</li>'
            for key in sorted(unavailable)
        ]
        orphaned = f'<h2>Unavailable evidence</h2><ul>{"".join(retained)}</ul>'
    discussion = '<h2>Discussion threads</h2>' + "".join(threads) if threads else ""
    related_preview = ""
    if focus_thread:
        preview = "".join(
            f'<h4>{text(targets[key].source["filename"])}</h4>{workspace.render_diff(targets[key].source)}'
            for key in sorted(focused_hunks)
        )
        related_preview = (
            f'<details class="panel" id="review-related-diff"><summary>Provider-linked diff</summary>{preview}'
            '<p>Provider patches may be incomplete. Line authorship is unverified.</p></details>'
            if preview else '<p>No provider-linked hunk available for this target.</p>'
        )
    commit_items = "".join(
        f'<li>{github_link(item.get("html_url"), item.get("sha", "")[:12])} · '
        f'{text(item.get("commit", {}).get("message", "").splitlines()[0] if item.get("commit", {}).get("message") else "")}</li>'
        for item in payload.get("commits", [])
    )
    commit_list = f'<details><summary>Commit history</summary><ul>{commit_items}</ul></details>' if commit_items else ""
    whole_change = (
        f'<section class="panel" id="evidence-{change_id}"><h2>Change description</h2>'
        f'<p>{github_link(pull.get("html_url"), "Open original change")}</p>'
        f'<pre>{text(pull.get("body") or "No description recorded.")}</pre>'
        f'{form(targets[change_id]) if change_id in targets else ""}</section>{discussion}'
        f'<h2>Code diffs</h2>{"".join(patches) or "<p>No diffs recorded.</p>"}{commit_list}{orphaned}'
    )
    evidence_body = whole_change
    if focus_thread:
        full_link = text(workspace.location(change_id, focused).replace("#", "&view=full#", 1))
        evidence_body = (
            f'{focus_thread}{related_preview}<details class="review-full-change">'
            f'<summary>Full change context</summary><p><a href="{full_link}">Open full-change view</a></p>'
            f'{whole_change}</details>'
        )
    previous_action = (f'<a href="{text(workspace.location(*previous[:2]))}" data-review-nav="previous">'
                       'Previous</a>' if previous else '<span>Start of queue</span>')
    nearby = list(islice(workspace.browse(db, person, configuration, filters, boundary=(change_id, focused),
                                         selection=selection, population=population), 5))
    queue_items = "".join(
        f'<li><a href="{text(workspace.location(*item[:2]))}">{text(item[2])}</a><br>'
        f'<small>{text(workspace.KINDS.get(item[3], item[3]))}</small></li>' for item in nearby
    )
    upcoming = f'<ol aria-label="Upcoming evidence">{queue_items}</ol>' if queue_items else ""
    position = next((index + 1 for index, key in enumerate(targets) if key == focused), 1)
    pane = form(targets[focused], pane=True)
    back_to_evidence = text(landing_url(filters))
    workspace_body = (
        f'<div class="review-workspace" data-review-target="{focused}" '
        f'data-review-layout="{text(json.dumps(review_layout(db, person)))}">'
        '<div class="review-tools"><button type="button" data-toggle-queue aria-controls="review-queue" aria-expanded="true">'
        'Queue</button><button type="button" data-toggle-hints aria-controls="review-hint" aria-expanded="true">Hints</button>'
        '<button type="button" data-shortcut-help aria-label="Keyboard help" title="Keyboard help">?</button></div>'
        '<aside id="review-queue" class="review-queue" aria-label="Review queue">'
        '<label class="queue-size">Queue width <input data-queue-size type="range" min="144" max="360" value="224"></label>'
        f'<div class="review-queue-content" tabindex="0"><p><a href="{back_to_evidence}">Browse and filter queue</a></p>'
        f'{nav}{upcoming}</div></aside>'
        f'<section class="review-evidence" aria-label="Evidence" tabindex="0">{evidence_body}</section>'
        '<aside class="review-annotation" aria-label="Annotation">'
        '<header class="review-editor-header"><div>'
        f'<h2>Annotate {text(targets[focused].kind)}</h2><span>Target {position} / {len(targets)}</span></div>'
        '<p id="review-hint">Label concept relevance. Use Position to record support or criticism.</p></header>'
        f'<div class="review-editor" tabindex="0">{pane}</div>'
        '<div class="review-actions" aria-label="Review actions">'
        '<p data-save-status role="status" aria-live="polite"></p>'
        '<button type="button" data-retry-review hidden>Retry save</button>'
        f'{previous_action}'
        '<button form="review-categories" name="decision" value="continue">Confirm and continue</button>'
        '<div class="review-secondary">'
        '<button form="review-disposition" name="move" value="skip">Defer</button>'
        '<button form="review-disposition" name="move" value="irrelevant">Mark irrelevant</button>'
        '<button form="review-undo" aria-label="Undo last review action">Undo</button>'
        '<button type="button" data-open-diff>Related diff</button></div></div></aside></div>'
        '<dialog data-shortcuts><h2>Keyboard shortcuts</h2>'
        '<dl><dt>J / K</dt><dd>Next / previous evidence</dd>'
        '<dt>1–9</dt><dd>Toggle a numbered category</dd><dt>/</dt><dd>Find categories</dd>'
        '<dt>Enter</dt><dd>Confirm and continue</dd><dt>S</dt><dd>Defer (skip)</dd>'
        '<dt>X</dt><dd>Mark irrelevant</dd><dt>U</dt><dd>Undo last review action</dd>'
        '<dt>D</dt><dd>Show related diff</dd><dt>N</dt><dd>Notes</dd>'
        '<dt>?</dt><dd>Open this help</dd></dl>'
        '<label><input type="checkbox" data-enable-shortcuts checked> Enable shortcuts</label>'
        '<form method="dialog"><button autofocus>Close</button></form></dialog>'
    )
    return workspace_page(
        f'{kind} #{number} · {pull.get("title") or "Untitled change"}',
        f'<p class="breadcrumb"><a href="{back_to_evidence}">Collected evidence</a> · {text(host)}/{text(repository)}</p>',
        '<script src="/assets/annotation.js" defer></script>'
        '<dialog data-draft-guard><p>Save your changes before leaving this evidence?</p>'
        '<form method="dialog"><button value="save">Save</button><button value="discard">Discard</button>'
        '<button value="stay" autofocus>Stay</button></form></dialog>' + workspace_body,
    )


def categories_page(db, selected, token, *, show_matches=True, back="/"):
    registry = {entry["key"]: entry for entry in store.categories(db)}
    entry = registry.get(selected, {})
    items = "".join(
        f'<li><a href="/categories?{text(urlencode({"key": key}))}">{text(item["label"])}</a>'
        f'{" · archived" if item["archived"] else ""}'
        f'{" · merged into " + text(registry[item["merged_into"]]["label"]) if item["merged_into"] in registry else ""}'
        '</li>' for key, item in registry.items()
    )
    hidden = (
        f'<input type="hidden" name="token" value="{token}">'
        f'<input type="hidden" name="key" value="{text(entry.get("key"))}">'
    )
    fields = "".join(
        f'<label>{label} <textarea name="{field}" rows="3">{text(chr(10).join(entry.get(field, [])))}</textarea></label>'
        for field, label in (("aliases", "Aliases"), ("positive_examples", "Positive examples"),
                             ("negative_examples", "Negative examples"))
    )
    checked = " checked" if entry.get("archived") else ""
    controls = ""
    if entry and not entry["merged_into"]:
        destinations = "".join(
            f'<option value="{text(key)}">{text(item["label"])}</option>'
            for key, item in registry.items() if not item["archived"] and key != selected
        )
        controls = (
            f'<form class="annotation-form" action="/categories" method="post">{hidden}'
            f'<label>Merge into <select name="destination" required>'
            f'<option value="">Select category</option>{destinations}</select></label>'
            '<button name="action" value="merge">Merge</button></form>'
        )
    matching = (
        f'<p><a href="/categories/matches?{text(urlencode({"key": selected}))}">Find matching evidence</a></p>'
        if show_matches and entry and not entry["archived"] else ""
    )
    return workspace_page(
        "Category registry", f'<p class="breadcrumb"><a href="{text(back)}">Collected evidence</a></p>',
        f'<p><a href="/categories">New category</a></p><ul>{items}</ul>'
        f'<h2>{text(entry.get("label") or "New category")}</h2>{matching}'
        f'<form class="annotation-form" action="/categories" method="post">{hidden}'
        f'<label>Name <input name="label" required maxlength="80" value="{text(entry.get("label"))}"></label>'
        f'<label>Group <input name="category_group" value="{text(entry.get("category_group"))}"></label>'
        f'<label>Description <textarea name="description" rows="3">{text(entry.get("description"))}</textarea></label>'
        f'<fieldset><legend>One entry per line</legend>{fields}</fieldset>'
        f'<label><input type="checkbox" name="archived"{checked}> Archived</label>'
        '<button name="action" value="save">Save category</button></form>' + controls,
    )


def create_server(database, person, *, encoder=None, configuration=None, selection=None, plan=None):
    token = token_urlsafe(32)
    position_key = f'{person}:plan:{plan["checksum"]}' if plan else person

    class EvidenceHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # Paths can contain private repository searches.
            pass

        def respond(self, status, body=b"", content_type="text/html; charset=utf-8", location=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'self'; font-src 'self'; script-src 'self'; connect-src 'self'; "
                             "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            if location:
                self.send_header("Location", location)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def html(self, status, document):
            self.respond(status, document.encode("utf-8"))

        def check_host(self):
            if self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}":
                return True
            self.respond(403)
            return False

        def do_GET(self):
            if not self.check_host():
                return
            route = urlsplit(self.path)
            if route.path == "/":
                params = parse_qs(route.query)
                if "q" in params and "filter" not in params:
                    params["filter"] = ["1"]
                reverse = "before" in params
                cursor_key = "before" if reverse else "after"
                raw_cursor = params.get(cursor_key, [""])[0]
                boundary = page_cursor(raw_cursor)
                reverse = reverse and boundary is not None
                coverage = params.get("view") == ["coverage"]
                with closing(sqlite3.connect(database)) as db:
                    if plan:
                        from .semantic_evaluation import validate_plan

                        try:
                            validate_plan(db, plan, selection)
                        except ValueError as error:
                            self.html(409, workspace_page("Evaluation evidence unavailable", "", f"<p>{text(error)}</p>"))
                            return
                    filters = workspace.filters_for(db, position_key, params)
                    if plan:
                        filters = {**filters, "status": "", "category": "", "kind": "", "sort": "", "scope": plan["scope"]}
                    if not coverage:
                        filters = {**filters, "page": {cursor_key: raw_cursor} if boundary else {}}
                        workspace.remember(db, position_key, filters)
                    document = index_page(db, person, configuration, filters, boundary, token, selection, plan,
                                          reverse=reverse, coverage=coverage, position_key=position_key)
                self.html(200, document)
                return
            if route.path in ASSET_FILES:
                relative_path, mime = ASSET_FILES[route.path]
                self.respond(200, (ASSETS / relative_path).read_bytes(), mime)
                return
            if route.path == "/categories":
                selected = parse_qs(route.query).get("key", [""])[0]
                with closing(sqlite3.connect(database)) as db:
                    back = landing_url(workspace.filters_for(db, position_key, {}))
                    if plan:
                        entries = "".join(f'<li>{text(item["label"])} · {text(item["description"])}</li>'
                                          for item in sorted(plan["registry"].values(), key=lambda item: (item["label"].casefold(), item["key"]))
                                          if not item["archived"])
                        document = workspace_page("Frozen category definitions", f'<a href="{text(back)}">Review queue</a>', f"<ul>{entries}</ul>")
                    else:
                        document = categories_page(db, selected, token, back=back)
                self.html(200, document)
                return
            if route.path in {"/suggestions", "/suggestions/similar", "/categories/matches"}:
                if selection is not None:
                    self.html(404, workspace_page("Evaluation review", "", '<p><a href="/">Browse the evaluation split</a></p>'))
                    return
                params = parse_qs(route.query)
                try:
                    with closing(sqlite3.connect(database)) as db:
                        back = landing_url(workspace.filters_for(db, position_key, {}))
                        if route.path == "/suggestions":
                            raw_offset = params.get("offset", ["0"])[0]
                            offset = int(raw_offset) if re.fullmatch(r"[0-9]{1,9}", raw_offset) else 0
                            state = params.get("state", ["suggested"])[0]
                            saved, skipped = (params.get(name, [""])[0] for name in ("saved", "skipped"))
                            feedback = ""
                            if all(re.fullmatch(r"[0-9]{1,3}", value) for value in (saved, skipped)):
                                feedback = f"<p>{saved} decisions saved · {skipped} already reviewed or changed.</p>"
                            identities = None if configuration is None else saved_identities(db, person, configuration)
                            document = semantic_ui.queue(db, person, state, offset, token, feedback, identities=identities,
                                                         scope_all=params.get("scope") == ["all"])
                            title = "Review machine suggestions"
                        elif route.path == "/suggestions/similar":
                            target = params.get("target", [""])[0]
                            run = semantic_ui.run_info(db, person)
                            model = run[0] if run else (encoder.model if encoder else None)
                            version = run[1] if run else semantic.INPUT_VERSION
                            matches = semantic.similar(db, model, target, version=version) if model else []
                            document = semantic_ui.matches_page(db, matches, token)
                            title = "Similar evidence"
                        else:
                            key = params.get("key", [""])[0]
                            category = semantic_ui.active_registry(db).get(key)
                            if not category or encoder is None:
                                raise ValueError("Select an active category and configure a local embedding model.")
                            matches = semantic.category_matches(db, encoder, key, limit=semantic_ui.PAGE_SIZE)
                            identities = None if configuration is None else saved_identities(db, person, configuration)
                            document = semantic_ui.matches_page(db, matches, token, category=category, person=person,
                                                                identities=identities)
                            title = f'Matching evidence · {category["label"]}'
                except (OSError, ValueError) as error:
                    document, title = f'<p>{text(error)}</p>', "Semantic index unavailable"
                self.html(200, workspace_page(title, f'<p class="breadcrumb"><a href="{text(back)}">Collected evidence</a></p>',
                                              document))
                return
            match = re.fullmatch(r"/changes/([0-9a-f]{64})", route.path)
            if match and (selection is None or match[1] in selection):
                with closing(sqlite3.connect(database)) as db:
                    if plan:
                        try:
                            from .semantic_evaluation import validate_plan
                            validate_plan(db, plan, {match[1]})
                        except ValueError as error:
                            self.html(409, workspace_page("Evaluation evidence unavailable", "", f"<p>{text(error)}</p>"))
                            return
                    change = get_change(db, match[1])
                    params = parse_qs(route.query)
                    focus = params.get("focus", [""])[0]
                    filters = workspace.filters_for(db, position_key, {})
                    if plan:
                        filters = {**filters, "status": "", "category": "", "kind": "", "sort": "", "scope": plan["scope"]}
                    if change and store.DIGEST.fullmatch(focus):
                        workspace.remember(db, position_key, filters, match[1], focus)
                    document = detail_page(db, person, match[1], change, token, configuration=configuration,
                                           focus=focus, filters=filters, selection=selection, plan=plan,
                                           full_view=params.get("view") == ["full"]) if change else None
                if document:
                    self.html(200, document)
                    return
            self.html(404, workspace_page("Evidence unavailable", "", '<p><a href="/">Browse evidence</a></p>'))

        def do_POST(self):
            if not self.check_host():
                return
            match = re.fullmatch(r"/changes/([0-9a-f]{64})", self.path)
            if selection is not None and (self.path in {"/suggestions/decide", "/categories", "/categories/pin"} or (match and match[1] not in selection)):
                self.respond(404)
                return
            if not match and self.path not in {"/categories", "/categories/pin", "/suggestions/decide", "/review/undo", "/review/layout"}:
                self.respond(404)
                return
            length = self.headers.get("Content-Length", "")
            if (not re.fullmatch(r"[0-9]{1,5}", length)
                    or not 0 < int(length) <= 65536
                    or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
                self.respond(400)
                return
            try:
                params = parse_qs(self.rfile.read(int(length)).decode("utf-8"), max_num_fields=256, keep_blank_values=True)
            except ValueError:
                self.respond(400)
                return
            data = {key: values[0] for key, values in params.items()}
            if not compare_digest(data.get("token", "").encode(), token.encode()):
                self.respond(403)
                return
            json_response = self.headers.get("Accept") == "application/json"
            back = self.path
            try:
                with closing(sqlite3.connect(database)) as db:
                    if self.path == "/review/layout":
                        key, value = data.get("key"), data.get("value", "")
                        valid = (
                            re.fullmatch(r"[0-9]{3}", value) and 144 <= int(value) <= 360
                            if key == "queue-width" else value in {"on", "off"}
                        )
                        if key not in REVIEW_LAYOUT_DEFAULTS or not valid:
                            raise ValueError("Invalid review layout preference.")
                        with db:
                            db.execute("INSERT OR REPLACE INTO dataset_metadata VALUES (?,?)",
                                       (f"review-layout:{person}:{key}", value))
                        self.respond(200, b"{}", "application/json")
                        return
                    identities = None if configuration is None else saved_identities(db, person, configuration)
                    if self.path == "/categories/pin":
                        pins = update_category_pin(db, person, data.get("category"), data.get("pinned") == "1")
                        self.respond(200, json.dumps({"pins": pins}).encode(), "application/json")
                        return
                    if self.path == "/review/undo":
                        undone = store.undo_review(db, person, selection=selection,
                                                   population=plan_population(plan, selection))
                        back = workspace.location(*undone) if undone else "/"
                    elif self.path == "/suggestions/decide":
                        choices = params.get("selection", [])
                        saved, skipped = semantic_ui.record_selection(db, person, choices, data.get("decision"), identities=identities)
                        change = data.get("return_change", "")
                        if re.fullmatch(r"[0-9a-f]{64}", change):
                            target = json.loads(choices[0])[0]
                            back = workspace.location(change, target)
                        else:
                            back = "/suggestions?" + urlencode({
                                "state": data.get("return_state", "suggested"), "saved": saved, "skipped": skipped,
                                "scope": data.get("scope", "profile"),
                            })
                    elif match:
                        target = data.get("target", "")
                        if not store.DIGEST.fullmatch(target):
                            raise ValueError("Invalid evidence target.")
                        move, decision = data.get("move"), data.get("decision", "")
                        reviewed = data.get("review")
                        categories = params.get("category", [])
                        if plan and move != "inspect" and target not in plan["targets"][match[1]]:
                            raise ValueError("This target is outside the frozen evaluation plan.")
                        if plan and data.get("new_category"):
                            raise ValueError("Evaluation uses the frozen category registry.")
                        if not plan and move != "skip" and not workspace.can_label(
                            db, match[1], target, identities=identities
                        ):
                            raise ValueError("This evidence does not meet the discussion criteria for labeling.")
                        version = plan["sources"][match[1]] if plan else None
                        if move == "inspect":
                            store.inspect_change(db, person, match[1], expected=data.get("fingerprint"),
                                                 change_version=version)
                        elif move != "skip":
                            if plan:
                                from .semantic_evaluation import validate_plan

                                try:
                                    validate_plan(db, plan, {match[1]})
                                except ValueError as error:
                                    raise store.ReviewConflict(str(error)) from error
                            if move == "irrelevant":
                                reviewed = "irrelevant"
                            if decision == "continue":
                                reviewed, decision = "complete", "confirmed"
                            if decision and not categories and not data.get("new_category") and not reviewed:
                                raise ValueError("Select or enter a category.")
                            if data.get("exhaustive") and not plan:
                                raise ValueError("Exhaustive judgments require a frozen evaluation plan.")
                            metadata = {
                                field: data.get(field) if (
                                    data.get("metadata") == "edit" or data.get(field) or f"replace_{field}" in data
                                ) else None for field in ("note", "location", "position")
                            }
                            store.save_review_action(
                                db, person, match[1], target, categories,
                                decision=decision or "confirmed", status=reviewed, expected=data.get("fingerprint"),
                                new_category=data.get("new_category", ""), change_version=version,
                                expected_definitions=json.loads(data["definitions"]) if "definitions" in data else None,
                                expected_revision=data.get("revision"), request_id=data.get("request_id"),
                                exhaustive=plan["taxonomy"] if data.get("exhaustive") else None, **metadata,
                            )
                        filters = workspace.filters_for(db, position_key, {})
                        if plan:
                            filters = {**filters, "status": "", "category": "", "kind": "", "sort": "", "scope": plan["scope"]}
                        next_item = None
                        if move in {"skip", "irrelevant"} or data.get("decision") == "continue":
                            next_item = workspace.next_target(db, person, configuration, filters, match[1], target,
                                                             selection=selection, population=plan_population(plan, selection))
                        if next_item:
                            back = workspace.location(*next_item[:2])
                        elif move in {"skip", "irrelevant"} or data.get("decision") == "continue":
                            back = "/"
                        else:
                            back = f"/changes/{match[1]}" if move == "inspect" else workspace.location(match[1], target)
                    elif data.get("action") == "merge":
                        store.merge_categories(db, data.get("key"), data.get("destination"))
                    else:
                        fields = {field: [line.strip() for line in data.get(field, "").splitlines() if line.strip()]
                                  for field in ("aliases", "positive_examples", "negative_examples")}
                        key = store.save_category(
                            db, data.get("label", ""), key=data.get("key") or None,
                            description=data.get("description", ""), category_group=data.get("category_group", ""),
                            archived="archived" in data, **fields,
                        )
                        back += "?" + urlencode({"key": key})
            except (ValueError, sqlite3.Error) as error:
                status = 409 if isinstance(error, store.ReviewConflict) else 400
                if json_response:
                    self.respond(status, json.dumps({"error": str(error)}).encode(), "application/json")
                    return
                self.html(status, workspace_page("Change not saved", "", f'<p>{text(error)}</p>'
                                              f'<p><a href="{text(back)}">Return</a></p>'))
                return
            if json_response:
                self.respond(200, json.dumps({"location": back}).encode(), "application/json")
                return
            self.respond(303, location=back)

    return ThreadingHTTPServer(("127.0.0.1", 0), EvidenceHandler)


def run(database, person, *, config=None, config_directory=None, plan=None, split="held-out"):
    selection = None
    configuration = config.get("people", {}).get(person, {}) if config is not None else None
    with closing(connect(database)) as db:
        if plan:
            from .semantic_evaluation import validate_plan

            selection = set(plan["splits"][split])
            validate_plan(db, plan, selection)
        else:
            flags = workspace.scan_review_eligibility(db, person, configuration)
            print(f'{flags["eligible"]} changes with a verified push or substantive reply', flush=True)
    encoder = semantic.encoder_for(config, config_directory) if config is not None else None
    with create_server(database, person, encoder=encoder, configuration=configuration, selection=selection, plan=plan) as server:
        print(f"Browse evidence at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
