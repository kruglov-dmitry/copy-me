"""Command-line entry point."""

import argparse
from contextlib import closing, contextmanager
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


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    installed_version = "uninstalled"
    for distribution_name in ("copy-me-ai", "copy-me", "engineering-preferences"):
        try:
            installed_version = version(distribution_name)
            break
        except PackageNotFoundError:
            continue
    parser.add_argument("--version", action="version", version=f"copy-me-ai {installed_version}")
    parser.add_argument("--config", type=Path, default=Path("evidence.yml"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="Configure a profile and repositories interactively")
    collection = commands.add_parser("collect", help="Collect GitHub PR or local commit evidence")
    collection.add_argument("--repository", help="Collect only this configured repository path")
    collection.add_argument("--provider", choices=("github", "gitlab"))
    collection.add_argument("--host", help="Select a configured GitLab host")
    collection.add_argument("--max-prs", type=positive, help="Limit PRs per repository")
    collection.add_argument("--resume", action="store_true", help="Reuse unchanged, fully collected PRs")
    collection.add_argument("--workers", type=positive, default=1, help="Concurrent PR collectors")
    collection.add_argument("--max-commits", type=positive, help="Limit commits per local repository")
    collection.add_argument("--person", help="Limit local collection to this person's author emails")
    annotation = commands.add_parser("annotate", help="Browse and annotate collected evidence locally")
    annotation.add_argument("person", help="Profile key under people")
    annotation.add_argument("--review-plan", type=Path, help="Restrict browsing to a semantic evaluation report")
    annotation.add_argument("--review-split", choices=("held-out", "training"), default="held-out")
    scan = commands.add_parser("scan-review", help="Flag collected changes eligible for a profile's routine labeling")
    scan.add_argument("person", help="Profile key under people")
    semantics = commands.add_parser("semantic", help="Index evidence and rank categories with a local model")
    semantic_commands = semantics.add_subparsers(dest="semantic_command", required=True)
    indexing = semantic_commands.add_parser("index", help="Generate or update evidence embeddings")
    indexing.add_argument("--limit-changes", type=positive, help="Index a reproducible subset of changes")
    indexing.add_argument("--batch-size", type=positive, default=16, help="Evidence items per committed batch")
    suggesting = semantic_commands.add_parser("suggest", help="Rank current embeddings against the category registry")
    suggesting.add_argument("person", help="Profile key under people")
    semantic_status = semantic_commands.add_parser("status", help="Report index coverage and latest rankings")
    semantic_status.add_argument("person", help="Profile key under people")
    evaluating = semantic_commands.add_parser("evaluate", help="Compare local representations on held-out PRs")
    evaluating.add_argument("person", help="Profile key under people")
    evaluating.add_argument("--limit-changes", type=positive, default=250)
    evaluating.add_argument("--seed", type=int, default=72)
    evaluating.add_argument("--top-k", type=positive, default=3)
    evaluating.add_argument("--minimum-judgments", type=positive, default=10)
    evaluating.add_argument("--scope", choices=("profile", "all"), default="profile")
    evaluating.add_argument("--review-plan", type=Path, help="Reuse a frozen split and evaluation configuration")
    evaluating.add_argument("--cached-only", action="store_true", help="Evaluate only vectors already in the index")
    analysis = commands.add_parser("analyze", help="Extract and consolidate observations")
    analysis.add_argument("person")
    analysis.add_argument("--limit", type=positive, default=75)
    analysis.add_argument("--output", type=Path, default=Path("analysis.json"))
    generation = commands.add_parser("generate", help="Render a Markdown profile")
    generation.add_argument("analysis", type=Path)
    generation.add_argument("--output", type=Path, default=Path("profile.md"))
    generation.add_argument("--skills-dir", type=Path)
    exporting = commands.add_parser("export", help="Write a portable dataset bundle")
    exporting.add_argument("destination", type=Path)
    exporting.add_argument("--mode", choices=("evidence", "observations", "annotations"), required=True)
    exporting.add_argument("--person")
    exporting.add_argument("--include-source-metadata", action="store_true")
    importing = commands.add_parser("import", help="Merge a portable dataset bundle into SQLite")
    importing.add_argument("bundle", type=Path)
    importing.add_argument("--person", help="Map the exported person to this local person")
    inspecting = commands.add_parser("inspect", help="Inspect a portable bundle without importing")
    inspecting.add_argument("bundle", type=Path)
    inspecting.add_argument("--records", action="store_true", help="Print individual records after verification")
    refreshing = commands.add_parser("refresh", help="Synthesize and regenerate a complete profile")
    refreshing.add_argument("person")
    refreshing.add_argument("--output", type=Path)
    refreshing.add_argument("--skills", action="store_true")
    portrait = refreshing.add_mutually_exclusive_group()
    portrait.add_argument("--avatar", type=Path, help="Use a finished avatar image as-is")
    portrait.add_argument("--photo", type=Path, help="Redraw a local photo as a pixel-art avatar")
    refreshing.add_argument("--no-photo-prompt", action="store_true")
    dashboard.add_arguments(commands.add_parser("dashboard", help="Render or anonymize an HTML profile"))
    universe.add_arguments(commands.add_parser("universe", help="Render the interactive principle map"))
    args = parser.parse_args(argv)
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
            parser.exit(1, f"error: {error.filename} is unavailable. {guidance[error.filename]}\n")
        parser.exit(1, f"error: required file or executable unavailable: {error.filename}\n")
    except subprocess.CalledProcessError as error:
        adapter = error.cmd[2] if len(error.cmd) > 2 and error.cmd[1] == "-m" else ""
        if adapter in {"engineering_preferences.claude_adapter", "engineering_preferences.codex_adapter"}:
            tool = adapter.rsplit(".", 1)[-1].split("_")[0]
            parser.exit(1, f"error: {tool} adapter failed. Check that the {tool} CLI is installed and signed in.\n")
        parser.exit(1, f"error: {error.cmd[0]} exited with status {error.returncode}\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, "error: model command timed out\n")
    except (ValueError, KeyError, TypeError, OSError, EOFError, sqlite3.Error, yaml.YAMLError) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
