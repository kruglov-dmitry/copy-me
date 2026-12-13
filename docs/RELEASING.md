# Release copy-me

The distribution name is provisionally `copy-me`. The import package is
`engineering_preferences` and the command is `copy-me`.

## Owner setup before publication

1. Decide and add an explicit software license. Add its SPDX expression as
   `project.license` in `pyproject.toml` and include the approved license file.
   The release validation rejects distributions without both. Confirm you have
   redistribution rights for the bundled artwork. The project owner identifies
   it as ChatGPT-generated. Record that provenance and review any third-party
   inputs or recognizable material before release. Pixelify Sans is bundled
   with its SIL Open Font License notice. Its license applies to the font.
2. Create and verify a PyPI account, enable two-factor authentication, and save
   account recovery codes. Check the name by creating a
   [pending Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).
   The JSON and Simple Index endpoints returned 404 during preparation.
   That establishes there was no visible project at those endpoints.
   [PyPI may still reserve or reject a name](https://docs.pypi.org/project-management/choosing-a-name/).
   If registration fails, resolve the name before tagging.
3. Configure the pending publisher using the following values.

   | Field | Value |
   | --- | --- |
   | Project name | `copy-me` |
   | GitHub owner | `kruglov-dmitry` |
   | Repository | `copy-me` |
   | Workflow | `publish.yml` |
   | Environment | `pypi` |

4. Create the GitHub environment `pypi`. Require an authorized reviewer where
   supported by the repository plan, and restrict deployments to release tags.
   Protect `main` and restrict who can publish a GitHub release. The workflow
   uses OIDC and needs no PyPI API token. TestPyPI is optional and should use
   a separate publisher and environment if enabled later.

## Validate a release

Use a fresh checkout. Run these commands after reviewing the package contents
and licensing, and make sure the `dist` directory contains only this release.

```sh
uv lock --check
uv sync --locked --extra semantic
uv run --no-sync python -m unittest discover -s tests
uv run --no-sync python -m unittest discover -s asset_generation
uv build --no-sources
uvx --from twine==6.2.0 twine check --strict dist/*
python3 scripts/check_distributions.py dist --release-tag v0.1.0
```

The pull-request and main-branch workflow also checks the lockfile, tests the
wheel and source distribution from outside the checkout, and runs on Linux
and macOS. Installed smoke tests use synthetic evidence, an emulated provider
CLI, and a loopback model endpoint. A published stable GitHub release repeats
the checks and hands the exact validated distributions to the protected
publish job.

## First release

Once the owner has approved the license, artwork, name, and publication, merge
the reviewed release changes into `main` and verify that CI passed on the commit.
From an authenticated checkout, create and review a draft, then explicitly publish it.

```sh
git fetch origin main
release_commit=$(git rev-parse origin/main)
gh release create v0.1.0 --repo kruglov-dmitry/copy-me --target "$release_commit" --draft --title "copy-me 0.1.0" --generate-notes
gh release view v0.1.0 --repo kruglov-dmitry/copy-me
gh release edit v0.1.0 --repo kruglov-dmitry/copy-me --draft=false
```

Approve the resulting `pypi` environment deployment when all checks pass.
Test the published installation with `uvx copy-me@0.1.0 --version`.

## Later releases and recovery

Set the intended version with `uv version X.Y.Z`, check the changelog or release
notes, run the validation, and commit and merge the version and lockfile. Repeat
the draft workflow with the matching tag `vX.Y.Z`.

For a validation failure before upload, inspect the failing job and correct the
release source or configuration before retrying. For an OIDC failure, verify the
exact workflow filename, environment, repository, and pending publisher. If
files already uploaded, do not attempt to replace them. Check which files exist
before retrying a transient failure. For a bad published distribution, yank the
affected version when appropriate, explain the reason, then publish a corrected
version with a new number. PyPI filenames remain unavailable for reuse even
after deletion.
