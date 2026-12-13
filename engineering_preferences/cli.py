"""Collect PR conversations and turn them into a local engineering profile."""

from contextlib import closing, contextmanager
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
import json
from pathlib import Path
import re
from shutil import which
import subprocess
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from time import monotonic
from types import SimpleNamespace
from typing import Annotated

import typer
from typer.core import TyperGroup
import yaml

from . import dashboard, universe
from .analysis import analyze, render_profile, write_skills
from .evidence import collect, connect
from .github import GitHub
from .gitlab import GitLab, collect_gitlab
from .portable import import_bundle, read_manifest, read_records, write_export
from .records import saved_identities
from .local_git import collect_local, local_contexts


GITHUB_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GITLAB_PROJECT = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
LOGIN = re.compile(r"[^\s/]+")


def read_config(path):
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a YAML mapping.")
    return config


def load_config(path):
    config = read_config(path)
    repositories = config.get("repositories", [])
    if not isinstance(repositories, list) or any(
        not isinstance(repo, str) or not GITHUB_REPOSITORY.fullmatch(repo)
        for repo in repositories
    ):
        raise ValueError("Set repositories to a list of GitHub owner/repository names.")
    config["repositories"] = list(dict.fromkeys(repo.lower() for repo in repositories))
    local = config.get("local_repositories", [])
    if not isinstance(local, list) or any(not isinstance(item, str) or not item for item in local):
        raise ValueError("Set local_repositories to a list of paths.")
    config["local_repositories"] = list(dict.fromkeys(
        (path.parent / Path(item).expanduser()).resolve() for item in local
    ))
    gitlab = config.get("gitlab_repositories", {})
    if not isinstance(gitlab, dict) or any(
        not valid_host(host) or not isinstance(projects, list) or any(
            not isinstance(project, str) or not GITLAB_PROJECT.fullmatch(project)
            for project in projects
        ) for host, projects in gitlab.items()
    ):
        raise ValueError("Set gitlab_repositories to a mapping from hosts to project paths.")
    config["gitlab_repositories"] = {host.lower(): list(dict.fromkeys(projects))
                                      for host, projects in gitlab.items()}
    return config


def valid_host(host):
    return isinstance(host, str) and bool(re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", host))


def person_config(config, name):
    people = config.get("people", {})
    person = people.get(name) if isinstance(people, dict) else None
    if not isinstance(person, dict):
        raise ValueError("The selected person must be configured under people.")
    for key in ("github", "emails"):
        values = person.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"The person's {key} must be a list of strings.")
    gitlab = person.get("gitlab", {})
    if not isinstance(gitlab, dict) or any(
        not valid_host(host) or not isinstance(logins, list)
        or any(not isinstance(login, str) for login in logins)
        for host, logins in gitlab.items()
    ):
        raise ValueError("Set the person's gitlab accounts as a mapping from hosts to login lists.")
    return person


def model_config(config):
    model = config.get("model")
    if not isinstance(model, dict):
        raise ValueError("Configure model.id and model.command in the YAML configuration.")
    model_id = model.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("Set model.id in the YAML configuration to a model supported by model.command.")
    if model_id.strip() == "provider/model-version":
        raise ValueError(
            "Replace the example model.id 'provider/model-version' in the YAML configuration "
            "with a model supported by model.command, such as 'claude-opus-5-5' for the Claude adapter."
        )
    command = model.get("command")
    if (not isinstance(command, list) or not command
            or any(not isinstance(part, str) for part in command) or not command[0].strip()):
        raise ValueError("Set model.command to a list containing the executable and arguments.")
    return model


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def prompt_list(label, valid, expected, *, normalize=str):
    while True:
        values = [normalize(item.strip()) for item in input(f"{label} (comma-separated): ").split(",")
                  if item.strip()]
        if values and all(valid(value) for value in values):
            return list(dict.fromkeys(values))
        print(f"Enter {expected}.", file=sys.stderr)


def merge_list(mapping, key, values, *, normalize=str):
    combined = mapping.get(key, []) + values
    unique = {}
    for value in combined:
        unique.setdefault(normalize(value), value)
    mapping[key] = list(unique.values())


def merge_host_list(mapping, host, values, *, normalize=str):
    # The config loader treats hostnames as case-insensitive.
    combined = []
    for key in list(mapping):
        if key.lower() == host:
            combined.extend(mapping.pop(key))
    mapping[host] = combined
    merge_list(mapping, host, values, normalize=normalize)


def show_auth_guidance(executable, host, install_url):
    if which(executable) is None:
        print(f"Install {executable} before collecting from {host}. {install_url}")
    print(f"Check your sign-in with `{executable} auth status --hostname {host}`.")
    print(f"If needed, sign in with `{executable} auth login --hostname {host}`.")


def setup_config(path):
    path = path.resolve()
    try:
        config = read_config(path)
    except FileNotFoundError:
        config = {}
    else:
        load_config(path)

    people = config.setdefault("people", {})
    if not isinstance(people, dict):
        raise ValueError("Set people to a mapping from profile names to settings.")

    try:
        while not (name := input("Profile name: ").strip()):
            print("Enter a profile name.", file=sys.stderr)
        person = person_config(config, name) if name in people else {}
        people[name] = person
        providers = prompt_list("Providers", {"github", "gitlab"}.__contains__,
                                "github, gitlab, or both", normalize=str.lower)
        if "github" in providers:
            show_auth_guidance("gh", "github.com", "https://cli.github.com/")
            logins = prompt_list("GitHub logins", LOGIN.fullmatch, "one or more GitHub logins")
            repositories = prompt_list("GitHub repositories", GITHUB_REPOSITORY.fullmatch,
                                       "one or more owner/repository names", normalize=str.lower)
            merge_list(person, "github", logins, normalize=str.lower)
            merge_list(config, "repositories", repositories, normalize=str.lower)
        if "gitlab" in providers:
            hosts = prompt_list("GitLab hosts", valid_host, "hostnames such as gitlab.com",
                                normalize=str.lower)
            for host in hosts:
                show_auth_guidance("glab", host, "https://docs.gitlab.com/cli/")
                logins = prompt_list(f"GitLab logins on {host}", LOGIN.fullmatch,
                                     "one or more GitLab logins")
                projects = prompt_list(f"GitLab projects on {host}", GITLAB_PROJECT.fullmatch,
                                       "one or more group/project paths")
                merge_host_list(person.setdefault("gitlab", {}), host, logins, normalize=str.lower)
                merge_host_list(config.setdefault("gitlab_repositories", {}), host, projects)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup canceled.", file=sys.stderr)
        return 1

    config.setdefault("database", "evidence.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary_path = Path(output.name)
        try:
            yaml.safe_dump(config, output, sort_keys=False, allow_unicode=True)
            output.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
    print(f"Saved profile {name!r} to {path}")
    return 0



@contextmanager
def collection_progress(scope, kind, marker):
    stream = sys.stderr
    interactive = stream.isatty()
    started = last_report = monotonic()
    stats = dict.fromkeys(("new", "updated", "unchanged", "skipped"), 0)
    print(f"{scope}: listing {kind}…", file=stream, flush=True)

    def totals():
        return (f"{stats['new']} new · {stats['updated']} updated · "
                f"{stats['unchanged']} unchanged · {stats['skipped']} skipped · "
                f"{monotonic() - started:.0f}s")

    def progress(event, number):
        nonlocal last_report
        if event != "fetching":
            stats[event] += 1
        now = monotonic()
        if interactive:
            status = f"fetching {marker}{number}" if event == "fetching" else f"{marker}{number} {event}"
            print(f"\r{scope}: {status} · {totals()}\033[K", end="", file=stream, flush=True)
        elif now - last_report >= 10:
            print(f"{scope}: {totals()}", file=stream, flush=True)
            last_report = now

    try:
        yield progress
    finally:
        if interactive:
            print(file=stream, flush=True)
        print(f"{scope}: {totals()}", file=stream, flush=True)


class WorkflowGroup(TyperGroup):
    def list_commands(self, ctx):
        return list(self.commands)


class Provider(str, Enum):
    github = "github"
    gitlab = "gitlab"


class ReviewSplit(str, Enum):
    held_out = "held-out"
    training = "training"


class Scope(str, Enum):
    profile = "profile"
    all = "all"


class ExportMode(str, Enum):
    evidence = "evidence"
    observations = "observations"
    annotations = "annotations"


app = typer.Typer(
    cls=WorkflowGroup,
    help="Turn GitHub and GitLab PR conversations into a local dashboard of your engineering principles.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
semantic_app = typer.Typer(cls=WorkflowGroup, no_args_is_help=True)
ConfigOption = Annotated[Path | None, typer.Option(help="Read settings from this YAML file.")]
ProfileArgument = Annotated[str, typer.Argument(help="Profile key in the configuration file.")]
BASIC = "Basic commands"
ADVANCED = "Advanced commands"


def show_version(requested: bool):
    if requested:
        installed_version = "uninstalled"
        for distribution_name in ("copy-me-ai", "copy-me", "engineering-preferences"):
            try:
                installed_version = version(distribution_name)
                break
            except PackageNotFoundError:
                continue
        typer.echo(f"copy-me-ai {installed_version}")
        raise typer.Exit()


@app.callback()
def configure(
    ctx: typer.Context,
    config: ConfigOption = Path("evidence.yml"),
    version: Annotated[bool, typer.Option("--version", callback=show_version, is_eager=True,
                                         help="Show the installed version.")] = False,
):
    ctx.obj = config


@app.command(help="Set up a profile and choose repositories.", rich_help_panel=BASIC)
def setup(ctx: typer.Context):
    dispatch(**locals())


@app.command("collect", help="Collect pull requests, merge requests, or local commits.", rich_help_panel=BASIC)
def collect_command(
    ctx: typer.Context,
    repository: Annotated[str | None, typer.Option(help="Collect one configured repository.")] = None,
    provider: Annotated[Provider | None, typer.Option(help="Collect from this provider only.")] = None,
    host: Annotated[str | None, typer.Option(help="Choose a configured GitLab host.")] = None,
    max_prs: Annotated[int | None, typer.Option(min=1, help="Limit pull or merge requests per repository.")] = None,
    resume: Annotated[bool, typer.Option("--resume", help="Reuse unchanged, fully collected requests.")] = False,
    workers: Annotated[int, typer.Option(min=1, help="Concurrent GitHub collectors.")] = 1,
    max_commits: Annotated[int | None, typer.Option(min=1, help="Limit commits per local repository.")] = None,
    person: Annotated[str | None, typer.Option(help="Filter local commits by this profile's author emails.")] = None,
):
    dispatch(**locals())


@app.command("analyze", help="Extract engineering principles from collected evidence.", rich_help_panel=BASIC)
def analyze_command(
    ctx: typer.Context,
    person: ProfileArgument,
    limit: Annotated[int, typer.Option(min=1, help="Maximum evidence contexts to analyze.")] = 75,
    output: Annotated[Path, typer.Option(help="Write the analysis JSON here.")] = Path("analysis.json"),
):
    dispatch(**locals())


@app.command("dashboard", help="Build or anonymize the HTML engineering dashboard.", rich_help_panel=BASIC)
def dashboard_command(
    ctx: typer.Context,
    folder: Annotated[Path, typer.Option(help="Report folder.")],
    database: Annotated[Path | None, typer.Option(help="Override the configured database.")] = None,
    output: Annotated[Path | None, typer.Option(help="Write the HTML to a separate folder.")] = None,
    anonymize_repos: Annotated[bool, typer.Option("--anonymize-repos", help="Replace repository names with aliases.")] = False,
    repository: Annotated[str | None, typer.Option(help="Default repository for legacy citations.")] = None,
    person: Annotated[str | None, typer.Option(help="Display name for the profile.")] = None,
    analysis: Annotated[Path | None, typer.Option(help="JSON output from analyze.")] = None,
    header_theme: Annotated[str | None, typer.Option(help="Override the profile header theme.")] = None,
    avatar: Annotated[Path | None, typer.Option(help="Use a finished avatar image.")] = None,
    photo: Annotated[Path | None, typer.Option(help="Redraw a local photo as a pixel-art avatar.")] = None,
    no_photo_prompt: Annotated[bool, typer.Option("--no-photo-prompt", help="Skip the optional photo prompt.")] = False,
    config: ConfigOption = None,
    person_id: Annotated[str | None, typer.Option(help="Profile key in the configuration file.")] = None,
):
    dispatch(**locals())


@app.command(help="Review and label collected evidence in the browser.", rich_help_panel=ADVANCED)
def annotate(
    ctx: typer.Context,
    person: ProfileArgument,
    review_plan: Annotated[Path | None, typer.Option(help="Use this frozen evaluation plan.")] = None,
    review_split: Annotated[ReviewSplit, typer.Option(help="Choose the evaluation split.")] = ReviewSplit.held_out,
):
    dispatch(**locals())


@app.command(help="Flag collected changes that qualify for review.", rich_help_panel=ADVANCED)
def scan_review(ctx: typer.Context, person: ProfileArgument):
    dispatch(**locals())


app.add_typer(semantic_app, name="semantic", help="Index evidence and suggest categories locally.",
              rich_help_panel=ADVANCED)


@semantic_app.command(help="Generate or update local evidence embeddings.")
def index(
    ctx: typer.Context,
    limit_changes: Annotated[int | None, typer.Option(min=1, help="Limit the changes indexed.")] = None,
    batch_size: Annotated[int, typer.Option(min=1, help="Evidence items per committed batch.")] = 16,
):
    dispatch(**locals())


@semantic_app.command(help="Rank categories for indexed evidence.")
def suggest(ctx: typer.Context, person: ProfileArgument):
    dispatch(**locals())


@semantic_app.command(help="Show index coverage and the latest category rankings.")
def status(ctx: typer.Context, person: ProfileArgument):
    dispatch(**locals())


@semantic_app.command(help="Evaluate category ranking on held-out changes.")
def evaluate(
    ctx: typer.Context,
    person: ProfileArgument,
    limit_changes: Annotated[int, typer.Option(min=1, help="Maximum changes to sample.")] = 250,
    seed: Annotated[int, typer.Option(help="Random seed for the split.")] = 72,
    top_k: Annotated[int, typer.Option(min=1, help="Number of ranked categories to score.")] = 3,
    minimum_judgments: Annotated[int, typer.Option(min=1, help="Minimum human judgments required.")] = 10,
    scope: Annotated[Scope, typer.Option(help="Evaluate profile evidence or all evidence.")] = Scope.profile,
    review_plan: Annotated[Path | None, typer.Option(help="Reuse a frozen split and configuration.")] = None,
    cached_only: Annotated[bool, typer.Option("--cached-only", help="Use only cached embeddings.")] = False,
):
    dispatch(**locals())


@app.command(help="Render a Markdown profile from analysis JSON.", rich_help_panel=ADVANCED)
def generate(
    ctx: typer.Context,
    analysis: Annotated[Path, typer.Argument(help="JSON output from analyze.")],
    output: Annotated[Path, typer.Option(help="Write the Markdown profile here.")] = Path("profile.md"),
    skills_dir: Annotated[Path | None, typer.Option(help="Write generated skills to this folder.")] = None,
):
    dispatch(**locals())


@app.command(help="Export evidence, observations, or annotations.", rich_help_panel=ADVANCED)
def export(
    ctx: typer.Context,
    destination: Annotated[Path, typer.Argument(help="Destination bundle folder.")],
    mode: Annotated[ExportMode, typer.Option(help="Choose which records to export.")],
    person: Annotated[str | None, typer.Option(help="Export records for this profile.")] = None,
    include_source_metadata: Annotated[
        bool, typer.Option("--include-source-metadata", help="Include original source metadata.")
    ] = False,
):
    dispatch(**locals())


@app.command("import", help="Merge a portable bundle into the evidence database.", rich_help_panel=ADVANCED)
def import_command(
    ctx: typer.Context,
    bundle: Annotated[Path, typer.Argument(help="Portable bundle folder.")],
    person: Annotated[str | None, typer.Option(help="Import records into this profile.")] = None,
):
    dispatch(**locals())


@app.command(help="Verify a portable bundle and show its contents.", rich_help_panel=ADVANCED)
def inspect(
    ctx: typer.Context,
    bundle: Annotated[Path, typer.Argument(help="Portable bundle folder.")],
    records: Annotated[bool, typer.Option("--records", help="Print individual verified records.")] = False,
):
    dispatch(**locals())


@app.command(help="Update the analysis and rebuild a complete profile.", rich_help_panel=ADVANCED)
def refresh(
    ctx: typer.Context,
    person: ProfileArgument,
    output: Annotated[Path | None, typer.Option(help="Override the profile output folder.")] = None,
    skills: Annotated[bool, typer.Option("--skills", help="Generate skills with the profile.")] = False,
    avatar: Annotated[Path | None, typer.Option(help="Use a finished avatar image.")] = None,
    photo: Annotated[Path | None, typer.Option(help="Redraw a local photo as a pixel-art avatar.")] = None,
    no_photo_prompt: Annotated[bool, typer.Option("--no-photo-prompt", help="Skip the optional photo prompt.")] = False,
):
    dispatch(**locals())


@app.command("universe", help="Render the interactive Engineering Universe map.", rich_help_panel=ADVANCED)
def universe_command(
    ctx: typer.Context,
    folder: Annotated[Path, typer.Option(help="Report folder.")],
    person: Annotated[str, typer.Option(help="Name shown on the map.")],
    database: Annotated[Path | None, typer.Option(help="Override the configured database.")] = None,
    config: ConfigOption = None,
    analysis: Annotated[Path | None, typer.Option(help="JSON output from analyze.")] = None,
):
    dispatch(**locals())


def dispatch(ctx: typer.Context, **options):
    # Use the callback's typed arguments. Context parameters can still hold raw strings.
    params = {name: value.value if isinstance(value, Enum) else value for name, value in options.items()}
    params["config"] = params.get("config") or ctx.find_root().obj
    if params.get("avatar") is not None and params.get("photo") is not None:
        raise typer.BadParameter("--avatar and --photo are mutually exclusive.")
    if ctx.parent.info_name == "semantic":
        params.update(command="semantic", semantic_command=ctx.info_name)
    else:
        params["command"] = ctx.info_name
    code = run(SimpleNamespace(**params))
    if code:
        raise typer.Exit(code)


def fail(message):
    typer.echo(f"error: {message}", err=True)
    return 1


def run(args):
    try:
        if args.command == "setup":
            return setup_config(args.config)
        if args.command == "dashboard":
            dashboard.run(args)
            return 0
        if args.command == "universe":
            universe.run(args)
            return 0
        if args.command == "generate":
            result = json.loads(args.analysis.read_text(encoding="utf-8"))
            write_text(args.output, render_profile(result))
            if args.skills_dir:
                write_skills(args.skills_dir, result["principles"])
            return 0
        if args.command == "inspect":
            manifest = read_manifest(args.bundle)
            for _ in read_records(args.bundle, manifest):
                pass
            print(json.dumps(manifest, indent=2))
            if args.records:
                for kind, data in read_records(args.bundle, manifest):
                    print(json.dumps({"kind": kind, "data": data}, ensure_ascii=False))
            return 0
        config = load_config(args.config)
        database_path = args.config.parent / config.get("database", "evidence.sqlite3")
        if args.command == "annotate":
            from .annotations import run
            from .semantic_evaluation import read_plan

            person_config(config, args.person)
            plan = None
            if args.review_plan:
                plan = read_plan(json.loads(args.review_plan.read_text(encoding="utf-8")), args.person)
            run(database_path, args.person, config=config, config_directory=args.config.parent,
                plan=plan, split=args.review_split)
            return 0
        with closing(connect(database_path)) as database:
            if args.command == "scan-review":
                from .review_workspace import scan_review_eligibility

                print(json.dumps(scan_review_eligibility(database, args.person, person_config(config, args.person)), indent=2))
                return 0
            if args.command == "semantic":
                from . import semantic

                if any(find_spec(module) is None for module in ("numpy", "onnxruntime", "tokenizers")):
                    raise ValueError(semantic.INSTALL_EXTRA)
                encoder = semantic.encoder_for(config, args.config.parent)
                try:
                    if args.semantic_command == "index":
                        result = semantic.index(database, encoder, limit=args.limit_changes, batch_size=args.batch_size)
                    else:
                        person_config(config, args.person)
                        if args.semantic_command == "suggest":
                            result = semantic.classify(database, args.person, encoder, semantic.thresholds(config))
                        elif args.semantic_command == "evaluate":
                            from .semantic_evaluation import evaluate

                            result = evaluate(database, args.person, encoder, semantic.thresholds(config),
                                              limit=args.limit_changes, seed=args.seed, k=args.top_k,
                                              minimum=args.minimum_judgments, build_index=not args.cached_only,
                                              configuration=person_config(config, args.person), scope=args.scope,
                                              report=json.loads(args.review_plan.read_text(encoding="utf-8"))
                                              if args.review_plan else None)
                        else:
                            result = semantic.status(database, args.person, encoder)
                except KeyboardInterrupt:
                    print("Stopped. Committed embedding batches are available for the next run.", file=sys.stderr)
                    return 130
                print(json.dumps(result, indent=2))
                return 0
            if args.command == "export":
                configured = person_config(config, args.person) if args.person else {}
                aliases = saved_identities(database, args.person, configured) if args.person else ()
                print(json.dumps(write_export(database, args.destination, args.mode, args.person,
                                              aliases, args.include_source_metadata), indent=2))
                return 0
            if args.command == "import":
                if args.person:
                    person_config(config, args.person)
                print(json.dumps(import_bundle(database, args.bundle, args.person), indent=2))
                return 0
            if args.command == "refresh":
                from .portrait import optional_photo
                from .refresh import refresh_reports

                if args.output is None:
                    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.person):
                        raise ValueError("Use --output for a person key that is not a safe folder name.")
                    args.output = Path("profiles") / args.person
                person = person_config(config, args.person)
                avatar, photo = args.avatar, args.photo
                options = person.get("profile", {})
                if avatar is None and photo is None:
                    if options.get("photo"):
                        photo = args.config.parent / Path(options["photo"]).expanduser()
                    elif options.get("avatar"):
                        avatar = args.config.parent / Path(options["avatar"]).expanduser()
                photo = optional_photo(photo, avatar, not args.no_photo_prompt)
                refresh_reports(database, args.person, person, model_config(config),
                                args.output, args.skills, avatar=avatar, photo=photo,
                                avatar_generator=config.get("avatar_generator"))
                return 0
            if args.command == "collect":
                github = GitHub()
                repositories = config["repositories"] if args.provider != "gitlab" and not args.host else []
                projects = [
                    (host, project)
                    for host, project_list in config["gitlab_repositories"].items()
                    for project in project_list
                    if args.provider != "github" and (not args.host or host == args.host.lower())
                ]
                if args.repository:
                    repositories = [repo for repo in repositories if repo == args.repository.lower()]
                    projects = [(host, project) for host, project in projects if project == args.repository]
                local = config["local_repositories"] if not (args.repository or args.provider or args.host) else []
                if not (repositories or projects or local):
                    raise ValueError("No matching repository is configured.")
                for repository in repositories:
                    with collection_progress(repository, "pull requests", "#") as progress:
                        count = collect(
                            database, github, repository, args.max_prs,
                            resume=args.resume, workers=args.workers, progress=progress,
                        )
                    print(f"{repository}: collected {count} PRs")
                for host, project in projects:
                    with collection_progress(f"{host}/{project}", "merge requests", "!") as progress:
                        count = collect_gitlab(database, GitLab(host), project, args.max_prs,
                                               resume=args.resume, progress=progress)
                    print(f"{host}/{project}: collected {count} MRs")
                emails = person_config(config, args.person).get("emails", []) if args.person else []
                if args.person and local and not emails:
                    raise ValueError("Local Git collection by person requires Git author emails.")
                for path in local:
                    count = collect_local(database, path, emails, args.max_commits)
                    print(f"{path.name}: collected {count} local commits")
                return 0
            person = person_config(config, args.person)
            model = model_config(config)
            from .refresh import combined_profile

            has_changes = database.execute("SELECT 1 FROM changes LIMIT 1").fetchone()
            has_observations = database.execute(
                "SELECT 1 FROM observations WHERE person=? LIMIT 1", (args.person,),
            ).fetchone()
            if has_changes or has_observations:
                result = combined_profile(database, args.person, person, model, args.limit)
                if not (result["discussion_count"] or result["observations"]):
                    raise ValueError("No matching discussions or contributions in collected evidence.")
            else:
                selected = list(local_contexts(database, config["local_repositories"], person, args.limit))
                if not selected:
                    raise ValueError("No matching discussions or contributions in collected evidence.")
                result = analyze(database, model, selected)
                result.update(person=args.person, model=model["id"],
                              discussion_count=len(selected), local_commit_count=len(selected))
            write_text(args.output, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
            print(f"Analyzed {result['discussion_count']} evidence contexts")
            return 0
    except FileNotFoundError as error:
        guidance = {
            "gh": "Install GitHub CLI and run gh auth login.",
            "glab": "Install GitLab CLI and run glab auth login --hostname HOST.",
            "git": "Install Git and put it on PATH.",
        }
        if error.filename in guidance:
            return fail(f"{error.filename} is unavailable. {guidance[error.filename]}")
        return fail(f"required file or executable unavailable: {error.filename}")
    except subprocess.CalledProcessError as error:
        adapter = error.cmd[2] if len(error.cmd) > 2 and error.cmd[1] == "-m" else ""
        if adapter in {"engineering_preferences.claude_adapter", "engineering_preferences.codex_adapter"}:
            tool = adapter.rsplit(".", 1)[-1].split("_")[0]
            return fail(f"{tool} adapter failed. Check that the {tool} CLI is installed and signed in.")
        return fail(f"{error.cmd[0]} exited with status {error.returncode}")
    except subprocess.TimeoutExpired:
        return fail("model command timed out")
    except (ValueError, KeyError, TypeError, OSError, EOFError, sqlite3.Error, yaml.YAMLError) as error:
        return fail(error)


def main(argv=None):
    return app(args=argv)


if __name__ == "__main__":
    raise SystemExit(main())
