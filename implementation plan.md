# Engineering preferences extraction MVP implementation plan

## Build the first pass

1. **Configure and collect.** Implement `collect` for the YAML repository list and explicit account and email mappings. Use GitHub CLI and Git to collect PRs, discussions, diffs, associated commits and readily available subsequent changes into SQLite. Verify that repeated collection updates existing artifacts and keeps their IDs stable.
2. **Prepare the pilot corpus.** Select one authorized real repository and one person. Assemble approximately 50–100 substantive review discussions, preserving other contributors’ replies and the PR context needed to interpret each discussion. Sample the assembled inputs to verify attribution, links and context before invoking the model. Record the actual sample size and any gaps.
3. **Extract and consolidate.** Implement `analyze` with a versioned prompt, structured output validation and a local response cache. Test that explicit and inferred observations stay distinct and that references point to evidence supplied to the model. Consolidate findings across PRs and retain contradictions and contextual exceptions.
4. **Generate and review.** Implement `generate` to produce the initial Markdown profile with evidence-backed preferences and architectural principles. For each principle include its rationale, applicability, exceptions, examples and agent guidance. Generate a `SKILL.md` if a repeatable procedure emerges. Present the profile for human review.

## Milestone checks

- The CLI processes one real repository and records the discussion count, evidence gaps and model configuration.
- Repeating collection produces no duplicate artifacts. Repeating unchanged analysis reuses cached responses.
- A reviewer can follow each principle to its supporting PR and applicable comments, assess the inferences, and flag guidance that lacks support or applicability.

The real run requires repository access and an authorized provider for confidential material. Use reviewer feedback to decide whether to expand the corpus, improve historical context or revise the analysis method. Revisit evaluation tooling after inspecting the first results.
