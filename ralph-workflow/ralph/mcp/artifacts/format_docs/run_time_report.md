# run_time_report artifact format

A runtime-generated summary of one pipeline run. It is written to
`.agent/artifacts/run_time_report.md`; agents do not submit it with
`ralph_submit_md_artifact`.

The report has frontmatter `type: run_time_report`, `outcome:`,
`elapsed_seconds:`, and `final_phase:`, plus these sections: `Summary`,
`Timing`, `Phases`, `Slowest Steps`, `Signals`, and the optional
`Ending`, `Memory Findings`, `Development Timebox`, and `Cycle Timebox`
sections. A completed run adds `Ending`: whether it ended with open work, the
last commit and where it is published, the result of the project check on that
commit, the last analysis, and the command that goes on.
Each section has stable-ID list items. Its fixed shape makes runs comparable
without reading logs. A non-completed run whose
`last_failure_category` is `artifact_validation` adds the `SG-2` validation
failure signal; completed runs and other failure categories do not include it.

```markdown
---
type: run_time_report
outcome: failed
elapsed_seconds: 12.500
final_phase: development
---

## Summary
- [SUM-1] failed; total wall-clock time was 12.500s.

## Timing
- [T-1] Total wall-clock time: 12.500s.
- [T-2] Agent-controlled time: unavailable; the runtime does not yet classify it.
- [T-3] Imposed time: unavailable; the runtime does not yet classify waits.
- [T-4] Imposed-time rise: unavailable until two classified reports exist.

## Phases
- [P-1] Final phase: development.
- [P-2] development: 9s.
- [P-3] planning: 3s.

## Slowest Steps
- [SS-1] development: 9s.
- [SS-2] planning: 3s.

## Memory Findings
- [MF-1] Bounded buffers verified; no additional growth surface found.

## Signals
- [SG-1] Agent calls: 1; retries: 0; continuations: 0; fallbacks: 0.
- [SG-2] VALIDATION FAILURE: run ended with an unresolved artifact validation failure (last_failure_category=artifact_validation); the failing artifact must be repaired and resubmitted.
```

The reporting budget is 1,600 characters. Per-phase values use the maximum
elapsed time for each phase across iterations; only the six slowest phases are
listed. Phases are dropped before lines of `Ending` when the report would not
fit. The counts in `SG-1` cover the whole run since it first began, and the
elapsed time covers the last start. Unavailable telemetry is stated rather than guessed. The optional
`Memory Findings` section is populated only from newline-delimited
`RALPH_RUN_TIME_REPORT_MEMORY_FINDINGS`; blank entries are dropped and at most
eight findings are retained. Leave it unset for the normal fixed report.

See `.agent/artifact-formats/examples/run_time_report.md` for a complete
example.
