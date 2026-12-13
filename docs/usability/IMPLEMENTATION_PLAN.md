# Copy-me — usability implementation plan

**Prepared:** 2026-12-13 · **Scope:** annotation workflow first; profile and CLI second\
**Repository:** [kruglov-dmitry/copy-me](https://github.com/kruglov-dmitry/copy-me)\
**Baseline:** public `main` README, reviewed 2026-12-13; source paths and runtime UI were not accessible for verification. This plan is a proposed backlog, not a verified list of defects. Check current code and close tasks that already meet their acceptance criteria. No changes were made to the repository.

## Goal and sequencing

Make routine evidence labeling quick and reliable enough to start the real dataset. Preserve the relevance/position distinction, evidence granularity, auditability, local-first operation and frozen evaluation design. Do not delay labeling for profile polish or CLI convenience.

- **P0:** must-have review workflow improvements plus a short validation pilot. Fix data-loss/evaluation blockers before bulk labeling.
- **P1:** defer until pilot feedback; implement only changes that address observed friction. Backup may be promoted if no recovery mechanism is available for valuable annotations.
- **P2:** independent developer-experience/profile improvements, not a prerequisite to labeling.
- **Effort:** S = localized, M = cross-component or multi-state change. Relative only; inspect code before estimating time.

## Prioritized backlog

| ID | Task | Outcome | Effort | Depends on | Status |
|---|---|---|:---:|---|---|
| P0-01 | [Persistent review workspace](tasks/p0-01.md) | Keep the evidence and annotation controls in view while reviewing long discussions. | M | — | Implemented and browser-verified |
| P0-02 | [Reliable save and navigation feedback](tasks/p0-02.md) | Make it impossible to silently lose or overwrite a reviewer decision during navigation. | M | — | Implemented |
| P0-03 | [Keyboard-first annotation](tasks/p0-03.md) | Allow an experienced reviewer to complete routine decisions without a mouse. | S | P0-01, P0-02 | Implemented |
| P0-04 | [Fast category picker](tasks/p0-04.md) | Find and select the intended category with minimal searching while avoiding suggestion anchoring. | M | P0-01 | Implemented and browser-verified |
| P0-05 | [Discussion focus mode](tasks/p0-05.md) | Make qualifying discussions readable without navigating the entire PR or MR first. | M | P0-01 | Implemented |
| P0-06 | [50-discussion usability pilot](tasks/p0-06.md) | Validate that the P0 changes actually reduce friction before starting a large labeling campaign. | S | P0-01, P0-02, P0-03, P0-04, P0-05 | Ready for human pilot |
| P1-01 | [Deferred queue and review states](tasks/p1-01.md) | Make unfinished, stale and conflicting evidence easy to revisit without confusing it with negative labels. | M | P0-02 | Proposed |
| P1-02 | [Copy previous labels as draft](tasks/p1-02.md) | Reduce repeated category selection on adjacent related discussions. | S | P0-02, P0-04 | Proposed |
| P1-03 | [Review progress and coverage](tasks/p1-03.md) | Show how much evidence has been assessed and where coverage is thin. | M | P1-01 | Proposed |
| P1-04 | [Category-centric evidence exploration](tasks/p1-04.md) | Turn category management into a practical evidence-driven taxonomy refinement workflow. | M | P0-04 | Proposed |
| P2-01 | [CLI doctor and status](tasks/p2-01.md) | Make setup and local pipeline state understandable without inspecting SQLite or guessing commands. | M | — | Proposed |
| P2-02 | [Semantic model setup](tasks/p2-02.md) | Replace manual tokenizer/ONNX download steps with a reproducible optional setup command. | M | — | Proposed |
| P2-03 | [Refresh preflight and browser launch](tasks/p2-03.md) | Make expensive refresh operations predictable and starting annotation convenient. | S | — | Proposed |
| P2-04 | [Local backup and recovery](tasks/p2-04.md) | Protect invested human labeling effort with a simple verified backup. | M | — | Proposed |
| P2-05 | [Profile search and compact reading](tasks/p2-05.md) | Make generated engineering profiles easier to read, verify and navigate without losing the pixel-art identity. | M | — | Proposed |
| P2-06 | [Selective skill export](tasks/p2-06.md) | Let users decide which evidenced preferences should be reused as agent instructions. | M | P2-05 | Proposed |

## Recommended delivery order

1. Inspect annotation routes, rendering, local persistence, evaluation gating and existing tests. Implement P0-02 and P0-01 in compatible increments; P0-04 and P0-05 can follow independently. Integrate P0-03 once controls and save semantics are stable.
2. Run P0-06 using non-held-out real evidence. Start labeling after safety and reliability criteria pass; any speed goal is provisional and may be adjusted with documented evidence. Export/backup existing judgments before substantial migrations.
3. Reorder P1 based on actual pain points; prioritize P1-01 if skipped items are hard to recover. Do not use category coverage as a labeling quota.
4. Implement P2 only where useful. Do not bundle the profile redesign into annotation fixes.

## Shared implementation constraints

- **Human decisions:** confirm means category relevance, not agreement. Keep explicit rejection, optional position/notes/location, and absent labels distinct. Exhaustive review is a separate explicit decision; preserve existing bulk edit semantics.
- **Identity and audit:** reuse stable evidence/category IDs and profile scope; preserve prior judgments, merge history, source/category fingerprints, review status and change inspection. Keep machine suggestions separate; never overwrite current human judgments automatically.
- **Blind evaluation:** frozen plans retain selected PRs/MRs and source/taxonomy/model fingerprints. Hide suggestions and derived cues in held-out review, including shortcut and category detail paths. Never silently prune or reorder the frozen plan by routine eligibility. Use explicit exhaustive review only as documented. Do not use held-out evidence to tune ranking.
- **Privacy:** local-only by default; do not transmit private text/code, tokens or identity data. Explicitly document any proposed public artifact downloads or local export. Use loopback binding and existing security protections.
- **Compatibility:** prefer existing endpoints, HTML/CSS/JS conventions, SQLite schema, renderer and CLI patterns. No framework migration, broad refactor, model changes or generalized workflow engine. Any schema change needs migration tests and backward-compatible annotation bundle handling where relevant.
- **Accessibility:** keyboard and mouse parity, visible focus, meaningful labels, no color-only states, support zoom and narrow screens, no unexpected scroll/focus jumps. Existing retro/pixel-art profile identity remains; annotation UI favors legibility.
- **Validation:** run the existing test suite plus task-specific regression tests. Use fixture data for CI; keep real confidential evidence out of committed test data. Report test commands and results. Compare baseline and proposed behavior rather than asserting a feature is missing.

## Pilot worksheet

Use a local spreadsheet or CSV; no external telemetry is needed. Example header:

```csv
session_id,target_opaque_id,repo_opaque_id,qualification,complexity,active_seconds,clicks,category_searches,context_expansions,wrong_target_attempts,save_failures,outcome,friction_note
```

Record baseline and post-change sessions separately, report median and p90 for comparable complexity groups, and preserve the decision-quality spot check. Timing thresholds in P0-06 are targets, not observed performance. Stop if review integrity fails.

## Wireframe index

The images are conceptual desktop layouts using synthetic examples; they are not screenshots of the current application. PNGs are for reading in Markdown; matching SVG files are editable. Responsive behavior is specified in task documents.

- [Review workspace](wireframes/01-review-workspace.png) · [SVG](wireframes/01-review-workspace.svg)
- [Save states and navigation guard](wireframes/02-save-states.png) · [SVG](wireframes/02-save-states.svg)
- [Keyboard shortcuts](wireframes/03-keyboard-help.png) · [SVG](wireframes/03-keyboard-help.svg)
- [Category picker](wireframes/04-category-picker.png) · [SVG](wireframes/04-category-picker.svg)
- [Discussion focus](wireframes/05-discussion-focus.png) · [SVG](wireframes/05-discussion-focus.svg)
- [Deferred/review queues](wireframes/06-review-queues.png) · [SVG](wireframes/06-review-queues.svg)
- [Coverage dashboard](wireframes/07-coverage.png) · [SVG](wireframes/07-coverage.svg)
- [Category detail](wireframes/08-category-detail.png) · [SVG](wireframes/08-category-detail.svg)
- [Engineering profile](wireframes/09-profile.png) · [SVG](wireframes/09-profile.svg)

## Collected Evidence landing page

The landing page uses the existing review queues, category registry, recorded
reviews, and inspection records. Coverage shows the inspection count against
collected changes. Routine target decisions are shown as recorded counts, with
current per-change progress in the results table. Frozen plans show progress
against their exact target population and keep their original ordering.

Run `P0_LANDING=after node tests/p0_browser.mjs` to verify the landing page.
Chrome showed 12 fully visible evidence rows at 1440 × 900. The regression also
checks 1280 × 800 and 1920 × 1080, the primary review link, repository disclosure,
sorting, filters, pagination, coverage navigation, and the persisted menu.
Both screenshots use the same synthetic collection.
[Before](screenshots/evidence-landing-before.png) · [After](screenshots/evidence-landing-after.png)

## Baseline references

- [README — annotation, suggestions, frozen evaluation, local dashboard, CLI](https://github.com/kruglov-dmitry/copy-me/blob/main/README.md).
- [Repository architecture](https://github.com/kruglov-dmitry/copy-me/blob/main/architecture.md) and [existing implementation plan](https://github.com/kruglov-dmitry/copy-me/blob/main/implementation%20plan.md) should be reconciled by the implementing agent; their current contents were not verified in this assessment.
- Prior conversational usability assessment informed the proposed priorities. Wireframes and command names are suggestions, not existing screenshots or confirmed CLI interfaces.
