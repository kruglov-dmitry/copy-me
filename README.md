## What it is about

Fetch history of your conversation from PRs across repos over years.    
Extract from it YOUR wisdom.     
Browse the evidence behind your engineering principles in a local dashboard.     
Do not cry if it does same stupid things as you. :D    

**NOTE:** parts of diffs will be fetched in local sqlite db, if you run `analyze` - it will be sent to LLM that you configure.


![Demo of the engineering profile, two principle pages, and two Engineering Universe selections](docs/media/engineering-profile-demo.gif)

## Getting started

Build a local dashboard of your engineering principles from GitHub pull requests or GitLab merge requests.

1. **Install.** 
   ```sh
   uv tool install copy-me-ai
   ```

2. **Set up.** In the directory where you want to keep your evidence, run `copy-me setup`. Define profile name i.e. `engineer` in this example and enter your accounts and repositories.
3. **Collect.** Sign in with `gh auth login` for GitHub or `glab auth login --hostname gitlab.com` for GitLab. Use your own GitLab hostname if applicable. Then run `copy-me collect`.
4. **Analyze.** For example, install the Codex CLI, run `codex login`, and add this model block to `evidence.yml` when your Codex account is authorized to process the selected repositories' evidence.

   ```yaml
   model:
     id: codex/default
     command: [python, -m, engineering_preferences.codex_adapter]
     authorized_for_repository_data: true
   ```

   Run `copy-me analyze engineer --output analysis.json`. Use your own profile name if you chose a different one.
5. **Open the dashboard.** Generate the report, then open `report/index.html` in your browser.

   ```sh
   copy-me dashboard --analysis analysis.json --folder report --no-photo-prompt
   ```
