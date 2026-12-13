# WARNING: not ai generated! :P

## what it is about

Fetch history of your conversation in PRs over years.
Extract from it YOUR engineering principles.
Convert it to SKILLS.
Feed your agents.


## Getting started

## How it works



# Engineering preferences extraction

Copy-me collects GitHub pull requests and GitLab merge requests, extracts
engineering observations, and generates a local engineering profile.

The project code is MIT-licensed. The bundled project artwork was generated
with ChatGPT. Pixelify Sans is distributed under the SIL Open Font License 1.1.

## Install and configure

**Available now from GitHub**

```sh
uv tool install 'git+https://github.com/kruglov-dmitry/copy-me.git'
copy-me-ai --help
copy-me-ai setup
```

**After the first PyPI release**

```sh
uvx copy-me-ai --help
uvx copy-me-ai setup
```

Run setup in the directory where you want `evidence.yml` and the default
`evidence.sqlite3`. Use `--config /path/to/evidence.yml` to select an existing
configuration. Paths such as the database and local repositories are resolved
relative to that configuration. Report output paths follow the CLI arguments.

For a persistent installation, use `uv tool install copy-me-ai` or
`pip install copy-me-ai` in a virtual environment. Upgrade with
`uv tool upgrade copy-me-ai`, or pin a version with
`uv tool install copy-me-ai==0.1.0`. The `copy-me` executable is an alias
for `copy-me-ai` and works with the same arguments.

### External tools

- Install `gh` and run `gh auth login` for GitHub collection.
- Install `glab` and sign in to the configured host for GitLab collection.
- Install Git for local commit collection or installation directly from GitHub.
- The Claude Code and Codex adapters require their corresponding external CLI
  and sign-in when used for analysis.

Help, setup, and evidence transfer require no provider sign-in or model
configuration. Collection needs credentials for the selected source. Analysis
can send evidence to the selected model, so authorize that configuration only
for repositories whose data you can share.

### Migrate from a checkout installation

Keep your configuration and SQLite database. In the environment that holds the
old installation, run `python -m pip uninstall engineering-preferences`, or
`uv tool uninstall engineering-preferences` for a tool installation. If you
installed a prerelease build under the `copy-me` distribution name, uninstall
that distribution with the same tool. Install
the new distribution and check `copy-me-ai --version` from the directory where you
normally work. If the command still resolves to an older checkout, deactivate
its virtual environment or check which executable is on your PATH.

### Local development

```sh
git clone https://github.com/kruglov-dmitry/copy-me.git
cd copy-me
uv sync
uv run copy-me-ai --help
```

The package requires Python 3.10 or later. CI is configured for Linux and macOS.
Semantic search additionally depends on wheels for your Python and platform.
See the [release guide](https://github.com/kruglov-dmitry/copy-me/blob/main/docs/RELEASING.md) for owner setup and validation.

## GitLab quickstart

### 1. Sign in to GitLab

Install `glab` and sign in on the machine that can access the repositories.
Use your corporate hostname for a self-hosted instance, or `gitlab.com` for
GitLab.com. [GitLab CLI sign-in](https://docs.gitlab.com/cli/auth/login/)

```sh
glab auth login --hostname gitlab.example.com
glab auth status --hostname gitlab.example.com
```

### 2. Configure and collect

Run `copy-me setup` from the directory where you want to keep `evidence.yml`.
Enter a profile name (such as `engineer`), then choose `github`, `gitlab`, or
`github,gitlab`. Enter comma-separated account logins and repository paths
when prompted. For GitLab, enter the hosts you use, such as `gitlab.com` or
`gitlab.example.com`, then provide logins and projects for each host.
Setup shows the `gh` or `glab` commands to check your sign-in and authenticate
for each selected host. If a CLI is missing, setup also shows where to install it.

Use `copy-me --config /path/to/evidence.yml setup` to choose another file.
Running setup again adds accounts and repositories to the existing config.
Repository lists are shared by all profiles in the file. Collection requires
credentials for the selected provider and can run before you configure a model.

For manual configuration, use the [example configuration](https://github.com/kruglov-dmitry/copy-me/blob/main/evidence.example.yml) or follow this GitLab example.

```yaml
database: evidence.sqlite3
gitlab_repositories:
  gitlab.example.com:
    - group/subgroup/project
people:
  engineer:
    name: Display Name
    gitlab:
      gitlab.example.com: [work-login]
```

```sh
copy-me collect --provider gitlab --host gitlab.example.com
```

Add `--repository group/subgroup/project` to select one project or
`--max-prs 20` to try a small batch. Omit the limit to collect all available
merge requests. Both collectors show the active repository, elapsed time, and
new, updated, unchanged, and skipped counts on stderr. Add `--resume` to reuse requests with unchanged provider
timestamps. Run without it when you want to recheck older discussions.
Use `copy-me --config /path/to/evidence.yml collect --provider gitlab`
to select a config outside the current directory. Relative database paths
are resolved from that config file.

### 3. Generate reports on the collection machine

Add a model configuration to the YAML file and configure an authorized
endpoint as described in [Model adapter](#model-adapter). Then run:

```sh
copy-me refresh engineer --output profiles/engineer --skills
```

Open `profiles/engineer/index.html` for the HTML profile,
`profiles/engineer/universe/index.html` for Engineering Universe, or
`profiles/engineer/profile.md` for Markdown. The same directory contains
`analysis.json`, `changelog.md`, and any skills generated with `--skills`.
Refresh uses all matching saved evidence and reuses cached extraction for
unchanged inputs. For a smaller initial analysis, use
`copy-me analyze engineer --limit 75 --output analysis.json`.

### 4. Export to another machine

Choose one of the following workflows.

**Collected evidence** includes original merge requests, comments, commits,
diffs, and identity associations. This lets the receiving machine do the
analysis without access to the original GitLab instance.

```sh
copy-me export transfer-evidence --mode evidence --person engineer
copy-me inspect transfer-evidence --records
```

**Extracted observations** include sanitized summaries and opaque identifiers.
Run `analyze` or `refresh` on the source machine first. This mode excludes
original discussions, code, repository names, private URLs, commit hashes,
and participant identities by default. `--include-source-metadata` explicitly
adds available repository names and citation URLs.

```sh
copy-me analyze engineer
copy-me export transfer-observations --mode observations --person engineer
copy-me inspect transfer-observations --records
```

Each bundle contains `manifest.json` and `records.jsonl.gz`. Inspect the bundle
locally before transferring the directory. Both raw evidence and derived
summaries may require organizational authorization to transfer.

### 5. Import and refresh the combined profile

On the receiving machine, install copy-me and create a local `people` entry for
the same person, or reuse their existing entry. The local key can differ
from the source key. To combine with existing GitHub evidence, point the
receiver's config at its existing SQLite database.

```sh
copy-me import /path/to/transfer-observations --person engineer
copy-me refresh engineer --output profiles/engineer --skills
```

Use the evidence bundle path instead if transferring original records.
Import works with empty or existing SQLite databases. It maps the source
person to the chosen local key and reports new, updated, unchanged, and
conflicting records. Reimporting the same bundle does not add duplicates.
Refresh combines local and imported observations and marks citations whose
original evidence is unavailable locally. Import and refresh need no GitLab
connection. Refresh still requires an authorized model.

## Model adapter

Add this block to `evidence.yml` when you are ready to analyze:

```yaml
model:
  id: provider/model-version
  command: [python, -m, engineering_preferences.model_adapter]
  authorized_for_repository_data: false
```

The example uses the bundled adapter. Set `ENGINEERING_MODEL_ENDPOINT` to the full chat-completions URL of your authorized provider and set `ENGINEERING_MODEL_TOKEN` if required. The endpoint must support JSON object responses. For bundled adapters, the CLI runs the module with its own installed Python. Explicit interpreter paths and custom adapter commands still work.

### Use Codex with ChatGPT sign-in

Install the Codex CLI and run `codex login` on the machine that runs analysis.
Replace the `model` block in your configuration with:

```yaml
model:
  id: codex/default
  command: [python, -m, engineering_preferences.codex_adapter]
  authorized_for_repository_data: false
```

Set `authorized_for_repository_data` to `true` if your OpenAI account is
authorized to process the selected repositories' evidence. The adapter uses the Codex
CLI's built-in default model for `codex/default`. Set an explicit Codex model ID
to pin the model and keep extraction cache entries attributable to that model.

You can also set `model.command` to another executable and its arguments as a YAML list. The executable receives one UTF-8 JSON object on stdin with `model`, `instructions` and `evidence`. It submits those instructions and evidence to the selected model and writes only the model's JSON object to stdout. Keep provider credentials in the adapter's environment. Set `authorized_for_repository_data` to true only once the adapter and provider are authorized for the selected repositories. Use a distinct model ID when changing versions or settings so cached responses remain attributable.

The evidence database, analysis JSON and generated report may contain confidential information. The collected PR diff is the latest comparison GitHub exposes. Inline comments may include older diff hunks and commit references. Git author dates do not establish when commits became visible in a PR.

## Local Git input

For a checkout without GitHub API access, set `local_repositories` to a list
of checkout paths and configure the person's Git author emails. Then run
`copy-me collect --person engineer --max-commits 75`.
The analysis and generation commands are the same. Local inputs use non-merge
commits, messages and bounded diffs from local refs. Reports cite commit SHAs.
PR and MR discussions require the corresponding provider collector.

## Annotate collected evidence

After collecting GitHub or GitLab evidence, start the local annotation workspace:

```sh
copy-me --config evidence.yml annotate engineer
```

Open the loopback address printed by the command. The workspace starts with
changes involving the selected profile. Choose **All collected evidence** to
browse the rest, including evidence with unknown attribution. Filter by
evidence type, review status, or confirmed category. Search terms match
repository and change metadata, discussion text, and stored patches.

Open a change to see its description, discussion threads, individual comments,
and file and hunk diffs. Target contributions are highlighted. File and hunk
labels identify the surrounding change or discussion and make the limits of
line authorship explicit. Review comments link to nearby hunks when the
provider stored a current line position. Provider patches can be incomplete.
The labeling workspace admits discussion only when a substantive comment by
the target engineer gets a substantive human reply or is followed by a
provider-recorded push containing a verified non-merge commit. Other authors'
replies provide context. A push establishes the sequence of events. It may
touch a different file. Merge events, commit author dates, emoji-only replies,
and unrelated top-level remarks do not qualify.
Routine labeling skips the whole PR or MR when no discussion qualifies.
Frozen evaluation plans retain their selected PRs for reproducibility.

Run `copy-me scan-review engineer` to store the routine labeling decision for
every collected change for that profile. The SQLite flags include the identity
fingerprint, policy version, outcome,
reason, and qualifying thread count. Repeated scans reuse unchanged flags.
Use `changes_after` and `discussion_after` to filter verified pushes and
substantive replies independently. SQLite stores each flag as 0 or 1.
The `profile_review_followups` table links each qualifying target-authored
comment to the reply ID or pushed commit SHA and stores the observed time
when the provider supplies one.
When recollection changes a payload, its flag is invalidated and the workspace
applies the rule live until the next scan.

The database starts with 28 categories. Use **Manage categories** to create,
rename, edit, archive, or merge them. A merge unifies category filtering and
keeps the original decisions, including disagreements. Categories are shared
within a database and decisions are scoped to a profile.

Confirm relevance when the evidence discusses the concept, including when a
participant criticizes or argues against it. Reject only when the concept is
irrelevant. An absent label carries no negative judgment. Position, notes, and
source location are optional and separate from relevance.

Select multiple categories and optionally create one inline. Use **Confirm and
continue**, **Skip**, or **Mark irrelevant and continue** to review sequentially.
The workspace saves your filters and last opened evidence for **Resume review**.
Use **Mark change inspected** after reading an entire PR or MR and labeling the
evidence that matters. Inspection is separate from target reviews. Edit a
category's notes, location, and position individually, or bulk edit selected
categories. Blank bulk metadata fields preserve existing values unless you
select the corresponding clear control.

**Undo last review action** restores affected decisions if they have not
changed since that action. Inline category definitions remain in the registry.
**Needs re-review** includes changed evidence and judgments with unknown or
changed category definitions. **Category conflicts** shows opposing decisions
that resolve to the same category after a merge. Earlier judgments remain
visible and require explicit reconfirmation before serving as retrieval
examples. The workspace runs without a model. Press Ctrl+C to stop it.

Transfer annotations with a dedicated bundle:

```sh
copy-me export engineer-annotations --mode annotations --person engineer
copy-me import /path/to/engineer-annotations --person engineer
```

The annotation bundle preserves category IDs and merges, definition fingerprints,
notes, positions, decisions, review and inspection states, and source references. Transfer the evidence bundle as
well to browse the original material on the receiving machine. Annotation
bundles carry human-authored definitions, examples, notes, and locations as
written, so share them as private project data.

## Local category suggestions

Install the optional semantic tools after the PyPI release with
`uv tool install 'copy-me-ai[semantic]'` or `pip install 'copy-me-ai[semantic]'`.
For one-off use, run `uvx --from 'copy-me-ai[semantic]' copy-me-ai --help`.
In a checkout, use `uv sync --extra semantic`. Download the tokenizer and quantized ONNX weights
once. These commands fetch public model files only:

```sh
mkdir -p .copy-me-models/bge-small-en-v1.5
curl -fL https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/ea104da/tokenizer.json \
  -o .copy-me-models/bge-small-en-v1.5/tokenizer.json
curl -fL https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/ea104da/onnx/model_quantized.onnx \
  -o .copy-me-models/bge-small-en-v1.5/model.onnx
```

Index the already collected evidence, rank the categories for a profile, then
open **Review machine suggestions** in the annotation workspace:

```sh
copy-me semantic index
copy-me semantic suggest engineer
copy-me semantic status engineer
copy-me annotate engineer
```

Inference runs locally. The index is shared across profiles. PR descriptions,
threads, individual comments, file patches, and diff hunks receive separate
vectors. Thread inputs preserve speaker boundaries through local participant
labels. Matching uses separate embeddings for category examples.
Long inputs are tokenized into windows. Inputs with more than eight windows are
sampled across their full length, and the index reports how many tokens were
omitted. `--limit-changes N` provides a reproducible trial. Interrupting indexing
preserves committed batches, and rerunning it reuses unchanged vectors.

Run `semantic suggest` again after editing categories or reviewing examples.
**Find matching evidence** on a category page searches the current index as
soon as the category exists. The explorer distinguishes machine labels,
suggestions, ambiguous candidates, and uncategorized evidence. Explanation
links show similar confirmed and rejected examples where they affect the
ranking. Suggestions and bulk confirmation protect current human decisions.
Stale or explicitly unreviewed decisions remain eligible for deliberate
review. Several categories can qualify simultaneously. The ambiguous queue
contains results just below the display threshold. Similarity scores are
ranking signals.

Optional settings in `evidence.yml`:

```yaml
semantic:
  model_path: .copy-me-models/bge-small-en-v1.5
  pooling: cls
  provider: CPUExecutionProvider
  threads: 4
  display_threshold: 0.62
  auto_threshold: 0.76
  ambiguity_margin: 0.035
  max_candidates: 5
```

`model_path` is relative to the config file and can point to another local
BERT-style ONNX feature extractor and tokenizer. Use the pooling mode expected
by the exported model. An installed local accelerator provider such as
`CoreMLExecutionProvider` can be selected explicitly. The files' hashes and
the input format version identify the cached vectors.

### Evaluate on reviewed evidence

```sh
copy-me semantic evaluate engineer --limit-changes 250 --seed 72 --top-k 3 > evaluation.json
copy-me annotate engineer --review-plan evaluation.json
copy-me semantic evaluate engineer --review-plan evaluation.json > results.json
```

The evaluator samples changes proportionally by repository and holds out
whole PRs or MRs. It defaults to changes involving the target profile. Use
`--scope all` for a wider sample. Reusing the report keeps the PR IDs, source
versions, taxonomy, model settings, and thresholds fixed. Changed or missing
source evidence, changed category meanings, or a different model configuration
stop replay. Stage 3.1 reports predate those snapshots and need a new plan.

The review workspace shows the held-out split with machine suggestions hidden.
Pass `--review-split training` to label the training split. Ordinary judgments
assess explicit category pairs. Use **Record exhaustive review** only after
assessing every active category in the plan. Unassigned categories then count
as negatives for that target while its evidence, taxonomy, and judgments
remain current. Quality metrics remain unavailable without enough judgments.
Use `--cached-only` to replay a plan using its complete existing vector cache.

## Local HTML dashboard

Build a dashboard from the observations saved for a configured profile:

```sh
copy-me --config evidence.yml dashboard --person-id engineer --folder profiles/dk-preview
```

The dashboard can use completed observations from an interrupted refresh,
including compatible extraction responses already in the model cache.
It synthesizes principles from the available observations without extracting
pending contexts. The progress bar shows how many collected PR contexts for the
profile have been analyzed, how many are pending, and the repository and
observation counts. One PR can contain several contexts.

Render the HTML dashboard and Engineering Universe from saved analysis and the same SQLite database:

```sh
copy-me dashboard --analysis analysis.json --folder ./my-report
```

For a hand-curated dashboard, create a local folder with a `principles.json`
array. Each entry has `title`, `classification`, `principle`, `rationale`,
`applicability`, `exceptions`, `guidance`, and `evidence`. Each evidence entry
is an array containing the GitHub repository, PR number, comment or review ID,
and a short explanation of what the evidence supports. Add observations from
other repositories to the same principle when they support or qualify it.

```sh
copy-me dashboard --folder ./my-report \
  --person "Engineer Name"
```

Open the resulting `index.html`. The report includes excerpts from the evidence
database. Store generated reports and their curated inputs locally when they
contain private repository evidence.

## Engineering Universe

Generate an interactive map from the full set of curated or synthesized principles:

```sh
copy-me universe --folder ./my-report --person "Engineer Name"
```

Open `my-report/universe/index.html`. Export or move the entire report folder
to preserve links to the list view and local evidence pages. The exported
`data.json` is also embedded in the HTML so a local file needs no web server.

The profile header selects an illustration from the existing principle
categories. Set `profile.header_theme` on a person in `evidence.yml` and pass
`--person-id` to the dashboard generator to use that person's setting. The
`--header-theme` CLI option overrides it.

```yaml
people:
  engineer:
    profile:
      header_theme: auto
```

Theme choices are `auto`, `workstation`, `architect`, `observatory`,
`laboratory`, `control-room`, and `none`. Use `none` for a plain header.

## Add GitHub evidence

Add `repositories: [owner/repository]` to the same config and the person's
`github: [github-login]` to their entry under `people`. Authenticate with
`gh`, run `copy-me collect --provider github`, then refresh the same profile.
Existing GitHub evidence is indexed into the provider-aware store when the CLI
opens an older database.

Use a local avatar image when generating a profile:

```sh
copy-me refresh engineer --avatar ./portrait.png
copy-me dashboard --folder ./my-report --person "Engineer Name" --avatar ./portrait.png
```

For repeatable exports, set `profile.avatar: ./portrait.png` under the person
in `evidence.yml`. Configuration paths are relative to that YAML file.
The dashboard command uses `--person-id` to select the configured person.
The CLI flag takes precedence. The report copies the image into its local
assets and uses the built-in pixel portrait when no custom image is set.

To create a cartoon pixel-art avatar from a photo, supply `--photo` to either
dashboard generation command. An interactive run also offers an optional
photo path when neither an avatar nor a photo is configured. Press Enter to
skip, or pass `--no-photo-prompt` for unattended terminal use.

```sh
copy-me refresh engineer --photo ./portrait.jpg
```

For repeatable inputs, set `profile.photo: ./portrait.jpg` under the person
in `evidence.yml`. Configure an image generator separately from the analysis
model. To opt in to sending only the reference photo and art prompt to OpenAI:

```yaml
avatar_generator:
  provider: openai
  model: gpt-image-2.6-flare
```

Set `OPENAI_API_KEY` in the environment. Alternatively, set
`avatar_generator.command` to your own executable and arguments. Copy-me
appends the absolute photo path and temporary output PNG path, and provides
the artwork prompt on stdin. The command should generate the PNG at that path.
The export copies the generated illustration into the report assets.
If generation fails or is skipped, the report uses its built-in portrait.
Use `--avatar` to reuse a finished illustration across report runs.

### Export an anonymized HTML dashboard

Use a fresh output directory to avoid mixing anonymized files with previously
exported evidence:

```sh
copy-me dashboard \
  --folder ./my-report --person "Engineer Name" \
  --anonymize-repos --output ./anonymous-report --no-photo-prompt
```

Add `--analysis ./my-report/analysis.json` for a synthesized profile.
This generates the profile and Engineering Universe with labels such as
`Repository 01` and `Change 01`. It omits original provider links, raw PR/MR
pages, and citation notes. The local database and source report are untouched.
Known repository identifiers and URLs are redacted from principle text,
but review the summaries for identifying context before sharing.
