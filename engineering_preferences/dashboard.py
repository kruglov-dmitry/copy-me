"""Render a static evidence dashboard from curated claims and SQLite records."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from html import escape
import json
import re
import shutil
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit


ASSETS = Path(__file__).with_name("profile_assets")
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


def profile_heading(title, profile_summary, header_art, profile_asset_path):
    art = (
        f'<img class="profile-header-art" src="{text(header_art)}" alt="" width="2172" height="724">'
        if header_art else ""
    )
    return (
        f'<div class="profile-intro{" profile-with-art" if art else ""}">{art}'
        '<div class="profile-header-content">'
        f'<img class="avatar" src="{text(profile_asset_path)}icons/avatar.svg" '
        'alt="" width="72" height="72"><div>'
        f'<h1>{text(title)}</h1><p class="subtitle">Engineering principles</p>'
        f'<p class="profile-meta">{text(profile_summary)}</p></div></div></div>'
    )


def page(title, intro, content, asset_prefix="", profile_summary=None, icon=None,
         entry_label=None, header_art=None, profile_asset_path="assets/"):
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
        heading = profile_heading(title, profile_summary, header_art, profile_asset_path)
        layout = "wrap"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{text(title)} | Engineering profile</title>
<link rel="stylesheet" href="{text(profile_asset_path if profile_summary is not None else asset_prefix + "assets/")}profile.css"></head>
<body><header class="site-header"><div class="wrap topline">
<span class="wordmark"><span aria-hidden="true">▣</span> copy-me</span>
<small>Engineering profile</small></div></header>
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


def render_comment(record, label, highlighted=False):
    account = (record.get("user") or {}).get("login", "Unknown author")
    date = record.get("submitted_at") or record.get("created_at") or ""
    url = github_link(record.get("html_url"), "View on GitHub")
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


def build(db, repository, folder, person, analysis=None, header_theme="auto", *, universe=False):
    if analysis is None:
        principles = json.loads((folder / "principles.json").read_text(encoding="utf-8"))
    else:
        principles = principles_from_analysis(analysis)
    selected_theme = select_header_theme(principles, header_theme)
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
        pr_count = len({(source, number) for source, number, _ in seen})
        citation = (
            f'<span class="card-citations">{pr_count} cited {"PR" if pr_count == 1 else "PRs"}</span>'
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
        detail_pages[filename] = page(
            title,
            '<p class="breadcrumb"><a href="../index.html">← Engineering profile</a></p>',
            '<section class="skillbook-section" aria-labelledby="entry-principle">'
            '<h2 id="entry-principle">Principle</h2>'
            f'<p class="classification">{text(principle["classification"])}</p>'
            f'<p class="entry-conclusion">{conclusion}</p><dl>{fields}</dl></section>'
            '<section class="skillbook-section" aria-labelledby="entry-evidence">'
            '<h2 id="entry-evidence">Supporting evidence</h2>'
            '<div class="evidence-block"><p class="evidence-label">Original review discussions</p>'
            f'{evidence_list}</div></section>'
            '<section class="skillbook-section" aria-labelledby="entry-guidance">'
            '<h2 id="entry-guidance">Agent guidance</h2>'
            f'<div class="guidance-block"><p>{text(principle["guidance"])}</p></div></section>',
            "../",
            icon=icon,
            entry_label=f"{category} / Principle {index:02d}",
        )

    pages = {
        (source, number): evidence_page(
            read_pull(db, source, number), ids,
            "/".join(local_records[source][:2]) if source in local_records else source,
        )
        for (source, number), ids in references.items()
    }
    for (source, number), document in pages.items():
        evidence = folder / "evidence" / source
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / f"pr-{number}.html").write_text(document, encoding="utf-8")
    sources = sorted({source for source, _ in references})
    repository_items = "".join(
        f'<li>{github_link(f"https://github.com/{source}", source)}</li>' for source in sources
    )
    coverage = (analysis or {}).get("coverage")
    if coverage is not None:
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
        if universe or (folder / "universe" / "index.html").is_file() else ""
    )
    principle_list = (
        f'<ul class="skill-grid">{"".join(navigation)}</ul>'
        if navigation else '<p>No principles available.</p>'
    )
    repository_list = (
        f'<ul class="repository-list">{repository_items}</ul>'
        if sources else '<p>No repositories cited.</p>'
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
    header = folder / "assets" / "profile-header.webp"
    if selected_theme:
        shutil.copyfile(ASSETS / "headers" / f"{selected_theme}.webp", header)
    else:
        header.unlink(missing_ok=True)
    (folder / "index.html").write_text(
        page(person, "", content, profile_summary=summary,
             header_art="assets/profile-header.webp" if selected_theme else None),
        encoding="utf-8",
    )
    print(f"Generated {len(detail_pages)} principle pages with {len(pages)} evidence pages.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("evidence.sqlite3"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--repository", help="Default repository for legacy evidence references")
    parser.add_argument("--person", help="Name shown on the dashboard")
    parser.add_argument("--analysis", type=Path, help="JSON output from the analyze command")
    parser.add_argument("--header-theme", help="Override the configured profile theme")
    parser.add_argument("--config", type=Path, default=Path("evidence.yml"))
    parser.add_argument("--person-id", help="Key under people in the YAML configuration")
    args = parser.parse_args()
    analysis = json.loads(args.analysis.read_text(encoding="utf-8")) if args.analysis else None
    person = args.person or (analysis or {}).get("person")
    if not person:
        parser.error("--person is required for curated dashboards")
    requested = args.header_theme
    person_id = args.person_id or (analysis or {}).get("person") or person
    if requested is None and (args.person_id or args.config.is_file()):
        import yaml

        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        configured = config.get("people", {}).get(person_id)
        if args.person_id and configured is None:
            parser.error(f"No person {person_id!r} in {args.config}")
        requested = (configured or {}).get("profile", {}).get("header_theme")
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        build(db, args.repository, args.folder, person, analysis, requested or "auto")


if __name__ == "__main__":
    main()
