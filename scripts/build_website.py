"""Build and validate the public static site from a checked-in anonymized profile."""

from contextlib import closing
from html.parser import HTMLParser
import json
import locale
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit

from engineering_preferences import dashboard, universe

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "website"
FIXTURE = ROOT / "examples/website_demo/profile.json"
OUTPUT = ROOT / "build/copy-me"
PREFIX = "/copy-me/"
LANDING_FILES = ("index.html", "styles.css", "site.js")
EXTERNAL_HOSTS = {"github.com", "pypi.org", "docs.astral.sh", "cli.github.com", "docs.gitlab.com"}
PUBLIC_EXTENSIONS = {".css", ".html", ".js", ".json", ".png", ".svg", ".ttf", ".txt", ".webp"}
DEMO_FILES = {
    "index.html", "assets/profile.css", "assets/profile-header.webp", "assets/profile-avatar.png",
    "assets/fonts/OFL.txt", "assets/fonts/pixelify-sans.ttf", "assets/icons/avatar.svg",
    "assets/icons/default.png",
    "universe/index.html", "universe/universe.css", "universe/data.json",
    *(f"universe/assets/{name}.svg" for name in ("observatory", "planet", "terrain")),
    *(f"assets/icons/{icon}.png" for _, icon in dashboard.CARD_STYLES.values()),
}
DEMO_PAGES = re.compile(r"principles/principle-[1-9][0-9]*\.html")
CSS_URL = re.compile(r"""url\(\s*["']?([^"')]+)["']?\s*\)""")
REPOSITORY_ALIAS = re.compile(r"Repository [0-9]{2}")
CHANGE_ALIAS = re.compile(r"Change [0-9]{2}")
PRINCIPLE_TEXT = {"title", "principle", "classification", "rationale", "applicability",
                  "exceptions", "guidance", "category"}
SOURCE_REFERENCE = re.compile(r"[a-z][a-z0-9+.-]*://|www\.|(?:^|\W)(?:PR|MR|pull request|merge request)\s*[#!]?\s*[0-9]+", re.I)


def public_profile():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if set(fixture) != {"person", "principles"}:
        raise ValueError("Unexpected fields in the public profile")
    for item in fixture["principles"]:
        if set(item) != PRINCIPLE_TEXT | {"anonymous_evidence"}:
            raise ValueError("Unexpected fields in a public principle")
        if any(not isinstance(item[field], str) or SOURCE_REFERENCE.search(item[field]) for field in PRINCIPLE_TEXT):
            raise ValueError("Public principle text contains a source reference")
        citations = item["anonymous_evidence"]
        if not citations or any(not REPOSITORY_ALIAS.fullmatch(repo) or not CHANGE_ALIAS.fullmatch(change)
                                for repo, change in citations):
            raise ValueError("Public citations must contain repository and change aliases only")
    return fixture


def add_demo_navigation(stage, demo):
    for page in demo.rglob("*.html"):
        depth = len(page.relative_to(stage).parts) - 1
        root = "../" * depth
        content = page.read_text(encoding="utf-8")
        nav = (f'<nav class="demo-banner" aria-label="Demo navigation"><a href="{root}index.html">← copy-me</a>'
               f'<span>Anonymized profile · Original evidence omitted</span></nav>')
        content = content.replace("</head>", f'<link rel="stylesheet" href="{root}styles.css">\n'
                                  f'<link rel="icon" href="{root}demo/assets/icons/avatar.svg">\n</head>', 1)
        if content.count("<body>") != 1:
            raise ValueError(f"Cannot insert the anonymized demo banner in {page}")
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
        if path.suffix not in {".html", ".css", ".json", ".js"}:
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

    data = json.loads((stage / "demo/universe/data.json").read_text(encoding="utf-8"))
    cards = sorted((stage / "demo/principles").glob("principle-*.html"))
    if len(cards) != len(fixture["principles"]) or len(data["categories"]) != len(cards) or not data["relationships"]:
        raise ValueError("Anonymized profile or Engineering Universe is incomplete")
    for category in data["categories"]:
        citations = category["principle"]["evidence"]
        if category["discussion_count"] != len(citations) or not citations:
            raise ValueError("Universe citations must agree with the fixture")
        pending.append(("demo/universe/index.html", category["icon"]))
        for citation in citations:
            if (set(citation) != {"repository", "pr", "note"}
                    or not REPOSITORY_ALIAS.fullmatch(citation["repository"])
                    or not CHANGE_ALIAS.fullmatch(citation["pr"])):
                raise ValueError("Universe contains a non-anonymized citation")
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
    fixture = public_profile()
    with TemporaryDirectory(prefix="copy-me-pages-") as work:
        stage = Path(work) / "site"
        stage.mkdir()
        (stage / ".nojekyll").touch()
        for filename in LANDING_FILES:
            shutil.copyfile(SOURCE / filename, stage / filename)
        demo = stage / "demo"
        # Only the pre-sanitized fixture enters the build. No local SQLite file is opened.
        principles = [{**item, "evidence": []} for item in fixture["principles"]]
        source = Path(work)
        (source / "principles.json").write_text(json.dumps(principles), encoding="utf-8")
        with closing(sqlite3.connect(":memory:")) as db:
            dashboard.build(db, None, demo, fixture["person"], header_theme="architect", universe=True,
                            avatar=FIXTURE.with_name("avatar.png"), source_folder=source)
            universe.export(db, demo, fixture["person"], principles=principles)
        for unused in (".DS_Store", "annotation.js"):
            (demo / "assets" / unused).unlink(missing_ok=True)
        add_demo_navigation(stage, demo)
        validate(stage, fixture)
        if OUTPUT.exists():
            shutil.rmtree(OUTPUT)
        shutil.copytree(stage, OUTPUT)
    size = sum(path.stat().st_size for path in OUTPUT.rglob("*") if path.is_file())
    print(f"Built {OUTPUT.relative_to(ROOT)} · {size:,} bytes")


if __name__ == "__main__":
    main()
