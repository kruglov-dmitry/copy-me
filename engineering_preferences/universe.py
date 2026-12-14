"""Export a standalone pixel-art map of all current principles."""

import argparse
from contextlib import closing
from html import escape
import json
from pathlib import Path
import shutil
import sqlite3

from .dashboard import (
    card_style, copy_profile_assets, evidence_page, evidence_reference, principles_from_analysis,
    read_pull, read_report_config, report_database,
)


WEB = Path(__file__).with_name("universe_web")
LABELS = {
    "Delivery": "Review scope", "Testing": "Verification", "Correctness": "Edge cases",
    "Scope": "Proportionality",
}
THEMES = {
    frozenset(("Delivery", "Scope")): "Keeping scope appropriate makes a change easier to review.",
    frozenset(("Reuse", "Scope")): "Reusing a suitable abstraction can keep the immediate change smaller.",
    frozenset(("Testing", "Correctness")): "Alternate paths identify specific behaviors to verify.",
    frozenset(("Testing", "Operations")): "Runnable operational instructions help reproduce verification.",
    frozenset(("Correctness", "Compatibility")): "Existing state warrants a concrete outcome.",
    frozenset(("Compatibility", "Operations")): "Deployment decisions need operational context.",
}


def export(db, folder, person, analysis=None, *, principles=None):
    if principles is None:
        if analysis is None:
            principles = json.loads((folder / "principles.json").read_text(encoding="utf-8"))
        else:
            principles = principles_from_analysis(analysis)
    output = folder / "universe"
    output.mkdir(exist_ok=True)
    categories = []
    pulls = {}
    references = {}
    for principle in principles:
        category, icon = card_style(principle["title"], principle.get("category"))
        name = LABELS.get(category, category)
        if any(other["name"] == name for other in categories):
            name = principle["title"]
        evidence = {}
        for entry in principle["evidence"]:
            repository, number, comment, note = evidence_reference(entry, None)
            key = repository, number
            if key not in pulls:
                pulls[key] = read_pull(db, *key)
                references[key] = set()
            pr = pulls[key]
            references[key].add(comment)
            source = pr["pull"]
            if comment is not None:
                source = next(
                    item for group in ("inline", "reviews", "discussion")
                    for item in pr[group] if item["id"] == comment
                )
            anchor = "pr-description" if comment is None else f"comment-{comment}"
            label = repository
            if repository.startswith("records/"):
                host, project = db.execute("SELECT host,repository FROM changes WHERE id=?",
                                        (repository.split("/")[1],)).fetchone()
                label = f"{host}/{project}"
            evidence[repository, number, comment] = {
                "repository": label, "pr": number, "comment": comment, "note": note,
                "body": source.get("body"), "github": source.get("html_url"),
                "local": f"../evidence/{repository}/pr-{number}.html#{anchor}",
            }
        for alias, change in principle.get("anonymous_evidence", []):
            evidence[alias, change, None] = {
                "repository": alias, "pr": change, "note": "Original discussion omitted.",
            }
        for ref in principle.get("unavailable_evidence", []):
            evidence[ref["pr"], None, ref.get("comment")] = {
                "repository": f"Imported {ref['provider']} observation",
                "pr": ref["pr"][:12], "comment": ref.get("comment"),
                "note": "Original evidence is unavailable locally.",
                "github": ref.get("comment_url") or ref.get("url"),
            }
        categories.append({
            "name": name, "category": category, "discussion_count": len(evidence),
            "icon": f"../assets/icons/{icon}.png",
            "principle": {**principle, "evidence": list(evidence.values())},
        })

    relationships = []
    for i, category in enumerate(categories):
        left = {(ref["repository"], ref["pr"]) for ref in category["principle"]["evidence"]}
        for j in range(i + 1, len(categories)):
            right = {(ref["repository"], ref["pr"]) for ref in categories[j]["principle"]["evidence"]}
            shared = sorted(left & right)
            theme = THEMES.get(frozenset((category["category"], categories[j]["category"])))
            if shared or theme:
                citations = ", ".join(f"{repository} #{number}" if isinstance(number, int)
                                      else f"{repository} · {number}" for repository, number in shared)
                reason = " ".join(part for part in (theme, f"Shared changes: {citations}." if shared else "") if part)
                relationships.append({"source": i, "target": j, "reason": reason, "shared_prs": shared})

    copy_profile_assets(folder)
    for (repository, number), pr in pulls.items():
        path = folder / "evidence" / repository / f"pr-{number}.html"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(evidence_page(pr, references[repository, number], repository), encoding="utf-8")

    data = json.dumps({"categories": categories, "relationships": relationships}, ensure_ascii=False, indent=2)
    (output / "data.json").write_text(data + "\n", encoding="utf-8")
    # Inline the same JSON so the map also opens directly from a local file.
    template = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "universe.js").read_text(encoding="utf-8")
    status = ("Enable JavaScript to explore the map, or open List view."
              if categories else "This report contains no synthesized principles to display.")
    html = (template.replace("__MAP_STATUS__", status).replace("__MAP_SCRIPT__", script)
            .replace("__DATA__", data.replace("<", "\\u003c")).replace("__PERSON__", escape(person), 1))
    (output / "index.html").write_text(html, encoding="utf-8")
    shutil.copyfile(WEB / "universe.css", output / "universe.css")
    shutil.copytree(WEB / "assets", output / "assets", dirs_exist_ok=True)
    print(f"Exported {len(categories)} categories and {len(relationships)} relationships to {output}.")


def add_arguments(parser):
    parser.add_argument("--database", type=Path, help="Override the configured SQLite database")
    parser.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--person", required=True)
    parser.add_argument("--analysis", type=Path, help="Render the synthesized analysis JSON")


def run(args):
    analysis = json.loads(args.analysis.read_text(encoding="utf-8")) if args.analysis else None
    database = report_database(args, read_report_config(args.config))
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        export(db, args.folder, args.person, analysis)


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
