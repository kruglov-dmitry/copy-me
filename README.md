# Engineering preferences extraction

The CLI collects GitHub PR evidence, extracts observations using a configured model, and renders an evidence-backed Markdown profile.

Install with `python -m pip install .`. Collection requires an authenticated `gh` CLI. Copy `evidence.example.yml` to `evidence.yml`, then configure repositories and the person's GitHub aliases and Git author emails.

```sh
engineering-preferences collect --max-prs 200
engineering-preferences analyze engineer --limit 75 --output analysis.json
engineering-preferences generate analysis.json --output profile.md
```

Omit `--max-prs` to scan all PRs, or increase it if the pilot yields too few matching discussions. Repeated collection replaces the saved evidence for each collected PR. The analysis limit counts matching inline threads and PR-level discussions or contribution contexts. Check the actual mix before interpreting the profile. Add `--skills-dir skills` to the generate command to export any repeatable procedures.

## Model adapter

The example uses the bundled adapter. Set `ENGINEERING_MODEL_ENDPOINT` to the full chat-completions URL of your authorized provider and set `ENGINEERING_MODEL_TOKEN` if required. The endpoint must support JSON object responses. Use the Python executable from the same environment where you installed the CLI.

You can also set `model.command` to another executable and its arguments as a YAML list. The executable receives one UTF-8 JSON object on stdin with `model`, `instructions` and `evidence`. It submits those instructions and evidence to the selected model and writes only the model's JSON object to stdout. Keep provider credentials in the adapter's environment. Set `authorized_for_repository_data` to true only once the adapter and provider are authorized for the selected repositories. Use a distinct model ID when changing versions or settings so cached responses remain attributable.

The evidence database, analysis JSON and generated report may contain confidential information. The collected PR diff is the latest comparison GitHub exposes. Inline comments may include older diff hunks and commit references. Git author dates do not establish when commits became visible in a PR.

## Local Git input

For a checkout without GitHub API access, set `local_repositories` to a list
of checkout paths and configure the person's Git author emails. Then run
`engineering-preferences collect --person engineer --max-commits 75`.
The analysis and generation commands are the same. Local inputs use non-merge
commits, messages and bounded diffs from local refs. Reports cite commit SHAs.
PR discussions require GitHub collection.

## Local HTML dashboard

Render an HTML dashboard directly from the analysis output and the same SQLite database:

```sh
python -m engineering_preferences.dashboard --analysis analysis.json --folder ./my-report
```

For a hand-curated dashboard, create a local folder with a `principles.json`
array. Each entry has `title`, `classification`, `principle`, `rationale`,
`applicability`, `exceptions`, `guidance`, and `evidence`. Each evidence entry
is an array containing the GitHub repository, PR number, comment or review ID,
and a short explanation of what the evidence supports. Add observations from
other repositories to the same principle when they support or qualify it.

```sh
python -m engineering_preferences.dashboard --folder ./my-report \
  --person "Engineer Name"
```

Open the resulting `index.html`. The report includes excerpts from the evidence
database. Store generated reports and their curated inputs locally when they
contain private repository evidence.

## Engineering Universe

Generate an interactive map from the first seven curated principles:

```sh
python -m engineering_preferences.universe --folder ./my-report --person "Engineer Name"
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
