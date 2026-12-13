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

## Local evidence annotation

`copy-me annotate <person>` serves a browser workspace on loopback using the
dashboard stylesheet. It reads collected PR and MR payloads from SQLite and
renders descriptions, comments, reviews, and stored file patches. Searching
and annotating works directly against collected evidence.

`evidence_categories` stores an editable vocabulary initialized from the
packaged taxonomy. Categories retain their IDs through edits and archival.
Merging records a redirect and preserves the source decisions under their
original IDs. `evidence_annotations` keys a human decision by profile, change,
target, and category. `evidence_reviews` tracks review completeness and
irrelevance independently of category decisions. Both retain an evidence
fingerprint, origin, and modification time.

Targets are derived from existing payloads. A change uses its provider-aware
change ID, threads use analysis context IDs, and comments and reviews use
synthesis citation IDs. A file diff uses the change ID and destination path.
Hunk locations are stored with the decision. A filename change that removes
the old path leaves that target unavailable while preserving its decisions.
SQLite migrates existing databases on open. Collection and LLM observations
continue using their own tables.

Annotation bundles use the same checksummed transport as evidence and
observation bundles. They carry category definitions and human decisions,
preserve opaque evidence references when raw evidence is unavailable, and
report conflicting decisions from another origin without overwriting them.

The application interface lives in `engineering_preferences.annotation_store`.
Use `save_category`, `merge_categories`, and `archive_category` for the
registry. Use `set_annotation`, `get_annotations`, `set_review`, and
`mark_irrelevant` for human decisions. `filter_evidence` accepts a category ID
and review status. Category filters match confirmed decisions and follow merge
redirects.

## Local semantic index

The optional ONNX encoder processes PR descriptions, threads, comments, and
individual file patches as separate inputs. Only the normalized vectors and
input metadata are cached in SQLite, keyed by evidence ID, local model content,
and input-format version. Each batch commits independently. Categories use
the same encoder for their definitions and positive examples, with negative
examples kept separately. Registry edits require updating only their vectors.

NumPy ranks current evidence vectors against active category representations.
The exact search retrieves the closest current human-confirmed or rejected
example from a different change for each applicable category. The adjusted
score combines category cosine with example boosts or penalties. Predictions
and their model and ranking provenance have separate tables from human
annotations. The explorer checks source and category fingerprints when
displaying or accepting suggestions, and bulk confirmation skips existing
human decisions.

### Baseline measurement

The quantized BGE-small English model ran on CPU with four inference threads.
A seeded sample stratified across the repositories in the existing collection
contained 259 changes and produced 3,017 indexed targets. Cold indexing took
87.9 seconds at 425 MiB peak process RSS. A repeat reused all embeddings in
0.27 seconds. Category ranking took 0.25 seconds, including the initial
category vectors.

At display threshold 0.62, 1,901 targets had suggestions, including 1,177 close
rankings marked ambiguous. Another 1,116 had no qualifying category, and none
met the default 0.76 machine-label threshold. Of 24 hand-labeled engineering
examples, 15 ranked the intended category first and 16 ranked it in the first
three. As a limited corpus check, 8 of 13 items containing an explicit testing
cue ranked Testability in the first three. The cue is a weak proxy for
Testability, and there were no human-confirmed labels in this sample for
estimating corpus precision or recall.

## Stage 3.1 review and evaluation

Category relevance and optional participant position are independent. The
migration preserves original decisions, flags earlier relevance judgments for
review, and updates only untouched starter category entries. Re-review
supersedes the current decision and records its previous value in the local
undo journal. Imports and exports retain current judgments and position.
The review cursor and undo journal are local workspace state.

Profile views resolve configured and imported aliases against comment
authors, PR authors, and commit authors. Other participants can be visible
inside an involved change without being attributed to the target engineer.
The embeddings remain profile-independent. Diff hunks derive their IDs from
the file, section, surrounding context, and occurrence. Line shifts alone
preserve the ID. Replacing the framing context, moving the file, or losing
provider patch data can make the old hunk unavailable while retaining its
annotations. Parsed hunk line counts and available provider totals expose
some incomplete patches. A span of stored provider text is never proof that
the full diff was collected.

The evaluator uses matched PR-level train and held-out splits and includes
common-target comparisons. On 130 sampled collected changes with 26 held out,
the original representation indexed 1,479 targets in 48.58 seconds. The
new representation indexed 3,883 targets in 72.53 seconds after reusing
1,253 existing vectors. Ranking took 0.21 and 0.22 seconds, respectively.
Peak process RSS was approximately 427 MiB. On the 202 shared held-out
targets, the uncategorized counts were 78 and 160. The new representation
also covered 249 held-out hunks. Neither representation generated an automatic
label at 0.76. The sample had zero human judgments or review sessions, so
precision, recall, top-k quality, and annotation throughput were unavailable.

## Stage 3.2 annotation validity

Judgments store a fingerprint of the semantic category definition. The
fingerprint uses normalized descriptions, aliases, and examples, with the
name serving as the definition when a description is absent. Registry groups,
whitespace, and reordering examples preserve validity. Existing judgments
with unknown definitions are retained for re-review. Opposing decisions
under a merged category are excluded from both retrieval labels until resolved.

Evidence completion and whole-change inspection are independent. An exhaustive
review records both the taxonomy and the relevance judgments at the time of
review. Evaluation uses those markers to infer irrelevant categories only
when the recorded scope still matches. Annotation bundles retain decisions,
definition fingerprints, and review and inspection markers. A SQLite backup
also retains the local undo journal and cursor.

The evaluation report contains a checksummed manifest with the scoped training
and held-out PR IDs, source fingerprints, taxonomy snapshot, ranking settings,
and local model identity. Replay validates the snapshot and uses its recorded
settings. Reproducing an old evaluation requires the original collected
evidence and taxonomy, usually from a retained database backup or bundle.
