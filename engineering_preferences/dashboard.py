"""Render a static evidence dashboard from curated claims and SQLite records."""

import argparse
from collections import defaultdict
from contextlib import closing
from html import escape
import json
import re
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit


STYLE = """
:root {
  color-scheme: dark;
  --canvas: #211a1b;
  --panel: #302526;
  --surface: #271f20;
  --line: #604842;
  --text: #f4e3cc;
  --muted: #d3bca7;
  --amber: #ffc184;
  --mint: #a9d8b8;
  font: 16px/1.65 ui-monospace, "SFMono-Regular", Consolas, "Liberation Mono", monospace;
  color: var(--text);
  background: var(--canvas);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: radial-gradient(ellipse at 18% 0%, #432a29 0, transparent 38rem),
    radial-gradient(#4b3633 1px, transparent 1px) 0 0 / 16px 16px;
}
.wrap { width: min(100% - 3rem, 68rem); margin-inline: auto; }
header { padding: clamp(2rem, 6vw, 4.5rem) 0 1rem; }
.terminal {
  border: 2px solid var(--line);
  background: var(--surface);
  box-shadow: 6px 6px 0 #161113;
}
.terminal-bar {
  display: flex;
  align-items: center;
  gap: .75rem;
  padding: .5rem 1rem;
  border-bottom: 2px solid var(--line);
  background: #3c2d2b;
  color: var(--muted);
  font-size: .82rem;
}
.terminal-lights {
  width: 7px;
  height: 7px;
  margin-right: 22px;
  flex: none;
  background: #e58b78;
  box-shadow: 11px 0 #ffc184, 22px 0 #a9d8b8;
}
.terminal-body { padding: clamp(1.15rem, 4vw, 2.8rem); }
.prompt { display: flex; align-items: baseline; gap: .65rem; color: var(--mint); }
.prompt p { margin: 0; }
h1, h2, h3 { line-height: 1.24; overflow-wrap: anywhere; }
h1 { margin: .55rem 0 0; font-size: clamp(1.75rem, 4.9vw, 3.55rem); letter-spacing: -.055em; }
h2 { margin: 0 0 .75rem; font-size: clamp(1.13rem, 3vw, 1.45rem); }
h3 { margin: 1rem 0 .45rem; color: var(--amber); font-size: 1rem; }
main { padding: 1rem 0 3rem; }
a { color: var(--mint); text-underline-offset: .22em; overflow-wrap: anywhere; }
a:hover { color: var(--amber); }
a:focus-visible, summary:focus-visible { outline: 2px dashed var(--amber); outline-offset: 4px; }
nav { margin: 1.5rem 0 2rem; }
nav ul { list-style: none; padding: 0; margin: 0; }
nav li { margin: .25rem 0; }
nav a::before { content: "> "; color: var(--amber); }
article, .panel, nav {
  background: var(--panel);
  border: 2px solid var(--line);
  box-shadow: 4px 4px 0 #161113;
  padding: clamp(1rem, 3vw, 1.55rem);
  margin: 1rem 0;
}
article[id] { border-left-color: var(--amber); }
article > p:first-of-type { margin-top: .5rem; }
dt { color: var(--amber); font-weight: 700; }
dd { margin: 0 0 .8rem; }
li { margin-block: .35rem; }
pre {
  margin: .7rem 0;
  padding: .85rem 1rem;
  border: 1px solid var(--line);
  background: #211a1b;
  color: var(--text);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: inherit;
  font-size: .9rem;
  tab-size: 4;
}
code { color: var(--mint); overflow-wrap: anywhere; }
summary { cursor: pointer; color: var(--amber); }
details[open] > summary { margin-bottom: .75rem; }
.classification {
  display: inline-block;
  margin: 0;
  padding: .1rem .5rem;
  border: 1px solid #6c5549;
  color: var(--muted);
  font-size: .82rem;
}
:target { scroll-margin-top: 1rem; outline: 2px solid var(--mint); outline-offset: 3px; }
@media (max-width: 36rem) {
  .wrap { width: calc(100% - 1.6rem); }
  .terminal-bar { padding-inline: .75rem; }
  article, .panel, nav { box-shadow: 3px 3px 0 #161113; }
}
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
<body><header><div class="wrap terminal">
<div class="terminal-bar"><span class="terminal-lights" aria-hidden="true"></span>copy-me / evidence</div>
<div class="terminal-body"><div class="prompt"><span aria-hidden="true">$</span>{intro}</div>
<h1>{text(title)}</h1></div></div></header>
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
    intro = f'<a href="../../../index.html">All principles</a> · {text(repository)}'
    return page(f'PR #{number} · {pull["title"]}', intro, content)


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
                f'<li><a href="evidence/{text(source)}/pr-{number}.html#{anchor}">'
                f'{text(source)} #{number}</a>{detail}</li>'
            )
        cards.append(
            f'<article id="principle-{index}"><h2>{title}</h2>'
            f'<p class="classification">{text(principle["classification"])}</p>'
            f'<p>{text(principle["principle"])}</p><dl>{fields}</dl>'
            f'<h3>Supporting evidence</h3><ul>{"".join(links)}</ul></article>'
        )

    pages = {
        (source, number): evidence_page(read_pull(db, source, number), ids, source)
        for (source, number), ids in references.items()
    }
    for (source, number), document in pages.items():
        evidence = folder / "evidence" / source
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / f"pr-{number}.html").write_text(document, encoding="utf-8")
    sources = ", ".join(sorted({source for source, _ in references}))
    about = (
        f'<p>Draft principles for human review, consolidated across {text(person)}’s '
        f'GitHub review discussions in <code>{text(sources)}</code>.</p>'
        if sources else '<p>No evidence-backed principles were generated.</p>'
    )
    content = f'{about}<nav aria-label="Principles"><ul>{"".join(navigation)}</ul></nav>{"".join(cards)}'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(
        page(f"{person} · Engineering principles", "<p>Engineering profile</p>", content),
        encoding="utf-8",
    )
    print(f"Generated {len(cards)} principles with {len(pages)} evidence pages.")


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
