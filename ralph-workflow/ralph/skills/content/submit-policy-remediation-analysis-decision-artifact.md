---
name: submit-policy-remediation-analysis-decision-artifact
description: Use when reporting whether every declared policy fact, command, marker, and script holds up as a markdown artifact, or when a policy_remediation_analysis_decision was rejected for a missing criterion verdict or an unmatched shortfall
version: 2.5.0
---

# submit-policy-remediation-analysis-decision-artifact

Tool names here have no client prefix. Call each tool by the name in your tool
list, which may start with `mcp__ralph__` or with one more `ralph_`.

Read `.agent/artifact-formats/policy_remediation_analysis_decision.md`.
Probe the policy's guard rails and commands, then report whether each one
works, and which facts or markers the repository contradicts.

## Document Shape

Frontmatter: `type: policy_remediation_analysis_decision` and a closed
`status` of `completed`, `request_changes`, `failed`, or, only in a follow-up
review, `open_points`.

- `## Summary` — required; exactly one item.
- `## Earlier Points` — one item for each earlier point the prompt lists, under
  its own ID: `- [OP-3] State: caught. Evidence: <seed and both exit codes>`.
  A repaired false alarm closes with `Kind: false_alarm. State: repaired. Now
  passes: <input>. Still fails: <violation of the same rule>. Evidence: <...>`,
  a corrected statement or a removed repeated check with `Kind: wrong_statement`
  or `Kind: repeated_check` and `State: repaired. Evidence: <...>`, or as
  `Kind: duplicate. State: repaired. Same as: [OP-3]. Evidence: <...>`. An escape,
  or a point without a kind, closes only with `State: caught`. Otherwise use
  `State: open`. Only these fields close a point;
  do not repeat it as a `PR-###` item.
- `## Criterion Verdicts` — required and non-empty, except when only earlier
  points that are still open are reported. Each
  item has a unique `PR-###` ID plus `Criterion:`, `Expected observation:`,
  `Verdict:`, a non-empty `Evidence:`, and a non-empty `Location:`.
- `## What Came Up Short` — required and non-empty for `failed`, and for
  `request_changes` unless an earlier point is still open; it mirrors the attributable non-met verdicts under the same ID
  and is omitted for `completed`.
- `## Open Points` — only in a follow-up review: the `not met` verdicts that
  do not send the work back, under the same IDs. Required for `open_points`
  unless an earlier point is still open, omitted for `completed`.
- `## How To Fix` — not permitted.

A `not met` item starts with its kind when one fits, before `Criterion:`:
`Kind: escape.`, `Kind: false_alarm. Input: <path of a tracked project file>.`,
`Kind: wrong_statement.` or `Kind: repeated_check.` Leave `Input:` out when you
constructed the input.

### Deterministic Enforcement

Every enforcing command gets one `PR-###` verdict in `## Criterion Verdicts`,
which covers every `deterministic` Enforcement entry that uses it. Run the enforcer and, where
feasible, demonstrate it fails on a minimal violating input; the
gate-script policy requires demonstrated pass and fail behavior. An
enforcer that cannot fail is reported as `not met`. Never run a full gate
or whole suite: it is `met` when its wiring runs a guard rail that fails on
a seeded violation and passes without it.

`met` means no counterexample was found. A guard rail or command that cannot be
evaluated requires `failed` rather than completion. A fact gets a
verdict only when it is vague or contradicted; name the key of one you can neither
confirm nor contradict in the summary, because a `not evaluable` fact is rejected.
A gate that exposes a
product failure is attribution, not a policy shortfall.

## Submit

1. Write one complete policy_remediation_analysis_decision document in
   Markdown.
2. Optionally preview it with `ralph_verify_md_artifact`.
3. Submit with `ralph_submit_md_artifact` and
   `artifact_type: policy_remediation_analysis_decision`.
4. For a revision use `ralph_edit_md_artifact`; use staged-draft tools only
   when assembling a replacement. Use `ralph_discard_md_draft` only for a
   genuine restart.
5. After a receipt, call `declare_complete` as the final action.
