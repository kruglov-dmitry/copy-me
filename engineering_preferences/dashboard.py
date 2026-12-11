"""Render a static evidence dashboard from curated claims and SQLite records."""

import argparse
from collections import defaultdict
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit


STYLE = """
:root { color-scheme: light; font-family: system-ui, sans-serif; color: #172f32;
  background: #f3f5ef; line-height: 1.55; }
* { box-sizing: border-box; }
body { margin: 0; }
header { background: #153c3b; color: #fff; padding: 2rem 1rem; }
header a { color: #cbe9df; }
.wrap { max-width: 62rem; margin: auto; }
main { padding: 1rem; }
h1, h2, h3 { line-height: 1.2; }
h1 { margin: .35rem 0; font-size: clamp(2rem, 5vw, 3.25rem); }
a { color: #075b55; text-underline-offset: .15em; }
nav { margin: 1rem 0 2rem; }
article, .panel { background: white; border: 1px solid #cddbd3; border-radius: .6rem;
  padding: clamp(1rem, 3vw, 1.6rem); margin: 1rem 0; }
dt { font-weight: 650; } dd { margin: 0 0 .7rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; background: #eef4f0;
  border-radius: .35rem; padding: .8rem; }
summary { cursor: pointer; } .classification { color: #415e59; font-size: .9rem; }
:target { scroll-margin-top: 1rem; outline: 2px solid #288779; outline-offset: .2rem; }
"""


def text(value):
    return escape(str(value or ""))


def github_link(url, label):
    parsed = urlsplit(url or "")
    if parsed.scheme == "https" and parsed.netloc == "github.com":
        return f'<a href="{text(url)}">{text(label)}</a>'
    return text(label)


def page(title, intro, content):
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{text(title)}</title><style>{STYLE}</style></head>
<body><header><div class="wrap">{intro}<h1>{text(title)}</h1></div></header>
<main class="wrap">{content}</main></body></html>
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


def evidence_page(pr, references):
    pull = pr["pull"]
    number = pull["number"]
    kinds = {"inline": "Inline review comment", "reviews": "Review", "discussion": "PR comment"}
    records = {record["id"]: (kind, record) for kind in kinds for record in pr[kind]}
    sections = []
    shown = set()
    for comment_id in sorted(references):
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
        f'<section class="panel"><h2>PR description</h2>'
        f'<p>{github_link(pull.get("html_url"), f"Open PR #{number} on GitHub")}</p>'
        f'<pre>{text(pull.get("body") or "No description recorded.")}</pre></section>'
        f'<h2>Supporting comments</h2>{"".join(sections)}'
    )
    if other:
        content += f'<details class="panel"><summary>Other PR discussion ({len(other)})</summary>{"".join(other)}</details>'
    return page(f'PR #{number} · {pull["title"]}', '<a href="../index.html">All principles</a>', content)


def build(db, repository, folder, person):
    principles = json.loads((folder / "principles.json").read_text(encoding="utf-8"))
    references = defaultdict(set)
    navigation = []
    cards = []
    for index, principle in enumerate(principles, 1):
        title = text(principle["title"])
        navigation.append(f'<li><a href="#principle-{index}">{title}</a></li>')
        fields = "".join(
            f"<dt>{label}</dt><dd>{text(principle[key])}</dd>"
            for label, key in [
                ("Rationale", "rationale"), ("When it applies", "applicability"),
                ("Exceptions", "exceptions"), ("Agent guidance", "guidance"),
            ]
        )
        links = []
        for number, comment_id, description in principle["evidence"]:
            references[number].add(comment_id)
            links.append(
                f'<li><a href="evidence/pr-{number}.html#comment-{comment_id}">'
                f'PR #{number}</a> · {text(description)}</li>'
            )
        cards.append(
            f'<article id="principle-{index}"><h2>{title}</h2>'
            f'<p class="classification">{text(principle["classification"])}</p>'
            f'<p>{text(principle["principle"])}</p><dl>{fields}</dl>'
            f'<h3>Supporting evidence</h3><ul>{"".join(links)}</ul></article>'
        )

    pages = {
        number: evidence_page(read_pull(db, repository, number), ids)
        for number, ids in references.items()
    }
    evidence = folder / "evidence"
    evidence.mkdir(exist_ok=True)
    for number, document in pages.items():
        (evidence / f"pr-{number}.html").write_text(document, encoding="utf-8")
    about = (
        f'<p>Draft principles for human review, curated from {text(person)}’s '
        f'GitHub review discussions in <code>{text(repository)}</code>.</p>'
    )
    content = f'{about}<nav aria-label="Principles"><ul>{"".join(navigation)}</ul></nav>{"".join(cards)}'
    (folder / "index.html").write_text(
        page(f"{person} · Engineering principles", f"<p>{text(repository)}</p>", content),
        encoding="utf-8",
    )
    print(f"Generated {len(cards)} principles with {len(pages)} evidence pages.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("evidence.sqlite3"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--person", required=True, help="Name shown on the dashboard")
    args = parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        build(db, args.repository, args.folder, args.person)


if __name__ == "__main__":
    main()
