"""Render a static evidence dashboard from saved observations or a report."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from html import escape
import json
import re
import shutil
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit


ASSETS = Path(__file__).with_name("profile_assets")
AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
CARD_STYLES = {
    "keep changes small": ("Delivery", "delivery"),
    "reuse existing": ("Reuse", "reuse"),
    "test the behavior": ("Testing", "testing"),
    "trace less common": ("Correctness", "correctness"),
    "check the effect": ("Compatibility", "compatibility"),
    "match the investment": ("Scope", "scope"),
    "make operational": ("Operations", "operations"),
    "make intent": ("Readability", "readability"),
    "keep the evidence": ("Evidence", "evidence"),
    "keep processing": ("Architecture", "architecture"),
    "optimize according": ("Performance", "performance"),
}


def card_style(title, category=None):
    if category:
        for style in CARD_STYLES.values():
            if style[1] == category:
                return style
    return next(
        (style for prefix, style in CARD_STYLES.items() if title.casefold().startswith(prefix)),
        ("Engineering", "default"),
    )


def header_themes():
    return json.loads((ASSETS / "headers" / "themes.json").read_text(encoding="utf-8"))


def select_header_theme(principles, requested="auto"):
    themes = header_themes()
    if requested == "none":
        return None
    if requested != "auto":
        if requested not in themes:
            raise ValueError(f"Unknown header theme {requested!r}. Choose auto, none, or {', '.join(themes)}.")
        return requested
    counts = Counter(card_style(item["title"], item.get("category"))[1] for item in principles)
    scores = {
        name: sum(counts[category] * weight for category, weight in theme["categories"].items())
        for name, theme in themes.items()
    }
    # Stable ties follow manifest order. With no recognized categories, use the workstation.
    return max(scores, key=scores.get) if any(scores.values()) else "workstation"


def copy_profile_assets(folder):
    shutil.copytree(ASSETS, folder / "assets", dirs_exist_ok=True, ignore=shutil.ignore_patterns("headers"))


def text(value):
    return escape(str(value or ""))


def github_link(url, label):
    parsed = urlsplit(url or "")
    if parsed.scheme in {"http", "https"} and parsed.hostname and not (parsed.username or parsed.password):
        return f'<a href="{text(url)}">{text(label)}</a>'
    return text(label)


def profile_summary(principles, repositories):
    summary = f'{principles} {"principle" if principles == 1 else "principles"}'
    if repositories:
        summary += f' · {repositories} {"repository" if repositories == 1 else "repositories"}'
    return summary



def format_discussion_scope(count, label, start, end):
    result = f'{count} {label} {"discussion" if count == 1 else "discussions"}'
    if start and end:
        first = date.fromisoformat(start).strftime("%d %b %Y").lstrip("0")
        last = date.fromisoformat(end).strftime("%d %b %Y").lstrip("0")
        result += f" · {first}" if first == last else f" · {first} – {last}"
    return result


def cited_discussion_scope(pulls, references):
    from .records import timestamp

    threads, dates = set(), set()
    for key, ids in references.items():
        data = pulls[key]
        for kind in ("inline", "reviews", "discussion"):
            for record in data[kind]:
                if record["id"] not in ids or not (record.get("body") or "").strip():
                    continue
                root = record.get("thread_id") or record.get("in_reply_to_id") or record["id"]
                threads.add((*key, kind, root))
                when = timestamp(record.get("submitted_at") or record.get("created_at"))
                if when:
                    dates.add(when.date().isoformat())
    if not threads:
        return None
    return format_discussion_scope(len(threads), "cited",
                                   min(dates) if dates else None, max(dates) if dates else None)

def profile_heading(title, profile_summary, header_art, profile_asset_path, discussion_scope=None,
                    avatar=None, analysis_progress=""):
    art = (
        f'<img class="profile-header-art" src="{text(header_art)}" alt="" width="2172" height="724">'
        if header_art else ""
    )
    avatar = avatar or f"{profile_asset_path}icons/avatar.svg"
    scope = f'<p class="profile-meta">{text(discussion_scope)}</p>' if discussion_scope else ""
    return (
        f'<div class="profile-intro{" profile-with-art" if art else ""}">{art}'
        '<div class="profile-header-content">'
        f'<img class="avatar" src="{text(avatar)}" '
        'alt="" width="72" height="72"><div>'
        f'<h1>{text(title)}</h1><p class="subtitle">Engineering principles</p>'
        f'<p class="profile-meta">{text(profile_summary)}</p>{scope}{analysis_progress}</div></div></div>'
    )


def page(title, intro, content, asset_prefix="", profile_summary=None, icon=None,
         entry_label=None, header_art=None, profile_asset_path="assets/", discussion_scope=None, avatar=None,
         site_label="Engineering profile", analysis_progress=""):
    if profile_summary is None:
        title_block = f'<h1>{text(title)}</h1>'
        if icon:
            title_block = (
                '<div class="entry-heading"><div class="icon-slot">'
                f'<img class="card-icon" src="{asset_prefix}assets/icons/{icon}.png" '
                'alt="" width="64" height="64"></div>'
                f'<div><p class="entry-label">{text(entry_label)}</p>{title_block}</div></div>'
            )
        heading = f'{intro}{title_block}'
        layout = "wrap entry principle-entry" if icon else "wrap entry"
    else:
        hero = profile_heading(title, profile_summary, header_art, profile_asset_path, discussion_scope,
                               avatar, analysis_progress)
        heading = f'<header class="profile-page-header">{hero}</header>'
        layout = "wrap"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{text(title)} | {text(site_label)}</title>
<link rel="stylesheet" href="{text(profile_asset_path if profile_summary is not None else asset_prefix + "assets/")}profile.css"></head>
<body><header class="site-header"><div class="wrap topline">
<span class="wordmark"><span aria-hidden="true">▣</span> copy-me</span>
<small>{text(site_label)}</small></div></header>
<main class="{layout}">{heading}{content}</main></body></html>
"""


def read_pull(db, repository, number):
    if re.fullmatch(r"records/[0-9a-f]{64}", repository):
        row = db.execute("SELECT payload FROM changes WHERE id=? AND number=?",
                         (repository.split("/")[1], number)).fetchone()
        if row is None:
            raise ValueError(f"Evidence record {repository} is absent from SQLite.")
        return json.loads(row[0])
    row = db.execute(
        "SELECT payload FROM pulls WHERE repository = ? AND number = ?",
        (repository, number),
    ).fetchone()
    if row is None:
        raise ValueError(f"PR {number} is absent from SQLite.")
    return json.loads(row[0])


def render_comment(record, label, highlighted=False, *, source_label="View on GitHub"):
    account = (record.get("user") or {}).get("login", "Unknown author")
    date = record.get("submitted_at") or record.get("created_at") or ""
    url = github_link(record.get("html_url"), source_label)
    anchor = f' id="comment-{record["id"]}"' if highlighted else ""
    diff = record.get("diff_hunk")
    hunk = f"<details><summary>Original diff context</summary><pre>{text(diff)}</pre></details>" if diff else ""
    path = f'<p><code>{text(record["path"])}</code></p>' if record.get("path") else ""
    return (
        f'<article{anchor}><h3>{text(label)} · {text(account)}</h3>'
        f'<p>{text(date)} · {url}</p>{path}<pre>{text(record.get("body"))}</pre>{hunk}</article>'
    )


def evidence_page(pr, references, repository):
    pull = pr["pull"]
    number = pull["number"]
    kinds = {"inline": "Inline review comment", "reviews": "Review", "discussion": "PR comment"}
    records = {record["id"]: (kind, record) for kind in kinds for record in pr[kind]}
    sections = []
    shown = set()
    for comment_id in sorted(references - {None}):
        kind, record = records[comment_id]
        sections.append(render_comment(record, kinds[kind], highlighted=True))
        shown.add(comment_id)
        if kind == "inline":
            root = record.get("in_reply_to_id") or comment_id
            related = [
                reply for reply in pr["inline"]
                if (reply.get("in_reply_to_id") or reply["id"]) == root
                and reply["id"] not in references
            ]
            if related:
                sections.append('<details class="panel"><summary>Other comments in this thread</summary>')
                sections.extend(render_comment(reply, kinds["inline"]) for reply in related)
                sections.append("</details>")
                shown.update(reply["id"] for reply in related)

    other = [
        render_comment(record, kinds[kind])
        for kind in kinds for record in pr[kind]
        if record["id"] not in shown and (record.get("body") or "").strip()
    ]
    content = (
        f'<section class="panel" id="pr-description"><h2>PR description</h2>'
        f'<p>{github_link(pull.get("html_url"), f"Open PR #{number} on GitHub")}</p>'
        f'<pre>{text(pull.get("body") or "No description recorded.")}</pre></section>'
        f'<h2>Supporting comments</h2>{"".join(sections)}'
    )
    if other:
        content += f'<details class="panel"><summary>Other PR discussion ({len(other)})</summary>{"".join(other)}</details>'
    intro = f'<p class="breadcrumb"><a href="../../../index.html">Engineering profile</a> · {text(repository)}</p>'
    return page(f'PR #{number} · {pull["title"]}', intro, content, "../../../")


def evidence_reference(entry, default_repository):
    if len(entry) == 3:
        if not default_repository:
            raise ValueError("Legacy references require --repository or a repository field.")
        repository = default_repository
        number, comment_id, description = entry
    else:
        repository, number, comment_id, description = entry
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repository) or (
        repository.split("/")[1] in {".", ".."}
    ):
        raise ValueError("Evidence repository must be a GitHub owner/repository.")
    return repository.lower(), int(number), None if comment_id is None else int(comment_id), description


def principles_from_analysis(analysis):
    principles = []
    for item in analysis["principles"]:
        evidence = []
        unavailable = []
        for reference in item["evidence"]:
            if "source_available" in reference:
                if reference["source_available"]:
                    evidence.append((f"records/{reference['pr']}", reference["number"],
                                     reference.get("comment_id"), ""))
                else:
                    unavailable.append(reference)
                continue
            pull = urlsplit(reference["pr"])
            match = re.fullmatch(r"/([^/]+/[^/]+)/pull/(\d+)", pull.path)
            if pull.scheme != "https" or pull.netloc != "github.com" or not match:
                raise ValueError("HTML reports require GitHub pull request evidence.")
            comment_id = None
            if reference.get("comment"):
                comment = urlsplit(reference["comment"])
                anchor = re.fullmatch(r"(?:discussion_r|pullrequestreview-|issuecomment-)(\d+)", comment.fragment)
                if (comment.scheme, comment.netloc, comment.path) != (
                    pull.scheme, pull.netloc, pull.path
                ) or not anchor:
                    raise ValueError("Analysis contains an unsupported GitHub comment reference.")
                comment_id = int(anchor[1])
            evidence.append((match[1], int(match[2]), comment_id, ""))
        principles.append({
            **item,
            "principle": item["description"],
            "classification": "Synthesized from observations",
            "evidence": evidence,
            "unavailable_evidence": unavailable,
        })
    return principles



def anonymized_view(db, principles, repository, coverage):
    """Project citations onto per-export aliases without copying source material."""
    names = {}
    cited = defaultdict(set)
    projected = []
    for item in coverage:
        names[item["repository_id"]] = (item.get("host"), item["repository"])
    for principle in principles:
        changes = set()
        for entry in principle["evidence"]:
            source, number, comment, _ = evidence_reference(entry, repository)
            cited[source, number].add(comment)
            if source.startswith("records/"):
                stored = db.execute(
                    "SELECT repository_id,host,repository FROM changes WHERE id=?",
                    (source.split("/")[1],),
                ).fetchone()
                key, host, project = stored
                names[key] = (host, project)
            else:
                key = source
                names[key] = (None, source)
            identifier = source.split("/")[1] if source.startswith("records/") else str(number)
            changes.add((key, identifier))
        for ref in principle.get("unavailable_evidence", []):
            key = ref["repository_id"]
            names.setdefault(key, (ref.get("host"), ref.get("repository")))
            changes.add((key, ref["pr"]))
        projected.append(changes)

    aliases = {key: f"Repository {index:02d}" for index, key in enumerate(sorted(names), 1)}
    replacements = {}
    for key, (host, project) in names.items():
        if host and host not in {"github.com", "gitlab.com"}:
            replacements[host] = "source host"
        if project:
            replacements[project] = aliases[key]
            for part in project.split("/"):
                if len(part) >= 3:
                    replacements.setdefault(part, "source identifier")
    tokens = sorted(replacements, key=lambda token: (-len(token), token))
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, tokens)) + r")(?![\w-])",
                         re.IGNORECASE) if tokens else None
    replacements = {key.casefold(): value for key, value in replacements.items()}

    def redact(value):
        value = re.sub(r"(?:[a-z][a-z0-9+.-]*://|www\.)[^\s)<>]+", "[link omitted]", value,
                       flags=re.IGNORECASE)
        return pattern.sub(lambda match: replacements[match[0].casefold()], value) if pattern else value

    change_labels = {}
    counts = defaultdict(int)
    for key, identifier in sorted(set().union(*projected)):
        counts[key] += 1
        change_labels[key, identifier] = f"Change {counts[key]:02d}"
    visible = []
    for principle, changes in zip(principles, projected):
        visible.append({
            **{field: redact(principle[field]) for field in
               ("title", "principle", "classification", "rationale", "applicability", "exceptions", "guidance")},
            "category": card_style(principle["title"], principle.get("category"))[1],
            "evidence": [],
            "anonymous_evidence": [(aliases[key], change_labels[key, identifier])
                                   for key, identifier in sorted(changes)],
        })
    return visible, list(aliases.values()), cited

def build(db, repository, folder, person, analysis=None, header_theme="auto", *, universe=False,
          avatar=None, source_folder=None, anonymize_repos=False):
    if analysis is None:
        principles = json.loads(((source_folder or folder) / "principles.json").read_text(encoding="utf-8"))
    else:
        principles = principles_from_analysis(analysis)
    anonymous_sources = None
    cited = {}
    if anonymize_repos:
        if folder.is_dir() and any(folder.iterdir()):
            raise ValueError("Choose a new or empty --output folder for an anonymized report.")
        principles, anonymous_sources, cited = anonymized_view(
            db, principles, repository, (analysis or {}).get("coverage", []),
        )
    selected_theme = select_header_theme(principles, header_theme)
    if avatar is not None:
        extension = avatar.suffix.lower()
        if extension not in AVATAR_EXTENSIONS:
            raise ValueError("Avatar must be a PNG, JPEG, WebP or SVG image.")
        if not avatar.is_file():
            raise ValueError(f"Avatar image does not exist: {avatar}")
    references = defaultdict(set)
    navigation = []
    detail_pages = {}
    local_records = {}
    for index, principle in enumerate(principles, 1):
        title = principle["title"]
        conclusion = text(principle["principle"])
        filename = f"principle-{index}.html"
        category, icon = card_style(title, principle.get("category"))
        fields = "".join(
            f"<dt>{label}</dt><dd>{text(principle[key])}</dd>"
            for label, key in [
                ("Rationale", "rationale"), ("When it applies", "applicability"),
                ("Exceptions", "exceptions"),
            ]
        )
        links = []
        seen = set()
        for entry in principle["evidence"]:
            source, number, comment_id, description = evidence_reference(entry, repository)
            identity = (source, number, comment_id)
            if identity in seen:
                continue
            seen.add(identity)
            references[source, number].add(comment_id)
            anchor = "pr-description" if comment_id is None else f"comment-{comment_id}"
            detail = f" · {text(description)}" if description else ""
            label = source
            if source.startswith("records/"):
                if source not in local_records:
                    local_records[source] = db.execute(
                        "SELECT host,repository,provider FROM changes WHERE id=?",
                        (source.split("/")[1],),
                    ).fetchone()
                host, name, provider = local_records[source]
                label = f"{host}/{name} {'!' if provider == 'gitlab' else '#'}{number}"
            else:
                label = f"{source} #{number}"
            links.append(
                f'<li><a href="../evidence/{text(source)}/pr-{number}.html#{anchor}">'
                f'{text(label)}</a>{detail}</li>'
            )
        for ref in principle.get("unavailable_evidence", []):
            provider = text(ref.get("provider"))
            label = text(ref["pr"][:12])
            optional_source = github_link(ref.get("comment_url") or ref.get("url"), "Source reference")
            suffix = f" · {optional_source}" if ref.get("comment_url") or ref.get("url") else ""
            links.append(f'<li>Imported {provider} observation · {label} · source unavailable locally{suffix}</li>')
        anonymous = principle.get("anonymous_evidence", [])
        links.extend(f"<li>{text(label)} · {text(change)}</li>" for label, change in anonymous)
        pr_count = len({(source, number) for source, number, _ in seen}) + len(anonymous)
        citation_label = (
            ("change" if pr_count == 1 else "changes") if anonymize_repos or anonymous
            else ("PR" if pr_count == 1 else "PRs")
        )
        citation = (
            f'<span class="card-citations">{pr_count} cited {citation_label}</span>'
            if pr_count else ""
        )
        navigation.append(
            f'<li><a class="skill-card" href="principles/{filename}">'
            f'<div class="icon-slot"><img class="card-icon" src="assets/icons/{icon}.png" '
            'alt="" width="64" height="64"></div>'
            '<div class="card-content">'
            f'<div class="card-meta"><span class="card-category">{category}</span>'
            f'<span class="card-number" aria-hidden="true">{index:02d}</span></div>'
            f'<h3>{text(title)}</h3><p class="conclusion">{conclusion}</p>'
            f'<div class="card-footer">{citation}'
            '<span class="card-arrow" aria-hidden="true">→</span></div></div></a></li>'
        )
        evidence_list = (
            f'<ul>{"".join(links)}</ul>' if links else '<p>No evidence citations available.</p>'
        )
        evidence_label = "Anonymized citations" if anonymize_repos or anonymous else "Original review discussions"
        detail_pages[filename] = page(
            title,
            '<p class="breadcrumb"><a href="../index.html">← Engineering profile</a></p>',
            '<section class="skillbook-section" aria-labelledby="entry-principle">'
            '<h2 id="entry-principle">Principle</h2>'
            f'<p class="classification">{text(principle["classification"])}</p>'
            f'<p class="entry-conclusion">{conclusion}</p><dl>{fields}</dl></section>'
            '<section class="skillbook-section" aria-labelledby="entry-evidence">'
            '<h2 id="entry-evidence">Supporting evidence</h2>'
            f'<div class="evidence-block"><p class="evidence-label">{evidence_label}</p>'
            f'{evidence_list}</div></section>'
            '<section class="skillbook-section" aria-labelledby="entry-guidance">'
            '<h2 id="entry-guidance">Agent guidance</h2>'
            f'<div class="guidance-block"><p>{text(principle["guidance"])}</p></div></section>',
            "../",
            icon=icon,
            entry_label=f"{category} / Principle {index:02d}",
        )

    pulls = {key: read_pull(db, *key) for key in references}
    for (source, number), ids in references.items():
        label = "/".join(local_records[source][:2]) if source in local_records else source
        document = evidence_page(pulls[source, number], ids, label)
        evidence = folder / "evidence" / source
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / f"pr-{number}.html").write_text(document, encoding="utf-8")
    scope = (analysis or {}).get("analysis_scope")
    if scope is None:
        if anonymize_repos:
            discussion_scope = cited_discussion_scope({key: read_pull(db, *key) for key in cited}, cited)
        else:
            discussion_scope = cited_discussion_scope(pulls, references)
    else:
        label = "sampled" if scope["limited"] else "analyzed"
        discussion_scope = format_discussion_scope(scope["discussions"], label, scope["from"], scope["through"])
    sources = sorted({source for source, _ in references})
    repository_items = "".join(
        f'<li>{github_link(f"https://github.com/{source}", source)}</li>' for source in sources
    )
    coverage = (analysis or {}).get("coverage")
    if anonymous_sources is None and not references:
        anonymous_sources = sorted({alias for item in principles
                                    for alias, _ in item.get("anonymous_evidence", [])}) or None
    if anonymous_sources is not None:
        sources = anonymous_sources
        repository_items = "".join(f"<li>{text(source)}</li>" for source in sources)
    elif coverage is not None:
        sources = coverage
        repository_items = "".join(
            f'<li>{text(item["provider"])} · '
            + (text(f'{item["host"]}/{item["repository"]}') if item["repository"]
               else f'Anonymous repository {text(item["repository_id"][:12])}')
            + "</li>"
            for item in coverage
        )
    map_link = (
        '<a href="universe/index.html">Engineering Universe ↗</a>'
        if universe or anonymize_repos or (folder / "universe" / "index.html").is_file() else ""
    )
    principle_list = (
        f'<ul class="skill-grid">{"".join(navigation)}</ul>'
        if navigation else '<p>No principles available.</p>'
    )
    repository_list = (
        f'<ul class="repository-list">{repository_items}</ul>'
        if sources else '<p>No repositories cited.</p>'
    )
    progress = (analysis or {}).get("analysis_progress")
    progress_section = ""
    if progress is not None:
        completed, total = progress["completed"], progress["total"]
        repositories, observations = len(sources), progress["observations"]
        repository_label = "repository" if repositories == 1 else "repositories"
        observation_label = "observation" if observations == 1 else "observations"
        bar = (
            f'<progress aria-labelledby="analysis-progress" value="{completed}" max="{total}"></progress>'
            if total else ""
        )
        progress_section = (
            '<section class="analysis-progress" aria-labelledby="analysis-progress">'
            '<h2 id="analysis-progress">Analysis progress</h2>'
            f'{bar}<p>{completed} / {total} PR contexts analyzed · {total - completed} pending'
            f' · {repositories} {repository_label} · {observations} {observation_label}</p></section>'
        )
    content = (
        '<section aria-labelledby="principles"><div class="section-head">'
        f'<h2 id="principles">Principles</h2>{map_link}</div>{principle_list}</section>'
        '<section class="repositories" aria-labelledby="repositories">'
        f'<div class="section-head"><h2 id="repositories">Repositories</h2></div>{repository_list}</section>'
    )
    summary = profile_summary(len(principles), len(sources))
    detail_folder = folder / "principles"
    detail_folder.mkdir(parents=True, exist_ok=True)
    for filename, document in detail_pages.items():
        (detail_folder / filename).write_text(document, encoding="utf-8")
    copy_profile_assets(folder)
    avatar_url = None
    if avatar is not None:
        avatar_url = f"assets/profile-avatar{extension}"
        target = folder / avatar_url
        if avatar.resolve() != target.resolve():
            shutil.copyfile(avatar, target)
    for suffix in AVATAR_EXTENSIONS:
        relative = f"assets/profile-avatar{suffix}"
        if relative != avatar_url:
            (folder / relative).unlink(missing_ok=True)
    header = folder / "assets" / "profile-header.webp"
    if selected_theme:
        shutil.copyfile(ASSETS / "headers" / f"{selected_theme}.webp", header)
    else:
        header.unlink(missing_ok=True)
    (folder / "index.html").write_text(
        page(person, "", content, profile_summary=summary,
             header_art="assets/profile-header.webp" if selected_theme else None,
             discussion_scope=discussion_scope, avatar=avatar_url, analysis_progress=progress_section),
        encoding="utf-8",
    )
    if anonymize_repos:
        from .universe import export

        export(db, folder, person, principles=principles)
    print(f"Generated {len(detail_pages)} principle pages with {len(pulls)} evidence pages.")


def add_arguments(parser):
    parser.add_argument("--database", type=Path, help="Override the configured SQLite database")
    parser.add_argument("--folder", type=Path, required=True, help="Report folder")
    parser.add_argument("--output", type=Path, help="Write the HTML report to a separate folder")
    parser.add_argument("--anonymize-repos", action="store_true", help="Export repository aliases without original evidence pages")
    parser.add_argument("--repository", help="Default repository for legacy evidence references")
    parser.add_argument("--person", help="Name shown on the dashboard")
    parser.add_argument("--analysis", type=Path, help="JSON output from the analyze command")
    parser.add_argument("--header-theme", help="Override the configured profile theme")
    portrait = parser.add_mutually_exclusive_group()
    portrait.add_argument("--avatar", type=Path, help="Use a finished avatar image as-is")
    portrait.add_argument("--photo", type=Path, help="Redraw a local photo as a pixel-art avatar")
    parser.add_argument("--no-photo-prompt", action="store_true")
    parser.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    parser.add_argument("--person-id", help="Key under people in the YAML configuration")


def read_report_config(path):
    if not path.is_file():
        return {}
    import yaml

    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a YAML mapping.")
    return config


def report_database(args, config):
    return args.database or args.config.parent / config.get("database", "evidence.sqlite3")


def run(args):
    if args.anonymize_repos and args.output is None:
        raise ValueError("--anonymize-repos requires a new or empty --output folder")
    if args.anonymize_repos and args.output.resolve() == args.folder.resolve():
        raise ValueError("--output must differ from the source --folder")
    if args.anonymize_repos and args.output.is_dir() and any(args.output.iterdir()):
        raise ValueError("--output must be new or empty for an anonymized report")
    analysis = json.loads(args.analysis.read_text(encoding="utf-8")) if args.analysis else None
    config = read_report_config(args.config)
    people = config.get("people", {})
    person = args.person or (analysis or {}).get("person")
    person_id = args.person_id or (analysis or {}).get("person") or person
    if person_id is None and len(people) == 1:
        person_id = next(iter(people))
    configured = people.get(person_id)
    if args.person_id and configured is None:
        raise ValueError(f"No person {person_id!r} in {args.config}")
    curated = args.person is not None and (args.folder / "principles.json").is_file()
    use_saved = analysis is None and configured is not None and (args.person_id is not None or not curated)
    if use_saved:
        person = args.person or configured.get("name", person_id)
    if not person:
        raise ValueError("Select a configured profile with --person-id or provide a curated name with --person")
    requested = args.header_theme
    avatar = args.avatar
    photo = args.photo
    if configured:
        options = (configured or {}).get("profile", {})
        requested = requested or options.get("header_theme")
        if avatar is None and photo is None:
            if options.get("photo"):
                photo = args.config.parent / Path(options["photo"]).expanduser()
            elif options.get("avatar"):
                avatar = args.config.parent / Path(options["avatar"]).expanduser()
    from .portrait import optional_photo, prepared_avatar

    photo = optional_photo(photo, avatar, not args.no_photo_prompt)
    database = report_database(args, config)
    target = args.output or args.folder
    if use_saved:
        from .cli import model_config, person_config
        from .evidence import connect
        from .refresh import combined_profile

        if not database.is_file():
            raise FileNotFoundError(2, "Evidence database unavailable", database)
        connection = connect(database)
    else:
        connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    with closing(connection) as db:
        if use_saved:
            model = model_config(config) if "model" in config else None
            analysis = combined_profile(db, person_id, person_config(config, person_id), model, saved_only=True)
        render_universe = analysis is not None and not args.anonymize_repos
        with prepared_avatar(photo, avatar, config.get("avatar_generator")) as artwork:
            build(db, args.repository, target, person, analysis, requested or "auto",
                  universe=render_universe, avatar=artwork, source_folder=args.folder,
                  anonymize_repos=args.anonymize_repos)
        if render_universe:
            from .universe import export

            export(db, target, person, analysis)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(config=Path("evidence.yml"))
    add_arguments(parser)
    try:
        run(parser.parse_args())
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
