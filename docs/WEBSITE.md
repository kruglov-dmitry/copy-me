# Product website

Build the landing page and synthetic engineering profile from a checkout.

```sh
uv run --locked --no-dev python scripts/build_website.py
python -m http.server 8000 --bind 127.0.0.1 --directory build
```

Open [the local preview](http://127.0.0.1:8000/copy-me/). This exercises the same
subpath as the expected [GitHub Pages site](https://kruglov-dmitry.github.io/copy-me/).
The build replaces its own output under `build/copy-me/`.

## Demo content

[The fixture](../examples/website_demo/profile.json) describes Mara Reed, a
fictional engineer working on parcel routing and dispatch. It contains six
authored review discussions and seven authored observations and principles.
It represents decisions about abstraction, boundaries, testing, handling
uncertain writes, readability, rollout and measurement. One principle includes
a repeatable procedure so visitors can open a generated skill file.

The builder inserts only these records into an in-memory SQLite database.
It calls the production dashboard, Universe, Markdown profile, and skill
renderers. It adds a synthetic-demo banner and a site return link to the
rendered HTML. The static demo exposes principle cards, supporting evidence,
analysis notes, the map and its node details, and one example skill. Live
collection, model analysis and the annotation workspace require the local CLI.

## Validation

The build checks relative links and anchors under `/copy-me/`, local assets,
Universe evidence references, fixture counts, and the public artifact
allowlist. It scans generated text for known credential markers and rejects
unexpected paths, symlinks, and external hosts. The build leaves out local data,
configuration, raw fixtures and the annotation script.

For the Chrome test, keep the local preview server running, then run:

```sh
mkdir -p /tmp/copy-me-website-screenshots
P0_WEBSITE_URL=http://127.0.0.1:8000/copy-me/ \
P0_WEBSITE_SCREENSHOTS=/tmp/copy-me-website-screenshots \
node tests/p0_browser.mjs
```

Use Node.js 22 or later. On Linux set `CHROME_BIN` to the installed Chrome executable. The test checks
desktop, tablet, and mobile layouts, clipboard copying, navigation,
evidence anchors, map selections, and browser resource and JavaScript errors.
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
