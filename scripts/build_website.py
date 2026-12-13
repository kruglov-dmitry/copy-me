"""Build and validate the public static site from explicitly synthetic inputs."""

from contextlib import closing
from datetime import date
from html.parser import HTMLParser
import json
import locale
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit

from engineering_preferences import analysis, dashboard, evidence, records, universe

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "website"
FIXTURE = ROOT / "examples/website_demo/profile.json"
OUTPUT = ROOT / "build/copy-me"
PREFIX = "/copy-me/"
HOST = "example.invalid"
LANDING_FILES = ("index.html", "styles.css", "site.js")
EXTERNAL_HOSTS = {"github.com", "pypi.org", "docs.astral.sh", "cli.github.com", "docs.gitlab.com"}
PUBLIC_EXTENSIONS = {".css", ".gif", ".html", ".js", ".json", ".md", ".png", ".svg", ".ttf", ".txt", ".webp"}
DEMO_FILES = {
    "index.html", "analysis.md", "assets/profile.css", "assets/profile-header.webp",
    "assets/fonts/OFL.txt", "assets/fonts/pixelify-sans.ttf", "assets/icons/avatar.svg",
    "assets/icons/default.png", "skills/engineering-procedure-1/SKILL.md",
    "universe/index.html", "universe/universe.css", "universe/data.json",
    *(f"universe/assets/{name}.svg" for name in ("observatory", "planet", "terrain")),
    *(f"assets/icons/{icon}.png" for _, icon in dashboard.CARD_STYLES.values()),
}
DEMO_PAGES = re.compile(r"(?:principles/principle-[1-9][0-9]*|evidence/records/[a-f0-9]{64}/pr-[1-9][0-9]*)\.html")
CSS_URL = re.compile(r"""url\(\s*["']?([^"')]+)["']?\s*\)""")
MARKDOWN_LINK = re.compile(r"\]\(([^)]+)\)")


def demo_analysis(db, fixture):
    citations = {}
    coverage = {}
    for change in fixture["changes"]:
        repo, number = change["repository"], change["number"]
        if not re.fullmatch(r"sample/[a-z-]+", repo) or repo not in fixture["repositories"]:
            raise ValueError(f"Only synthetic sample repositories may be published: {repo}")
        timestamp = date.fromisoformat(change["date"]).isoformat() + "T12:00:00Z"
        comment = number * 10
        payload = {
            "pull": {"number": number, "title": change["title"], "body": change["description"],
                     "created_at": timestamp, "updated_at": timestamp, "user": {"login": "fixture-author"}},
            "inline": [], "reviews": [],
            "discussion": [
                {"id": comment, "body": change["review"], "user": {"login": "mara-fixture"},
                 "created_at": timestamp},
                {"id": comment + 1, "body": change["reply"], "user": {"login": "fixture-author"},
                 "created_at": timestamp},
            ],
        }
        record = records.change_record("github", HOST, repo, repo, payload)
        records.save_change(db, record)
        target = f"evidence/records/{record['id']}/pr-{number}.html"
        citations[number] = {"pr": record["id"], "provider": "github", "repository": repo, "number": number,
                             "comment_id": comment, "source_available": True, "url": target,
                             "comment_url": f"{target}#comment-{comment}"}
        coverage[repo] = {"provider": "github", "host": HOST, "repository": repo}
    principles, observations = [], []
    for item in fixture["principles"]:
        refs = [citations[number] for number in item["references"]]
        principles.append({key: value for key, value in item.items() if key not in {"references", "observation"}}
                          | {"evidence": refs})
        observations.append({"text": item["observation"], "origin": "explicit", "rationale": "Authored fixture.",
                             "evidence": refs})
    return {"person": fixture["person"], "model": "Synthetic example, no model used",
            "discussion_count": len(citations), "coverage": list(coverage.values()),
            "principles": principles, "observations": observations}


def add_demo_navigation(stage, demo):
    for page in demo.rglob("*.html"):
        depth = len(page.relative_to(stage).parts) - 1
        root = "../" * depth
        content = page.read_text(encoding="utf-8")
        notes = f' · <a href="{root}demo/analysis.md">Analysis notes</a>' if page == demo / "index.html" else ""
        nav = (f'<nav class="demo-banner" aria-label="Demo navigation"><a href="{root}index.html">← copy-me</a>'
               f'<span>Synthetic demo · Authored evidence and principles{notes}</span></nav>')
        content = content.replace("</head>", f'<link rel="stylesheet" href="{root}styles.css">\n'
                                  f'<link rel="icon" href="{root}demo/assets/icons/avatar.svg">\n</head>', 1)
        if content.count("<body>") != 1:
            raise ValueError(f"Cannot insert the synthetic demo banner in {page}")
        page.write_text(content.replace("<body>", f"<body>{nav}", 1), encoding="utf-8")


class PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in {"href", "src"} and value:
                self.links.append(value)
            if key == "id":
                self.ids.add(value)


def validate(stage, fixture):
    files = sorted(path for path in stage.rglob("*") if path.is_file() or path.is_symlink())
    pages = {}
    pending = []
    for path in files:
        relative = path.relative_to(stage).as_posix()
        if path.is_symlink() or (path.suffix not in PUBLIC_EXTENSIONS and relative != ".nojekyll"):
            raise ValueError(f"Unexpected public artifact {relative}")
        if relative not in LANDING_FILES and relative != ".nojekyll":
            demo_path = relative.removeprefix("demo/")
            if demo_path == relative or (demo_path not in DEMO_FILES and not DEMO_PAGES.fullmatch(demo_path)):
                raise ValueError(f"Unexpected demo artifact {relative}")
        if path.suffix not in {".html", ".css", ".md", ".json", ".js"}:
            continue
        content = path.read_text(encoding="utf-8")
        if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:ghp_|github_pat_|sk-proj-)[a-zA-Z0-9_]{12,}", content):
            raise ValueError(f"Possible credential in {relative}")
        if path.suffix == ".html":
            doc = PageLinks()
            doc.feed(content)
            pages[relative] = doc
            pending.extend((relative, ref) for ref in doc.links)
        elif path.suffix == ".css":
            pending.extend((relative, ref) for ref in CSS_URL.findall(content))
        elif path.suffix == ".md":
            pending.extend((relative, ref) for ref in MARKDOWN_LINK.findall(content))

    data = json.loads((stage / "demo/universe/data.json").read_text(encoding="utf-8"))
    cards = sorted((stage / "demo/principles").glob("principle-*.html"))
    if len(cards) != len(fixture["principles"]) or len(data["categories"]) != len(cards) or not data["relationships"]:
        raise ValueError("Synthetic profile or Engineering Universe is incomplete")
    if len(list((stage / "demo/evidence").rglob("pr-*.html"))) != len(fixture["changes"]):
        raise ValueError("Synthetic evidence pages are incomplete")
    for category in data["categories"]:
        citations = category["principle"]["evidence"]
        if category["discussion_count"] != len(citations) or not citations:
            raise ValueError("Universe citations must agree with the fixture")
        pending.append(("demo/universe/index.html", category["icon"]))
        for citation in citations:
            if not citation["repository"].startswith(f"{HOST}/sample/") or citation["github"]:
                raise ValueError("Universe contains a non-fixture source")
            pending.append(("demo/universe/index.html", citation["local"]))
    for source, link in pending:
        parsed = urlsplit(link.strip())
        if parsed.scheme or parsed.netloc:
            if parsed.scheme == "data":
                continue
            if parsed.scheme != "https" or parsed.hostname not in EXTERNAL_HOSTS or parsed.username or parsed.password:
                raise ValueError(f"Unexpected external link in {source}: {link}")
            continue
        if parsed.path.startswith("/"):
            raise ValueError(f"Root-relative link in {source}: {link}")
        path = unquote(urlsplit(urljoin(PREFIX + source, link)).path)
        if not path.startswith(PREFIX):
            raise ValueError(f"Link leaves the Pages subpath in {source}: {link}")
        target = path.removeprefix(PREFIX)
        if path.endswith("/"):
            target += "index.html"
        if not (stage / target).is_file() or (parsed.fragment and target in pages and parsed.fragment not in pages[target].ids):
            raise ValueError(f"Broken link in {source}: {link}")
    print(f"Validated {len(files)} public files and {len(pending)} links/resources under {PREFIX}")


def main():
    locale.setlocale(locale.LC_TIME, "C")
    if OUTPUT.parent.is_symlink() or OUTPUT.is_symlink():
        raise ValueError("The website build output must not use a symlink")
    OUTPUT.parent.mkdir(exist_ok=True)
    if OUTPUT.exists() and not (OUTPUT / ".nojekyll").is_file():
        raise ValueError(f"{OUTPUT} is not a generated website directory")
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with TemporaryDirectory(prefix="copy-me-pages-") as work:
        stage = Path(work) / "site"
        stage.mkdir()
        (stage / ".nojekyll").touch()
        for filename in LANDING_FILES:
            shutil.copyfile(SOURCE / filename, stage / filename)
        demo = stage / "demo"
        # Start from an empty database. The site has no dependency on local configuration or evidence.
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.executescript(evidence.SCHEMA + records.SCHEMA)
            sample = demo_analysis(db, fixture)
            dashboard.build(db, None, demo, sample["person"], sample, "architect", universe=True)
            universe.export(db, demo, sample["person"], sample)
        # The production renderer copies shared assets used by the local workspace.
        for unused in (".DS_Store", "annotation.js"):
            (demo / "assets" / unused).unlink(missing_ok=True)
        (demo / "analysis.md").write_text(
            "Synthetic example. Evidence, observations, and principles were authored for this demonstration.\n\n"
            + analysis.render_profile(sample), encoding="utf-8",
        )
        skills = [
            {**item, "evidence": [{**ref, "url": "../../" + ref["url"], "comment_url": "../../" + ref["comment_url"]}
                                  for ref in item["evidence"]]}
            for item in sample["principles"] if item.get("procedure")
        ]
        analysis.write_skills(demo / "skills", skills)
        add_demo_navigation(stage, demo)
        validate(stage, fixture)
        if OUTPUT.exists():
            shutil.rmtree(OUTPUT)
        shutil.copytree(stage, OUTPUT)
    size = sum(path.stat().st_size for path in OUTPUT.rglob("*") if path.is_file())
    print(f"Built {OUTPUT.relative_to(ROOT)} · {size:,} bytes")


if __name__ == "__main__":
    main()
