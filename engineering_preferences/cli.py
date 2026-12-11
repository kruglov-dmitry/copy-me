"""Command-line entry point."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import subprocess

import yaml

from .analysis import analyze, render_profile, write_skills
from .evidence import collect, connect, discussions
from .github import GitHub
from .local_git import collect_local, local_contexts


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def load_config(path):
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a YAML mapping.")
    repositories = config.get("repositories", [])
    if not isinstance(repositories, list) or any(
        not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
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
    if not (repositories or local):
        raise ValueError("Configure at least one GitHub or local repository.")
    return config


def person_config(config, name):
    people = config.get("people", {})
    person = people.get(name) if isinstance(people, dict) else None
    if not isinstance(person, dict):
        raise ValueError("The selected person must be configured under people.")
    for key in ("github", "emails"):
        values = person.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"The person's {key} must be a list of strings.")
    if not (person.get("github") or person.get("emails")):
        raise ValueError("Set at least one GitHub account or Git author email.")
    return person


def model_config(config):
    model = config.get("model")
    if not isinstance(model, dict) or not isinstance(model.get("id"), str):
        raise ValueError("Configure a model id and command.")
    command = model.get("command")
    if not isinstance(command, list) or not command or any(
        not isinstance(part, str) or not part for part in command
    ):
        raise ValueError("Set model.command to a list containing the executable and arguments.")
    return model


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("evidence.yml"))
    commands = parser.add_subparsers(dest="command", required=True)
    collection = commands.add_parser("collect", help="Collect GitHub PR or local commit evidence")
    collection.add_argument("--repository", help="Collect only this configured GitHub repository")
    collection.add_argument("--max-prs", type=positive, help="Limit PRs per repository")
    collection.add_argument("--resume", action="store_true", help="Reuse unchanged, fully collected PRs")
    collection.add_argument("--workers", type=positive, default=1, help="Concurrent PR collectors")
    collection.add_argument("--max-commits", type=positive, help="Limit commits per local repository")
    collection.add_argument("--person", help="Limit local collection to this person's author emails")
    analysis = commands.add_parser("analyze", help="Extract and consolidate observations")
    analysis.add_argument("person")
    analysis.add_argument("--limit", type=positive, default=75)
    analysis.add_argument("--output", type=Path, default=Path("analysis.json"))
    generation = commands.add_parser("generate", help="Render a Markdown profile")
    generation.add_argument("analysis", type=Path)
    generation.add_argument("--output", type=Path, default=Path("profile.md"))
    generation.add_argument("--skills-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            result = json.loads(args.analysis.read_text(encoding="utf-8"))
            write_text(args.output, render_profile(result))
            if args.skills_dir:
                write_skills(args.skills_dir, result["principles"])
            return 0
        config = load_config(args.config)
        database_path = args.config.parent / config.get("database", "evidence.sqlite3")
        with closing(connect(database_path)) as database:
            if args.command == "collect":
                github = GitHub()
                repositories = config["repositories"]
                if args.repository:
                    repository = args.repository.lower()
                    if repository not in repositories:
                        raise ValueError("The selected repository must be listed in the configuration.")
                    repositories = [repository]
                for repository in repositories:
                    count = collect(
                        database, github, repository, args.max_prs,
                        resume=args.resume, workers=args.workers,
                    )
                    print(f"{repository}: collected {count} PRs")
                emails = person_config(config, args.person).get("emails", []) if args.person else []
                if args.person and config["local_repositories"] and not emails:
                    raise ValueError("Local Git collection by person requires Git author emails.")
                for path in ([] if args.repository else config["local_repositories"]):
                    count = collect_local(database, path, emails, args.max_commits)
                    print(f"{path.name}: collected {count} local commits")
                return 0
            person = person_config(config, args.person)
            model = model_config(config)
            selected = list(discussions(database, config["repositories"], person, args.limit))
            remaining = args.limit - len(selected)
            if remaining:
                selected.extend(local_contexts(database, config["local_repositories"], person, remaining))
            if not selected:
                raise ValueError("No matching discussions or contributions in collected evidence.")
            result = analyze(database, model, selected)
            result.update(person=args.person, model=model["id"], discussion_count=len(selected))
            result["local_commit_count"] = sum(
                item.get("source_type") == "local_git_commit" for item in selected
            )
            write_text(args.output, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
            print(f"Analyzed {len(selected)} evidence contexts")
            return 0
    except FileNotFoundError as error:
        parser.exit(1, f"error: required file or executable unavailable: {error.filename}\n")
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"error: {error.cmd[0]} exited with status {error.returncode}\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, "error: model command timed out\n")
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
