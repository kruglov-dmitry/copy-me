"""Browse collected evidence and record human decisions in local SQLite."""

from contextlib import closing
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from secrets import token_urlsafe
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit

from . import annotation_store as store, semantic, semantic_ui
from .dashboard import ASSETS, github_link, page, render_comment, text
from .evidence import connect
from .records import comment_id


COMMENT_GROUPS = {"inline": "Inline comment", "reviews": "Review", "discussion": "Discussion comment"}
REVIEW_LABELS = {
    "unreviewed": "Not yet reviewed", "partial": "Partially reviewed",
    "complete": "Fully reviewed", "irrelevant": "Irrelevant",
}
PAGE_SIZE = 30
ASSET_FILES = {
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
    return page(title, intro, content, site_label="Evidence annotations")


def index_page(db, person, query, offset):
    rows = db.execute(
        """SELECT id,provider,host,repository,number,json_extract(payload,'$.pull.title')
           FROM changes
           WHERE instr(lower(host || '/' || repository || ' #' || number || ' ' ||
                             coalesce(json_extract(payload,'$.pull.title'), '')), lower(?)) > 0
           ORDER BY coalesce(updated_at, '') DESC, id LIMIT ? OFFSET ?""",
        (query, PAGE_SIZE + 1, offset),
    ).fetchall()
    results = []
    for identifier, provider, host, repository, number, title in rows[:PAGE_SIZE]:
        kind = "MR" if provider == "gitlab" else "PR"
        results.append(
            f'<li><a href="/changes/{identifier}">{text(title or "Untitled change")}</a>'
            f'<small>{text(host)}/{text(repository)} · {kind} #{number}</small></li>'
        )
    navigation = []
    if offset:
        previous = urlencode({"q": query, "offset": max(0, offset - PAGE_SIZE)})
        navigation.append(f'<a href="/?{text(previous)}">Previous</a>')
    if len(rows) > PAGE_SIZE:
        following = urlencode({"q": query, "offset": offset + PAGE_SIZE})
        navigation.append(f'<a href="/?{text(following)}">Next</a>')
    entries = f'<ul class="annotation-results">{"".join(results)}</ul>' if results else "<p>No matching changes.</p>"
    return workspace_page(
        "Collected evidence", f'<p class="breadcrumb">Profile · {text(person)}</p>',
        '<p><a href="/categories">Manage categories</a> · <a href="/suggestions">Review machine suggestions</a></p>'
        '<form class="annotation-form" action="/" method="get">'
        f'<label>Repository, change number, or title <input name="q" value="{text(query)}"></label>'
        f'<button>Search</button></form>{entries}<nav>{" · ".join(navigation)}</nav>',
    )


def detail_page(db, person, change_id, change, token):
    provider, host, repository, number, payload = change
    pull = payload["pull"]
    kind = "MR" if provider == "gitlab" else "PR"
    registry = list(store.categories(db))
    targets = {target.id: target for target in store.evidence_targets(change_id, payload)}
    decisions = {}
    for item in store.get_annotations(db, person, change_id):
        decisions.setdefault(item["target_id"], []).append(item)
    reviews = store.change_reviews(db, person, change_id)
    suggestions = semantic_ui.detail_suggestions(db, person, change_id, targets, token, decisions)

    def form(target):
        items = decisions.get(target.id, [])
        status, stale = store.review_summary(target, items, reviews.get(target.id))
        assigned = {item["category_key"] for item in items}
        options = '<option value="">Select category</option>' + "".join(
            f'<option value="{text(entry["key"])}">{text(entry["label"])}</option>'
            for entry in registry if not entry["archived"] or entry["key"] in assigned
        )
        statuses = "".join(
            f'<option value="{state}"{" selected" if state == status else ""}>{label}</option>'
            for state, label in REVIEW_LABELS.items()
        )
        existing = []
        for item in items:
            changed = " · source changed or unverified" if item["fingerprint"] != target.fingerprint else ""
            location = f'<p>Source location · {text(item["location"])}</p>' if item["location"] else ""
            note = f'<p>{text(item["note"])}</p>' if item["note"] else ""
            decision = "not yet reviewed" if item["decision"] == "unreviewed" else item["decision"]
            existing.append(f'<li>{text(item["label"])} · {decision}{changed}{location}{note}</li>')
        labels = f'<ul class="annotation-decisions">{"".join(existing)}</ul>' if existing else ""
        hidden = (f'<input type="hidden" name="token" value="{token}">'
                  f'<input type="hidden" name="target" value="{target.id}">')
        action = f'/changes/{change_id}'
        warning = " · source changed or unverified" if stale else ""
        return (
            f'<p>Review · {REVIEW_LABELS[status]}{warning}</p>{labels}{suggestions.get(target.id, "")}'
            '<details><summary>Annotate</summary>'
            f'<form class="annotation-form" action="{action}" method="post">{hidden}'
            f'<label>Category <select name="category" required>{options}</select></label>'
            '<label>Notes <textarea name="note" rows="2"></textarea></label>'
            '<label>Source location <input name="location" placeholder="e.g. retry.py, new lines 34–40"></label>'
            '<div class="annotation-actions">'
            '<button name="decision" value="confirmed">Confirm</button>'
            '<button name="decision" value="rejected">Reject</button>'
            '<button name="decision" value="unreviewed">Mark unreviewed</button>'
            '</div></form>'
            f'<form class="annotation-form" action="{action}" method="post">{hidden}'
            f'<label>Evidence review <select name="review">{statuses}</select></label>'
            '<button>Save review</button></form></details>'
        )

    threads = []
    for index, target in enumerate((item for item in targets.values() if item.kind == "thread"), 1):
        comments = []
        for group, record in target.source:
            identifier = comment_id(change_id, group, record["id"])
            comments.append(
                f'<section class="panel" id="evidence-{identifier}">'
                f'{render_comment(record, COMMENT_GROUPS[group], source_label="Open original comment")}'
                f'{form(targets[identifier])}</section>'
            )
        threads.append(f'<section class="panel" id="evidence-{target.id}"><h3>Thread {index}</h3>'
                       f'{form(target)}{"".join(comments)}</section>')
    patches = []
    for target in (item for item in targets.values() if item.kind == "file"):
        item = target.source
        name, old_name = item["filename"], item.get("previous_filename")
        title = f"{old_name} → {name}" if old_name and old_name != name else name
        patch = item.get("patch")
        patches.append(
            f'<section class="panel" id="evidence-{target.id}"><h3>{text(title)}</h3>'
            f'{form(target)}<details><summary>Show diff</summary>'
            f'<pre>{text(patch or "No diff recorded for this file.")}</pre></details></section>'
        )
    unavailable = (decisions.keys() | reviews.keys()) - targets.keys()
    orphaned = ""
    if unavailable:
        retained = [
            f'<li><code>{text(key)}</code> · '
            f'{text(", ".join(item["label"] + " (" + item["decision"] + ")" for item in decisions.get(key, [])))}'
            '</li>'
            for key in sorted(unavailable)
        ]
        orphaned = f'<h2>Unavailable evidence</h2><ul>{"".join(retained)}</ul>'
    return workspace_page(
        f'{kind} #{number} · {pull.get("title") or "Untitled change"}',
        f'<p class="breadcrumb"><a href="/">Collected evidence</a> · {text(host)}/{text(repository)}</p>',
        f'<section class="panel" id="evidence-{change_id}"><h2>Change description</h2>'
        f'<p>{github_link(pull.get("html_url"), "Open original change")}</p>'
        f'<pre>{text(pull.get("body") or "No description recorded.")}</pre>'
        f'{form(targets[change_id])}</section>'
        f'<h2>Discussion threads</h2>{"".join(threads) or "<p>No discussion recorded.</p>"}'
        f'<h2>Code diffs</h2>{"".join(patches) or "<p>No diffs recorded.</p>"}{orphaned}',
    )


def categories_page(db, selected, token):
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
        if entry and not entry["archived"] else ""
    )
    return workspace_page(
        "Category registry", '<p class="breadcrumb"><a href="/">Collected evidence</a></p>',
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


def create_server(database, person, *, encoder=None):
    token = token_urlsafe(32)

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
                             "default-src 'none'; style-src 'self'; font-src 'self'; "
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
                query = params.get("q", [""])[0][:200]
                raw_offset = params.get("offset", ["0"])[0]
                offset = int(raw_offset) if re.fullmatch(r"[0-9]{1,9}", raw_offset) else 0
                with closing(sqlite3.connect(database)) as db:
                    document = index_page(db, person, query, offset)
                self.html(200, document)
                return
            if route.path in ASSET_FILES:
                relative_path, mime = ASSET_FILES[route.path]
                self.respond(200, (ASSETS / relative_path).read_bytes(), mime)
                return
            if route.path == "/categories":
                selected = parse_qs(route.query).get("key", [""])[0]
                with closing(sqlite3.connect(database)) as db:
                    document = categories_page(db, selected, token)
                self.html(200, document)
                return
            if route.path in {"/suggestions", "/suggestions/similar", "/categories/matches"}:
                params = parse_qs(route.query)
                try:
                    with closing(sqlite3.connect(database)) as db:
                        if route.path == "/suggestions":
                            raw_offset = params.get("offset", ["0"])[0]
                            offset = int(raw_offset) if re.fullmatch(r"[0-9]{1,9}", raw_offset) else 0
                            state = params.get("state", ["suggested"])[0]
                            saved, skipped = (params.get(name, [""])[0] for name in ("saved", "skipped"))
                            feedback = ""
                            if all(re.fullmatch(r"[0-9]{1,3}", value) for value in (saved, skipped)):
                                feedback = f"<p>{saved} decisions saved · {skipped} already reviewed or changed.</p>"
                            document = semantic_ui.queue(db, person, state, offset, token, feedback)
                            title = "Review machine suggestions"
                        elif route.path == "/suggestions/similar":
                            target = params.get("target", [""])[0]
                            run = semantic_ui.run_info(db, person)
                            model = run[0] if run else (encoder.model if encoder else None)
                            matches = semantic.similar(db, model, target) if model else []
                            document = semantic_ui.matches_page(db, matches, token)
                            title = "Similar evidence"
                        else:
                            key = params.get("key", [""])[0]
                            category = semantic_ui.active_registry(db).get(key)
                            if not category or encoder is None:
                                raise ValueError("Select an active category and configure a local embedding model.")
                            matches = semantic.category_matches(db, encoder, key, limit=semantic_ui.PAGE_SIZE)
                            document = semantic_ui.matches_page(db, matches, token, category=category)
                            title = f'Matching evidence · {category["label"]}'
                except (OSError, ValueError) as error:
                    document, title = f'<p>{text(error)}</p>', "Semantic index unavailable"
                self.html(200, workspace_page(title, '<p class="breadcrumb"><a href="/">Collected evidence</a></p>',
                                              document))
                return
            match = re.fullmatch(r"/changes/([0-9a-f]{64})", route.path)
            if match:
                with closing(sqlite3.connect(database)) as db:
                    change = get_change(db, match[1])
                    document = detail_page(db, person, match[1], change, token) if change else None
                if document:
                    self.html(200, document)
                    return
            self.html(404, workspace_page("Evidence unavailable", "", '<p><a href="/">Browse evidence</a></p>'))

        def do_POST(self):
            if not self.check_host():
                return
            match = re.fullmatch(r"/changes/([0-9a-f]{64})", self.path)
            if not match and self.path not in {"/categories", "/suggestions/decide"}:
                self.respond(404)
                return
            length = self.headers.get("Content-Length", "")
            if (not re.fullmatch(r"[0-9]{1,5}", length)
                    or not 0 < int(length) <= 16384
                    or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
                self.respond(400)
                return
            try:
                params = parse_qs(self.rfile.read(int(length)).decode("utf-8"), max_num_fields=64)
            except ValueError:
                self.respond(400)
                return
            data = {key: values[0] for key, values in params.items()}
            if not compare_digest(data.get("token", "").encode(), token.encode()):
                self.respond(403)
                return
            back = self.path
            try:
                with closing(sqlite3.connect(database)) as db:
                    if self.path == "/suggestions/decide":
                        choices = params.get("selection", [])
                        saved, skipped = semantic_ui.record_selection(db, person, choices, data.get("decision"))
                        change = data.get("return_change", "")
                        if re.fullmatch(r"[0-9a-f]{64}", change):
                            target = json.loads(choices[0])[0]
                            back = f"/changes/{change}#evidence-{target}"
                        else:
                            back = "/suggestions?" + urlencode({
                                "state": data.get("return_state", "suggested"), "saved": saved, "skipped": skipped,
                            })
                    elif match:
                        target = data.get("target", "")
                        if "review" in data:
                            store.set_review(db, person, match[1], target, data["review"])
                        else:
                            store.set_annotation(db, person, match[1], target, data.get("category", ""),
                                                 data.get("decision", ""), note=data.get("note", ""),
                                                 location=data.get("location", ""))
                        back += f"#evidence-{target}"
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
            except ValueError as error:
                self.html(400, workspace_page("Change not saved", "", f'<p>{text(error)}</p>'
                                              f'<p><a href="{text(back)}">Return</a></p>'))
                return
            self.respond(303, location=back)

    return ThreadingHTTPServer(("127.0.0.1", 0), EvidenceHandler)


def run(database, person, *, config=None, config_directory=None):
    with closing(connect(database)):
        pass
    encoder = semantic.encoder_for(config, config_directory) if config is not None else None
    with create_server(database, person, encoder=encoder) as server:
        print(f"Browse evidence at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
