# Engineering preferences extraction MVP architecture

A local Python CLI turns GitHub PR history into an evidence-backed Markdown profile for a selected person. The first run uses one repository and approximately 50–100 substantive review discussions.

| Component | Responsibility |
| --- | --- |
| Configuration | Read a YAML list of GitHub repositories and named people. Each person maps to explicit GitHub account aliases and Git author emails. Match these against the original author fields. |
| Collection | Use GitHub CLI for PR descriptions, reviews, inline comments and general discussions. Keep replies and contributions from other participants. Collect diffs, associated commits and readily available later changes using GitHub CLI and Git against read-only source repositories. Record gaps and retain source links and identifiers. |
| Local cache | Store collected artifacts in SQLite, keyed by repository, artifact type and source ID. Upsert on repeated collection. Cache LLM responses by the fingerprint of the analysis input, prompt version and model configuration. |
| Analysis | Assemble discussions involving the selected person with enough PR and code context to interpret their contributions. Use an authorized LLM to extract structured observations on coding, architecture, common objections, implementation approaches, testing and correctness, decision-making and communication. Keep the PR and applicable comment references. Mark each observation as explicit or inferred. |
| Synthesis and generation | Consolidate recurring observations into broader principles. Preserve apparent contradictions and contextual exceptions. Assess which historical practices are worth recommending. Render a Markdown profile and generate an optional `SKILL.md` where the evidence supports a repeatable procedure. |

Each principle includes a description, rationale, applicability, known exceptions, supporting historical examples and actionable guidance for a coding agent. Supporting references travel from collection through the report so a reviewer can trace each claim. Report gaps in later-change context. Chronology alone establishes sequence.

Keep credentials out of configuration committed to source control, caches and logs. Keep stored evidence local and send confidential code only to an authorized model provider.
