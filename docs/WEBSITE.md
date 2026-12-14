# Product website

Build the landing page and anonymized engineering profile from a checkout.

```sh
uv run --locked --no-dev python scripts/build_website.py
python -m http.server 8000 --bind 127.0.0.1 --directory build
```

Open [the local preview](http://127.0.0.1:8000/copy-me/). This exercises the same
subpath as the expected [GitHub Pages site](https://kruglov-dmitry.github.io/copy-me/).
The build replaces its own output under `build/copy-me/`.

## Demo content

[The public fixture](../examples/website_demo/profile.json) includes Dmitry
Kruglov’s 11 published engineering principles. Evidence citations use
repository and change aliases only. The fixture contains no original URLs,
provider IDs, dates, source code, or review excerpts.

The builder calls the production dashboard and Universe renderers with the
anonymized fixture. It uses an empty in-memory SQLite connection so that
local evidence is never read. The demo exposes principle cards, anonymized
citations, and interactive map nodes. The local CLI provides source review,
collection, and model analysis.

## Validation

The build checks relative links and anchors under `/copy-me/`, local assets,
Universe citation aliases, fixture counts, and the public artifact
allowlist. It scans generated text for known credential markers and rejects
unexpected paths, symlinks, and external hosts. The build leaves out local data,
configuration, original evidence and the annotation script.

For the Chrome test, keep the local preview server running, then run:

```sh
mkdir -p /tmp/copy-me-website-screenshots
P0_WEBSITE_URL=http://127.0.0.1:8000/copy-me/ \
P0_WEBSITE_SCREENSHOTS=/tmp/copy-me-website-screenshots \
node tests/p0_browser.mjs
```

Use Node.js 22 or later. On Linux set `CHROME_BIN` to the installed Chrome executable. The test checks
desktop, tablet, and mobile layouts, clipboard copying, navigation,
anonymized citations, map selections, and browser resource and JavaScript errors.
Omit `P0_WEBSITE_SCREENSHOTS` to run without writing screenshots.

## Deployment

After reviewing the website and approving public deployment, select **GitHub
Actions** under **Settings → Pages → Build and deployment → Source**. Merge
the website into `main`, then watch the **GitHub Pages** workflow. It also
accepts manual runs on `main`. Pull requests build and validate the site.
The deployment job on `main` uses that run's validated artifact. PyPI
publication has its own workflow.

Verify the public URL after the first deployment, including the demo and its
Universe map. [GitHub Pages workflow documentation](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
