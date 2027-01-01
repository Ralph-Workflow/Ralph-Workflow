# Project status

Start here to find out what is broken in Ralph Workflow, what is waiting for the maintainer, and what to work on next. This page is for AI agents and contributors. Users find symptoms and workarounds in [Known issues](../../ralph-workflow/docs/sphinx/known-issues.md).

| Question | Go to |
|---|---|
| What is broken and not fixed on `main`? | [Open bugs](open-bugs.md) |
| What does the maintainer have to settle first? | [Open decisions](open-decisions.md) |
| What is fixed? | [Changelog](../../ralph-workflow/CHANGELOG.md) |
| How do I verify a change? | [Verification](../agents/verification.md) |

## Fields of an open bug

Each bug is one `###` section in [Open bugs](open-bugs.md). The heading is its ID. An ID never changes and is never used again. The fields are always present and in this order.

| Field | Values and meaning |
|---|---|
| Priority | `high`: can lose or publish work, get past a safety rule, or send runs after the wrong problem. `medium`: holds up runs, wastes their time, or needs rare conditions to do harm. `low`: misleading output or a small gap. |
| Area | The part of the product it belongs to. |
| Evidence | `seen in runs`: happened in a real run. `reproduced`: triggered on purpose. `found in code`: follows from the source and has not been triggered. |
| State | `open`: nobody works on it. `fix in progress`: a fix is being written or tested and is not on `main`. |
| User page | The entry in Known issues, or `none` if users cannot notice or avoid the bug. |
| What happens | The wrong behavior and its cause. |
| Where | Files relative to `ralph-workflow/`, with the function, class or constant. |
| Done when | The observable result that proves the fix. Turn it into the failing test. |

## Work on a bug

1. Take the first entry with the state `open`, unless your task names another one. Leave `fix in progress` entries alone.
2. Follow the required workflows in [`AGENTS.md`](../../AGENTS.md#required-workflows) for debugging and tests.
3. Reproduce the bug first. If the evidence is `found in code` and it cannot happen, remove the entry instead of fixing it.
4. Write a failing test from `Done when`, then fix the cause.
5. In the same change, remove the entry here and its entry in Known issues, and add the fix to the changelog. Keep the Known issues entry if another open bug still links to it.
6. Run the checks in [Verification](../agents/verification.md).

## Add a bug

Add an entry only for a confirmed fault with a place in the source. Put it under its priority and fill in every field. If users can notice or avoid it, add an entry to Known issues and link both ways. `tests/test_open_bug_register.py` checks the format, the named places and the links.
