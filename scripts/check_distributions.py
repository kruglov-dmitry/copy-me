"""Verify allowlisted release contents before installing or uploading artifacts."""

import argparse
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
import re
import tarfile
import tomllib
import zipfile


PACKAGE = "engineering_preferences/"
MODULES = {
    "__init__", "analysis", "analysis_progress", "annotation_store", "annotations",
    "claude_adapter", "cli", "codex_adapter", "dashboard", "evidence", "evidence_targets",
    "github", "gitlab", "local_git", "model_adapter", "portable", "portrait", "records",
    "refresh", "review_workspace", "semantic", "semantic_evaluation", "semantic_ui",
    "structured_output", "universe",
}
RESOURCES = {
    "taxonomy.yml",
    "profile_assets/profile.css", "profile_assets/annotation.js",
    "profile_assets/fonts/OFL.txt", "profile_assets/fonts/pixelify-sans.ttf",
    "profile_assets/icons/avatar.svg",
    "profile_assets/headers/themes.json",
    "universe_web/index.html", "universe_web/universe.css", "universe_web/universe.js",
    *(f"universe_web/assets/{name}.svg" for name in ("observatory", "planet", "terrain")),
    *(f"profile_assets/headers/{name}.webp" for name in
      ("architect", "control-room", "laboratory", "observatory", "workstation")),
    *(f"profile_assets/icons/{name}.png" for name in
      ("architecture", "compatibility", "correctness", "default", "delivery", "evidence", "operations",
       "performance", "readability", "reuse", "scope", "testing")),
}
SOURCE_FILES = {"README.md", "MANIFEST.in", "pyproject.toml", "setup.cfg", "PKG-INFO"}
WHEEL_METADATA = {"METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD"}
SOURCE_METADATA = {"PKG-INFO", "SOURCES.txt", "top_level.txt", "entry_points.txt", "requires.txt", "dependency_links.txt"}
LICENSE_FILE = re.compile(r"(?:licenses/)?(?:LICENSE|LICENCE|COPYING|NOTICE)(?:\.[a-zA-Z0-9]+)?")


def allow(path, wheel, metadata_directory):
    if path.startswith(PACKAGE):
        name = path.removeprefix(PACKAGE)
        return name in RESOURCES or (name.endswith(".py") and name[:-3] in MODULES)
    folder, _, name = path.partition("/")
    if folder == metadata_directory:
        return name in (WHEEL_METADATA if wheel else SOURCE_METADATA) or (
            wheel and (LICENSE_FILE.fullmatch(name)
                       or name == f"licenses/{PACKAGE}profile_assets/fonts/OFL.txt")
        )
    return not wheel and (path in SOURCE_FILES or LICENSE_FILE.fullmatch(path))


def inspect(path, project, release_tag):
    name = project["name"]
    stem = f'{re.sub(r"[-_.]+", "_", name).lower()}-{project["version"]}'
    wheel = path.suffix == ".whl"
    if wheel:
        if not path.name.startswith(stem + "-"):
            raise ValueError(f"Unexpected wheel name {path.name}")
        with zipfile.ZipFile(path) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            names = [item.filename for item in members]
            directory = stem + ".dist-info"
            meta = archive.read(f"{directory}/METADATA")
            size = sum(item.file_size for item in members)
    else:
        with tarfile.open(path, "r:gz") as archive:
            members = [item for item in archive if not item.isdir()]
            if any(not item.isfile() for item in members):
                raise ValueError(f"{path.name} contains a non-regular file")
            roots = {item.name.split("/")[0] for item in members}
            root, = roots
            if root != stem or path.name != stem + ".tar.gz":
                raise ValueError(f"Unexpected source archive root {root}")
            names = [item.name.removeprefix(root + "/") for item in members]
            meta = archive.extractfile(root + "/PKG-INFO").read()
            directory = stem.rsplit("-", 1)[0] + ".egg-info"
            size = sum(item.size for item in members)
    if len(set(names)) != len(names) or any(
        name.startswith("/") or ".." in PurePosixPath(name).parts or not allow(name, wheel, directory)
        for name in names
    ):
        raise ValueError(f"Unexpected or duplicate archive files in {path.name}: " +
                         ", ".join(sorted(name for name in names if not allow(name, wheel, directory))))
    files = {name.removeprefix(PACKAGE) for name in names if name.startswith(PACKAGE)}
    missing = RESOURCES - files
    if missing:
        raise ValueError(f"{path.name} missing {sorted(missing)}")
    metadata = BytesParser().parsebytes(meta)
    if (metadata["Name"] != name or metadata["Version"] != project["version"]
            or "semantic" not in metadata.get_all("Provides-Extra", [])):
        raise ValueError(f"Unexpected package identity or extras in {path.name}")
    if release_tag:
        if release_tag != f'v{metadata["Version"]}':
            raise ValueError(f"Tag {release_tag} does not match package version {metadata['Version']}")
        if not metadata["License-Expression"] or not any(
            re.fullmatch(r"(?:licenses/)?(?:LICENSE|LICENCE|COPYING)(?:\.[a-zA-Z0-9]+)?",
                         name.removeprefix(directory + "/")) for name in names
        ):
            raise ValueError("Publishing requires an owner-approved project license and SPDX metadata")
    print(f"{path.name}: {path.stat().st_size:,} bytes, {size:,} bytes unpacked, {len(names)} files")
    return metadata["Version"], files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--release-tag")
    args = parser.parse_args()
    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wheel, = args.directory.glob("*.whl")
    source, = args.directory.glob("*.tar.gz")
    if inspect(wheel, project, args.release_tag) != inspect(source, project, args.release_tag):
        raise ValueError("Wheel and sdist differ in version or package files")


if __name__ == "__main__":
    main()
