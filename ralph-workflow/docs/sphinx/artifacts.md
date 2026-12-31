# Artifacts

This page documents the artifacts Ralph Workflow produces and the contract each artifact exposes.


> **New to Ralph Workflow?** See [Getting Started](getting-started.md) first — it walks you through the full pipeline before these internals make sense.

Artifacts are the structured files Ralph Workflow leaves behind so later phases — and you — can understand what happened in a run. Instead of relying on terminal output alone, each phase submits a complete markdown document that Ralph Workflow checks against its per-type boundary and stores as-is. Plans receive only a text sanity check; other types retain their structural contracts. The artifact **is** the readable markdown file — there is no separate machine-readable JSON envelope.

## Artifact types

| Artifact type | Submitted by | Purpose | Required? |
|---|---|---|---|
| `plan` | planning agent | Implementation plan; steps and work units are optional | yes |
| `development_result` | development agent | Summary of changes made (context for analysis) | policy-controlled |
| `issues` | review agent | List of issues found in the development output | yes |
| `fix_result` | fix agent | Summary of fixes applied | yes |
| `commit_message` | commit agent | Proposed commit subject and body | yes |
| `commit_review` | commit review agent | Commit review verdict, pending diff classification, and safety actions | yes |
| `development_analysis_decision` | analysis agent | Go/no-go for development output | yes |
| `planning_analysis_decision` | analysis agent | Go/no-go for planning output | yes |
| `review_analysis_decision` | analysis agent | Go/no-go for review output | yes |
| `smoke_test_result` | smoke-test agent | Structured result of a smoke-test run | no |
| `product_spec` | planning/product-spec agent | Structured product spec | no |

> **Required artifacts:** When *Required?* is **yes**, the phase must submit the artifact before completion. Required submission does not imply required structure: plans receive only the sanity check described below, while other artifacts retain their per-type validation. `development_result` is policy-controlled: whether a phase requires it is set by `pipeline.toml` on the phase definition. Artifact contracts in `artifacts.toml` only describe the artifact itself.

Each type's markdown grammar is declared as an `MdArtifactSpec` in `ralph/mcp/artifacts/markdown/specs/` and registered in `ralph.mcp.artifacts.markdown.registry`.

## Format docs

Each artifact type with a bundled format guide — including `plan` — ships with a small Markdown reference that agents can read at runtime before they submit data. The bundled source files live in `ralph/mcp/artifacts/format_docs/`, and Ralph Workflow materializes them into the workspace at `.agent/artifact-formats/` before each agent invocation.

The format doc loader is in `ralph.mcp.artifacts.format_docs`. The `FORMAT_DOC_ARTIFACT_TYPES` tuple lists all types that have bundled docs:

```
commit_message, commit_review, development_result, issues, fix_result,
development_analysis_decision, planning_analysis_decision,
review_analysis_decision, smoke_test_result, product_spec, plan
```

An index doc (`artifact_formats_index.md`) is also materialized at `.agent/artifact-formats/artifact_formats_index.md` and lists every available type with a one-line description.

## MCP submission tools

Agents submit artifacts through the markdown artifact tools. The handlers live in
`ralph.mcp.tools.md_artifact`:

| Tool | Purpose |
|---|---|
| `ralph_submit_md_artifact` | Validate one complete markdown artifact document and persist it canonically |
| `ralph_verify_md_artifact` | Run the same validation without persisting anything; returns the same diagnostics submission would |
| `ralph_stage_md_artifact` | Append to (or replace) a persisted markdown draft for one artifact type, without gating on validity |
| `ralph_edit_md_artifact` | Repair a similar staged draft in place and submit it when valid |
| `ralph_get_md_draft` | Return the staged draft and its current diagnostics (resume after interruption) |
| `ralph_discard_md_draft` | Delete the staged draft for one artifact type |
| `ralph_finalize_md_artifact` | Validate the assembled draft with the submission gate and submit it canonically |

Every artifact type — including `plan` — is submitted as one markdown document via
`ralph_submit_md_artifact` (parameters: `artifact_type`, `content`).
`ralph_verify_md_artifact` takes the same parameters and lets an agent check a draft
cheaply before submitting. To revise a plan, use `ralph_edit_md_artifact` for `oldText`/`newText` edits
when most of the draft remains useful; it submits automatically when valid.
Use `ralph_stage_md_artifact` with `mode="replace_all"` only for a wholesale
rewrite, then inspect with `ralph_get_md_draft` and submit with
`ralph_finalize_md_artifact`.

### Staging large documents

Large artifacts (plans in particular) can be authored incrementally instead of in one
tool call. `ralph_stage_md_artifact` accumulates markdown into a persisted draft file
(`.<artifact_type>.draft.md` in the artifact directory; `mode` is `append`, the
default, or `replace_all`). Each staging call reports the draft length, a section
outline, and the same diagnostics submission would produce — but never fails on them,
since a partial document is expected to be incomplete. The draft survives an MCP
server restart; `ralph_get_md_draft` returns it with fresh diagnostics for resumption.
`ralph_finalize_md_artifact` runs the full submission gate over the assembled draft:
on success it persists the artifact canonically and retains the draft for later
in-phase revision; on validation failure it also keeps the draft for repair. A draft that would exceed the type's
character cap is rejected without modifying the existing draft. Draft persistence
lives in `ralph.mcp.artifacts.md_draft_io`.

## Development result contract

The `development_result` artifact is free-form below the frontmatter. The
frontmatter `status` enum (`completed` / `partial` / `failed`) is the only
field the validator mechanically checks; routing and continuation prompts
read it. The body is the next agent's reading matter: the developer writes
in their own words what they did, what changed, how the change was verified,
and what remains. Plan coverage and prior `development_analysis_decision`
coverage are judged by development analysis, not matched mechanically here.
A useful shape is one `## Summary` item, a `## Files Changed` block listing
the paths touched, and short evidence lines for affected criteria, but no
specific section or field is required.

## Commit review contract

The `commit_review` artifact controls Stage 2 of the pre-commit damage gate and
edit phase. Stage 1 has already evaluated tracked and untracked pending state.
The artifact may remove only content that does not belong through validated
edit actions; it never performs source-code review. Code quality and plan
adherence belong to `development_analysis`.

### Frontmatter

```yaml
---
type: commit_review
verdict: approve
tree_sha: 0123456789abcdef0123456789abcdef01234567
---
```

- **`type`**: Must be `commit_review`.
- **`verdict`**: Strict closed enum: `approve` or `reject`.
- **`tree_sha`**: 40-character hex SHA of the sealed proposal tree evaluated by the reviewer.

### Sections

- **`## Actions`**: **Required** section (it may be empty) listing pre-commit repository cleanup actions. Every item is `- [<stable-id>] <action> | <value>` — the separator between action and value is a space-pipe-space. The colon form (`delete_file: <path>`) and items without a stable ID are rejected as hard errors, not warnings:
  - `- [ACT-001] delete_file | <path>`: Deletes a transient or untracked file within permitted boundaries.
  - `- [ACT-002] add_to_gitignore | <pattern>`: Appends the pattern to `.gitignore`.
  - `- [ACT-003] add_to_git_exclude | <pattern>`: Appends the pattern to `.git/info/exclude`. If the repository has linked worktrees, Ralph Workflow writes the exact names of the new files that match now instead, because all worktrees share that file. A pattern that matches more than 200 new files is then refused; use `add_to_gitignore` for it.
  Every `path`/`pattern` value must be printable ASCII (no whitespace, control characters, or non-ASCII characters) and must not start with `#`, which `.gitignore` and `.git/info/exclude` would read as a comment line. `delete_file` targets are additionally filtered by the runtime's delete-safety boundary, which declines protected basenames (`Dockerfile`, `Makefile`, `LICENSE`, `README`), lockfiles, paths whose lowercased form contains `tests/`, `test_`, `_test.`, `docs/`, or `doc/`, absolute paths, and paths that escape the repository root.
- **`## Reason`**: Mandatory when `verdict: reject`; optional when `verdict: approve`. When rejecting, the reviewer must cite concrete paths or counts present in the proposal diff against `HEAD`. The engine mechanically verifies that every cited path exists in the diff and cited counts match; unverifiable citations fail closed as reviewer malfunctions rather than triggering rollbacks.

### Proposal sealing and rollback

1. Before review, changes are sealed into `refs/ralph/proposals/<run>/<iteration>` using a temporary index.
2. Stage 1 hard mass-deletion or protected-path findings reject immediately without an agent. Only exact deletions from the planning-analysis-approved plan bypass mass-deletion accounting; protected deletions never bypass, and no artifact field or reviewer text can widen the list. Soft out-of-scope, secret, and oversized-binary findings are supplied as Stage 2 evidence.
3. If Stage 2 approves, actions are applied, the tree is resealed, and the commit executor verifies that staging matches the approved `tree_sha`.
4. If Stage 2 rejects, the engine has already saved the whole proposal under its ref. A normal rejection checkpoints `rollback_pending` and resets every pending-commit file: `git read-tree --reset -u HEAD` (or the run-start baseline) restores tracked files, and the proposal diff removes proposal-added files. This is a proposal disposition, not a source review. The rollback uses neither `git stash` nor a saved patch file.
5. Preserved proposal refs can be read with `git diff refs/ralph/proposals/<run>/<iteration>^ refs/ralph/proposals/<run>/<iteration>`. [Troubleshooting](troubleshooting.md#commit-review-rejected-the-run) says how to restore single files.

## Validation

`ralph_submit_md_artifact` and `ralph_verify_md_artifact` use the same
artifact-specific boundary. Most artifact types have a structural markdown
contract and return line-anchored diagnostics for invalid content. A `plan` is
different: it accepts readable, non-empty text with at least ten words,
no more than 4,000,000 raw UTF-8 bytes, and recognizable plan intent. Plan headings, frontmatter,
step IDs, fields, dependencies, ownership, and unit counts never cause
rejection. Its extraction is best effort, so submitted prose is retained
unchanged even if little or no structure can be recovered.

For every artifact type, a failed submission returns diagnostics rather than a
receipt. The relevant bundled format guide under `.agent/artifact-formats/`
states that artifact's actual contract.

## File backend and storage

Validated artifacts are persisted by `submit_artifact_canonical`
(`ralph.mcp.artifacts.canonical_submit`) through `ralph.mcp.artifacts.file_backend`
to the `.agent/artifacts/` directory in the workspace root. The stored file is the
submitted markdown, byte for byte:

```
.agent/
  artifacts/
    plan.md
    development_result.md
    issues.md
    fix_result.md
    commit_message.md
    development_analysis_decision.md
    review_analysis_decision.md
```

## Markdown handoffs

For selected artifact types, the same markdown is also written directly under `.agent/`
at a stable, well-known path. The handoff is a byte-identical copy of the canonical
artifact, written in the same canonical submission step, so downstream agents and human
reviewers always find the latest artifact at a predictable location:

| Artifact | Handoff file |
|---|---|
| `plan` | `.agent/PLAN.md` |
| `development_result` | `.agent/DEVELOPMENT_RESULT.md` |
| `issues` | `.agent/ISSUES.md` |
| `fix_result` | `.agent/FIX_RESULT.md` |
| `planning_analysis_decision` | `.agent/PLANNING_ANALYSIS_DECISION.md` |
| `development_analysis_decision` | `.agent/DEVELOPMENT_ANALYSIS_DECISION.md` |
| `review_analysis_decision` | `.agent/REVIEW_ANALYSIS_DECISION.md` |

The handoff paths are declared in `ralph.mcp.artifacts.handoffs` (`HANDOFF_PATHS`);
`parallel_development_summary` reuses `.agent/DEVELOPMENT_RESULT.md` so the analysis
phase picks it up through the same path.

### Plan handoff precondition

`.agent/PLAN.md` is the human- and agent-readable form of the finalized plan. Every downstream prompt (planning loopback/edit, planning analysis, development, development analysis, and any other non-fresh-planning template) **must** have a plan handoff available before prompt materialization runs. If none is present, `materialize_prompt_for_phase` raises `MissingPlanHandoffError` naming `.agent/PLAN.md`.

The only templates that are allowed to run without a plan are `planning.jinja` and `planning_fallback.jinja`, because those are the phases that *create* the plan in the first place. All other templates — including `planning_edit.jinja`, `planning_analysis.jinja`, `developer_iteration.jinja`, and `development_analysis.jinja` — require the plan to already exist.

Because the canonical submission step writes `.agent/artifacts/plan.md` and `.agent/PLAN.md` together, a successfully submitted plan always satisfies this precondition.

## Artifact history

When a phase has `artifact_history.enabled = true` in its `pipeline.toml` policy, the artifact layer archives the current canonical artifact (and its Markdown handoff, when one exists) **before** overwriting them with the new submission. Archives are stored under `.agent/artifacts/history/<artifact_type>/` with a timestamped filename:

```
.agent/
  artifacts/
    plan.md            ← canonical latest
    history/
      plan/
        20260415T120000_plan.md
        20260416T093000_plan.md
        index.md       ← chronological index rebuilt after each archive
```

`index.md` lists every archived entry with its filename and a one-line excerpt, newest last, so an agent can quickly scan what plans have been tried before.

### Policy

Artifact history is a per-phase option configured in `pipeline.toml`. Any execution phase can opt in by declaring an `artifact_history` block:

```toml
[blocks.planning.phase.artifact_history]
enabled = true
clear_on_fresh_entry = true

[blocks.planning_analysis.phase.artifact_history]
enabled = true
clear_on_fresh_entry = false

# Example: development phase opting in to artifact history
[blocks.development.phase.artifact_history]
enabled = true
clear_on_fresh_entry = true
```

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Archive the current artifact before each overwrite |
| `clear_on_fresh_entry` | `true` | Wipe the history archive at the start of a new (non-loopback) phase entry |

`clear_on_fresh_entry = true` means each fresh phase entry starts with a clean history so history from a prior iteration does not leak into the next run. Set it to `false` on analysis phases (like `planning_analysis`) so the editor agent can still see history during the same iteration.

Phases that share a drain must agree on `artifact_history.enabled`; the policy loader raises a `PolicyValidationError` if they do not.

**Default pipeline behavior:** The default pipeline enables `artifact_history` on `planning` (with `clear_on_fresh_entry = true`), `planning_analysis` (with `clear_on_fresh_entry = false`), and `development` (with `clear_on_fresh_entry = true`), and also on the commit and analysis phases `development_commit`, `development_analysis`, and `development_final_commit` (each with `clear_on_fresh_entry = false`). This means each fresh planning or development cycle starts with a clean history, while the planning editor agent retains history across analysis loopbacks within the same planning cycle.

### Prompt integration

Phases that have `artifact_history` enabled receive an `ARTIFACT_HISTORY_PATH` template variable that points to the history `index.md` when it exists, plus an `ARTIFACT_HISTORY_DIR` variable that points to the containing archive directory. These variables are empty when no history is present, and the template renders no history section in that case.

This applies to both planning prompts (`planning.jinja`, `planning_edit.jinja`, and their fallbacks) and development prompts (`developer_iteration.jinja`, `developer_iteration_continuation.jinja`, `developer_iteration_fallback.jinja`). See [Getting Started](getting-started.md) for the run-spec / agent-prompt role.

### Implementation

Archival is handled by `ralph.mcp.artifacts.history`. When history is enabled and a canonical `.agent/artifacts/<type>.md` already exists, `submit_artifact_canonical` calls `snapshot_current_artifact` before overwriting it: the current artifact (and its `.agent/<TYPE>.md` handoff, when present) is copied into the history directory under a timestamped `.md` filename and `index.md` is rebuilt.

## Fresh-entry drain clearing

In addition to the artifact history archive, Ralph Workflow can delete the primary artifact files (the canonical markdown artifact plus its handoff copy) for one or more drains at the start of a fresh phase entry. This is controlled by the `clear_drains_on_fresh_entry` field on a phase definition in `pipeline.toml`:

```toml
[blocks.planning.phase]
clear_drains_on_fresh_entry = ["planning", "planning_analysis", "development_analysis"]

[blocks.development.phase]
clear_drains_on_fresh_entry = ["planning_analysis", "development", "development_analysis"]

[blocks.development_commit.phase]
clear_drains_on_fresh_entry = ["development", "development_analysis"]
```

Each entry is a drain name. On genuine fresh phase entry Ralph Workflow deletes the canonical artifact and its Markdown handoff for each listed drain, preventing stale context from a previous cycle from leaking into the current one.

**Difference from `artifact_history.clear_on_fresh_entry`:** That field clears only the history archive (`.agent/artifacts/history/<type>/`), leaving the canonical artifact files in place. `clear_drains_on_fresh_entry` removes the primary files themselves (`.agent/artifacts/<type>.md` and `.agent/<TYPE>.md`).

**When clearing fires:** On program start, cross-phase transition (including last-commit → planning re-entry after a successful commit), and any entry where the incoming previous phase is not an analysis loopback back into this phase.

**When clearing is suppressed:** Analysis loopbacks (planning_analysis → planning), same-phase retries, and resume (checkpoint restore).

**Default pipeline behavior:** Fresh planning entry clears `planning`, `planning_analysis`, and `development_analysis` drain artifacts. Fresh development entry clears `planning_analysis`, `development`, and `development_analysis` drain artifacts. Fresh `development_commit` and `development_final_commit` entries both clear `development` and `development_analysis` drain artifacts so each commit phase sees only current-cycle evidence.

### What the next planning still learns

Clearing means an old verdict can never pass as the current one. So that a new cycle does not start blind, Ralph Workflow also keeps a separate, labelled hand-over in `.agent/tmp/last_cycle.md`, replaced for each planning. It holds the last analysis verdict with its findings, the last development result (also a partial one), the commit each belongs to, and the commits this run made after that analysis.

The planning prompt gets only the path, the reviewed commit and the number of this run's later commits, and says that these are hints to check against the current tree by reading the code and the last results; a long check becomes the first step of the work unit that depends on it. Commits that arrived from elsewhere, for example when another run landed on the same main, are counted separately and named as not from this run's commit phase. A rebase does not make a reviewed commit count as new. If the last analysis passed and this run's commit phase made no commit after it, both say only that. A hand-over belongs to one run and one request: another run, or a changed `PROMPT.md`, gets none. Without a readable record, nothing is claimed.

## Audit adapter

`ralph.mcp.artifacts.audit_adapter` wraps the store and records every artifact submission to the pipeline transcript so operators can trace exactly what each agent produced.

## Related pages

- [MCP Architecture](mcp-architecture.md) — the MCP server that exposes artifact submission tools
- [Concepts](concepts.md) — artifact types as first-class concepts

## Work Units in the plan artifact

A `plan` may use `## Work Units` as a recommended convention for
independent work. A unit can combine `Directories:` and exact `Paths:`, with real
`Depends on:` prerequisites. When neither ownership field is present, the
executor infers ownership from that unit's steps' `Files:` targets. The executor uses this extracted information
best-effort: missing or inconsistent structure does not reject the plan.

`max_parallel_workers` limits simultaneous workers, so additional ready work
runs in queued waves. Exact paths remain file-level ownership; conflicting
files or directory containment serialize, while disjoint files in the same
directory may proceed together. Assignments to `.agent`, `.git`, and
`.worktrees` are removed from worker briefs; unknown ownership remains in the
main session. The brokered write protection remains authoritative.

The exact guidance and worked example live in
`.agent/artifact-formats/plan.md` and the bundled
`submit-plan-artifact` skill.

## Unplanned Work in the development-result artifact

A `development_result` artifact may record work required by the request but
omitted from the plan, such as a contract mismatch or a verification gap discovered
during implementation. The developer describes the criterion, changed paths,
and reproducible proof directly in the free-form body. Complete and verify omitted
required work in the current development phase; recording an item does not defer
it to a later iteration.
