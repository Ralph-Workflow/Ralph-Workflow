# policy_remediation_analysis_decision artifact format

Report whether the policy's guard rails and commands work, and which declared
facts or markers the repository contradicts. Submit markdown with `ralph_submit_md_artifact`
(`artifact_type: policy_remediation_analysis_decision`).

## Completed example

```markdown
---
type: policy_remediation_analysis_decision
status: completed
---

## Summary

- [SUM-1] No counterexample was found for the declared criteria.

## Criterion Verdicts

- [PR-001] Criterion: the declared verification command resolves. Expected observation: `make verify` exits 0. Verdict: met. Evidence: `make verify` exits 0. Location: verification-policy.md RALPH-COMMAND.
```

## Request-changes example

```markdown
---
type: policy_remediation_analysis_decision
status: request_changes
---

## Summary

- [SUM-1] One declared command is not met.

## What Came Up Short

- [PR-001] Criterion: the declared verification command resolves. Expected observation: `make verify-all` exits after invoking a target. Verdict: not met. Evidence: make reports no rule for `verify-all`. Location: verification-policy.md RALPH-COMMAND.

## Criterion Verdicts

- [PR-001] Criterion: the declared verification command resolves. Expected observation: `make verify-all` exits after invoking a target. Verdict: not met. Evidence: make reports no rule for `verify-all`. Location: verification-policy.md RALPH-COMMAND.
```

## Sections

- `## Summary` is required and has exactly one item.
- `## Criterion Verdicts` is required and non-empty, except when a follow-up
  review reports nothing but earlier points that are still open. Each
  item has a unique `PR-###` ID and `Criterion:`, `Expected observation:`,
  `Verdict:`, non-empty `Evidence:`, and non-empty `Location:` fields. Every
  non-met verdict has a same-ID mirror in `## What Came Up Short` or, in a
  follow-up review, in `## Open Points`.
- `## Earlier Points` is required when the prompt lists earlier points, with
  exactly one item for each, under its own ID:
  `- [OP-3] State: caught. Evidence: <the seed and both exit codes>`. `State:` is
  `caught` only when the guard rail now fails on the seed and passes without it.
  A point without such a seed closes with `repaired` and its kind:
  `Kind: false_alarm. State: repaired. Now passes: <input, exit code>. Still
  fails: <violation of the same rule, exit code>. Evidence: <...>` with both
  fields, or `Kind: wrong_statement` or `Kind: repeated_check` with
  `State: repaired. Evidence: <...>`. Either of these two also closes as
  `Kind: duplicate. State: repaired. Same as: [OP-3]. Evidence: <...>` when that
  other point stays open or its seed is caught. A point recorded as an escape or
  without a kind closes only with `caught`. Otherwise it is `open`. Only these
  fields close a point. Do not repeat the point as a `PR-###` item.
- `## What Came Up Short` is required and non-empty for `failed`, and for
  `request_changes` unless an earlier point is still `open`; it mirrors attributable localized non-met criterion verdicts and is
  omitted for `completed`.
- `## Open Points` is only for a follow-up review, which says so in its prompt.
  It holds the `not met` verdicts that do not send the work back, each with the
  same ID and fields as its verdict and the seed first in `Evidence:`. An item is
  either here or in `## What Came Up Short`, never in both.
- An item under `## What Came Up Short` or `## Open Points` starts with its kind
  when one fits: `Kind: escape.`, `Kind: false_alarm. Input: <path>.`,
  `Kind: wrong_statement.` or `Kind: repeated_check.`, followed by `Criterion:`.
  Another spelling is refused, and an item without a kind counts as an escape.
  `Input:` holds only the path of a file the repository tracks, from the
  repository root and without a line number, and is left out for a constructed
  input. In a follow-up review a false alarm without such a
  file is kept as an open point and sends nothing back. A recorded kind decides
  how the point closes later. Ralph Workflow cannot tell whether the review that
  reported the point chose the right kind, nor whether the two fields of a false
  alarm are true.
  A `Kind:` written after `Criterion:` is read as
  plain text, so that item counts as an escape and closes only with `caught`.
- `## How To Fix` is not permitted. A working gate that exposes a product
  failure is attribution, not a policy shortfall.
- `## Execution evidence` holds one `RALPH-EVIDENCE:` line per declared
  command. A full gate or whole suite is never run: record `"exit_code": null`
  with `wiring`, `guard`, `probe`, `seed_exit_code`, and `clean_exit_code`.
  `wiring` is a repository file that contains `guard`, or
  `external: <where>` when the command is wired outside the repository, which
  is recorded as unverified. Add
  `product_violation` to a proven guard rail that fails on existing product
  code, or `missing_dependency` to a command the environment cannot run.

`status` is `completed`, `request_changes`, `failed`, or, in a follow-up review,
`open_points`: nothing is sent back, but points remain, so it is no approval.
`met` means no
counterexample was found. A guard rail or command that is `not evaluable`
requires `failed` rather than completion. A fact gets a verdict only when it is
vague or contradicted (`not met`). Name the key of a fact you can neither confirm
nor contradict in the summary; a `not evaluable` fact is rejected. A `completed`
decision names every declared `deterministic:` command in the `Criterion:` of a verdict.

Write one item per defect, at most 80 words, and put guard rails that let a seed
through first: name the guard rail, the expected result, and the seed that escaped.

See `.agent/artifact-formats/examples/policy_remediation_analysis_decision.md`
for the validator-backed complete example.
