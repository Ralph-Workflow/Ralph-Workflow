# Known issues

Use this page to check whether a problem you see is already known, and what you can do about it. It lists open bugs on `main` that you can notice or work around. Each entry links to its status, which says how the bug is known and whether a fix is in progress. Fixed bugs are in the [changelog](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/ralph-workflow/CHANGELOG.md).

For a problem that is not listed here, start with [Troubleshooting](troubleshooting.md).

## Issues that can affect your files or commits

### Files that an agent stops ignoring are committed

When an agent removes a line from `.gitignore`, the files it covered can end up in the next commit of Ralph Workflow.

**What you can do:** List private files in `.git/info/exclude` as well. Commits do not change that file.

**Status:** [agent-removes-ignore-rule](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#agent-removes-ignore-rule)

### A local file is missing after an aborted rebase

If a local file is in the way of an update, the update stops at a conflict and the rebase is then aborted, the file is not put back. A copy is kept for some time in `.git/ralph-saved-files`. A message names it once and shows the command that gets it back.

**What you can do:** Copy the file back from `.git/ralph-saved-files`.

**Status:** [local-file-lost-after-abort](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#local-file-lost-after-abort)

### Nothing is pushed to an empty remote

If the remote does not have the target branch yet, Ralph Workflow treats it as unreachable and keeps the commits local.

**What you can do:** Push the target branch once by hand.

**Status:** [no-first-push-to-empty-remote](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#no-first-push-to-empty-remote)

### Some nested commands are not refused

The `exec` tool refuses certain commands and finds most of them inside another command as well, but not all.

**What you can do:** Do not rely on the refusal as a security boundary. Run agents with an account that has only the permissions they need.

**Status:** [nested-commands-not-refused](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#nested-commands-not-refused)

## Issues that cost a run time

### Interrupted tests count as failures

When a time limit stops a group of tests, errors that come only from the stop can be reported as real failures. Lost connections in Cucumber output are recognized.

**What you can do:** Look for a time limit in the output before you look for a fault in the code.

**Status:** [interrupted-tests-count-as-failures](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#interrupted-tests-count-as-failures)

### A moved branch holds the run

If you move the branch by hand while a rebase of Ralph Workflow is paused, the run does not continue on its own. Nothing is lost.

**What you can do:** Do not move the branch while a run integrates changes.

**Status:** [moved-branch-holds-run](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#moved-branch-holds-run)

### A program that only reads delays the silence limit

A stuck agent is stopped later than configured while another program keeps reading project files.

**Status:** [reading-counts-as-activity](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#reading-counts-as-activity)

## Issues with tools and display

| What you see | What it means | Status |
|---|---|---|
| A command line that ends with an `rg` or `grep` search shows `FAIL` with exit code 1 | The search found nothing. This is not an error. | [search-in-chain-shown-as-failure](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#search-in-chain-shown-as-failure) |
| A line about a fallback says `cooldown 0ms` | The agent can still have a cooldown. The log has the remaining time. | [cooldown-shown-as-zero](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#cooldown-shown-as-zero) |
| After a resume, the header says `no plan loaded yet` | The run uses its existing plan if the line above says `plan=ready`. | [plan-shown-as-missing](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#plan-shown-as-missing) |
| Branches are reported as missing in a repository that uses the reftable format | Ralph Workflow reads only the default format of git. Use a repository in that format. | [reftable-branches-not-found](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#reftable-branches-not-found) |

## Related pages

- [Troubleshooting](troubleshooting.md): symptoms, causes and fixes
- [Recovery](recovery.md): retries, checkpoints and resuming a run
- [Diagnostics](diagnostics.md): what `ralph --diagnose` checks
