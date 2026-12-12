"""Export a standalone pixel-art map for the first seven curated principles."""

import argparse
from contextlib import closing
from html import escape
import json
from pathlib import Path
import shutil
import sqlite3

from .dashboard import ASSETS, card_style, evidence_page, evidence_reference, read_pull


WEB = Path(__file__).with_name("universe_web")
LABELS = ("Review scope", "Reuse", "Verification", "Edge cases", "Compatibility",
          "Proportionality", "Operations")
THEMES = {
    (0, 5): "Keeping scope appropriate makes a change easier to review.",
    (1, 5): "Reusing a suitable abstraction can keep the immediate change smaller.",
    (2, 3): "Alternate paths identify specific behaviors to verify.",
    (2, 6): "Runnable operational instructions help reproduce verification.",
    (3, 4): "Existing state is a separate path that warrants a concrete outcome.",
    (4, 6): "Deployment and recovery decisions need operational context.",
}


def export(db, folder, person):
    principles = json.loads((folder / "principles.json").read_text(encoding="utf-8"))[:len(LABELS)]
    output = folder / "universe"
    output.mkdir(exist_ok=True)
    categories = []
    pulls = {}
    references = {}
    for name, principle in zip(LABELS, principles):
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
            evidence[repository, number, comment] = {
                "repository": repository, "pr": number, "comment": comment, "note": note,
                "body": source.get("body"), "github": source.get("html_url"),
                "local": f"../evidence/{repository}/pr-{number}.html#{anchor}",
            }
        categories.append({
            "name": name, "discussion_count": len(evidence),
            "icon": f"../assets/icons/{card_style(principle['title'])[1]}.png",
            "principle": {**principle, "evidence": list(evidence.values())},
        })

    relationships = []
    for i, category in enumerate(categories):
        left = {(ref["repository"], ref["pr"]) for ref in category["principle"]["evidence"]}
        for j in range(i + 1, len(categories)):
            right = {(ref["repository"], ref["pr"]) for ref in categories[j]["principle"]["evidence"]}
            shared = sorted(left & right)
            theme = THEMES.get((i, j))
            if shared or theme:
                citations = ", ".join(f"{repository} #{number}" for repository, number in shared)
                reason = " ".join(part for part in (theme, f"Shared PRs: {citations}." if shared else "") if part)
                relationships.append({"source": i, "target": j, "reason": reason, "shared_prs": shared})

    shutil.copytree(ASSETS, folder / "assets", dirs_exist_ok=True)
    for (repository, number), pr in pulls.items():
        path = folder / "evidence" / repository / f"pr-{number}.html"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(evidence_page(pr, references[repository, number], repository), encoding="utf-8")

    data = json.dumps({"categories": categories, "relationships": relationships}, ensure_ascii=False, indent=2)
    (output / "data.json").write_text(data + "\n", encoding="utf-8")
    # Inline the same JSON so the map also opens directly from a local file.
    template = (WEB / "index.html").read_text(encoding="utf-8")
    html = template.replace("__PERSON__", escape(person)).replace("__DATA__", data.replace("<", "\\u003c"))
    (output / "index.html").write_text(html, encoding="utf-8")
    for filename in ("universe.css", "universe.js"):
        shutil.copyfile(WEB / filename, output / filename)
    shutil.copytree(WEB / "assets", output / "assets", dirs_exist_ok=True)
    print(f"Exported {len(categories)} categories and {len(relationships)} relationships to {output}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("evidence.sqlite3"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--person", required=True)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        export(db, args.folder, args.person)


if __name__ == "__main__":
    main()
