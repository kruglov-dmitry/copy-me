"""Render a static evidence dashboard from curated claims and SQLite records."""

import argparse
from collections import defaultdict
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


def card_style(title):
    return next(
        (style for prefix, style in CARD_STYLES.items() if title.casefold().startswith(prefix)),
        ("Engineering", "default"),
    )


def text(value):
    return escape(str(value or ""))


def github_link(url, label):
    parsed = urlsplit(url or "")
    if parsed.scheme == "https" and parsed.netloc == "github.com":
        return f'<a href="{text(url)}">{text(label)}</a>'
    return text(label)


def page(title, intro, content, asset_prefix="", profile_summary=None, icon=None):
    if profile_summary is None:
        title_block = f'<h1>{text(title)}</h1>'
        if icon:
            title_block = (
                '<div class="entry-heading"><div class="icon-slot">'
                f'<img class="card-icon" src="{asset_prefix}assets/icons/{icon}.png" '
                'alt="" width="64" height="64"></div>'
                f'{title_block}</div>'
            )
        heading = f'{intro}{title_block}'
        layout = "wrap entry"
    else:
        heading = (
            '<div class="profile-intro"><img class="avatar" src="assets/icons/avatar.svg" '
            'alt="" width="72" height="72"><div>'
            f'<h1>{text(title)}</h1><p class="subtitle">Engineering principles</p>'
            f'<p class="profile-meta">{text(profile_summary)}</p></div></div>'
        )
        layout = "wrap"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{text(title)} | Engineering profile</title>
<link rel="stylesheet" href="{asset_prefix}assets/profile.css"></head>
<body><header class="site-header"><div class="wrap topline">
<span class="wordmark"><span aria-hidden="true">▣</span> copy-me</span>
<small>Engineering profile</small></div></header>
<main class="{layout}">{heading}{content}</main></body></html>
"""


def read_pull(db, repository, number):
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
        for reference in item["evidence"]:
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
            "classification": "Model synthesis · draft",
            "evidence": evidence,
        })
    return principles


def build(db, repository, folder, person, analysis=None):
    if analysis is None:
        principles = json.loads((folder / "principles.json").read_text(encoding="utf-8"))
    else:
        principles = principles_from_analysis(analysis)
    references = defaultdict(set)
    navigation = []
    detail_pages = {}
    for index, principle in enumerate(principles, 1):
        title = principle["title"]
        conclusion = text(principle["principle"])
        filename = f"principle-{index}.html"
        category, icon = card_style(title)
        fields = "".join(
            f"<dt>{label}</dt><dd>{text(principle[key])}</dd>"
            for label, key in [
                ("Rationale", "rationale"), ("When it applies", "applicability"),
                ("Exceptions", "exceptions"), ("Agent guidance", "guidance"),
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
            links.append(
                f'<li><a href="../evidence/{text(source)}/pr-{number}.html#{anchor}">'
                f'{text(source)} #{number}</a>{detail}</li>'
            )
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
        detail_pages[filename] = page(
            title,
            '<p class="breadcrumb"><a href="../index.html">← Back to profile</a></p>',
            f'<p class="classification">{text(principle["classification"])}</p>'
            f'<p>{conclusion}</p><dl>{fields}</dl>'
            f'<h2>Supporting evidence</h2><ul>{"".join(links)}</ul>',
            "../",
            icon=icon,
        )

    pages = {
        (source, number): evidence_page(read_pull(db, source, number), ids, source)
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
    map_link = (
        '<a href="universe/index.html">Engineering Universe ↗</a>'
        if (folder / "universe" / "index.html").is_file() else ""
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
    count = len(principles)
    summary = f'{count} {"principle" if count == 1 else "principles"}'
    if sources:
        summary += f' · {len(sources)} {"repository" if len(sources) == 1 else "repositories"}'
    detail_folder = folder / "principles"
    detail_folder.mkdir(parents=True, exist_ok=True)
    for filename, document in detail_pages.items():
        (detail_folder / filename).write_text(document, encoding="utf-8")
    shutil.copytree(ASSETS, folder / "assets", dirs_exist_ok=True)
    (folder / "index.html").write_text(
        page(person, "", content, profile_summary=summary), encoding="utf-8"
    )
    print(f"Generated {len(detail_pages)} principle pages with {len(pages)} evidence pages.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("evidence.sqlite3"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--repository", help="Default repository for legacy evidence references")
    parser.add_argument("--person", help="Name shown on the dashboard")
    parser.add_argument("--analysis", type=Path, help="JSON output from the analyze command")
    args = parser.parse_args()
    analysis = json.loads(args.analysis.read_text(encoding="utf-8")) if args.analysis else None
    person = args.person or (analysis or {}).get("person")
    if not person:
        parser.error("--person is required for curated dashboards")
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        build(db, args.repository, args.folder, person, analysis)


if __name__ == "__main__":
    main()
