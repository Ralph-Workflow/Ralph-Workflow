# Known issues

Use this page to check whether a problem you see is already known, and what you can do about it. It lists open bugs on `main` that you can notice or work around. Each entry links to its status, which says how the bug is known and whether a fix is in progress. Fixed bugs are in the [changelog](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/ralph-workflow/CHANGELOG.md).

For a problem that is not listed here, start with [Troubleshooting](troubleshooting.md).

## Issues that can affect your files or commits

### Conflict clean-up follows symbolic links

After a merge conflict, Ralph Workflow can change files behind a symbolic link, also outside the project.

**What you can do:** Avoid links to folders outside the project in a worktree where Ralph Workflow integrates changes.

**Status:** [conflict-cleanup-follows-links](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#conflict-cleanup-follows-links)

### A conflict agent's extra change can land

An agent that resolves a conflict can change a file that has nothing to do with it. The log says that the change was reverted, but it can still be in the commit.

**What you can do:** Look at the commit after a conflict with `git show`.

**Status:** [conflict-agent-change-lands](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#conflict-agent-change-lands)

### A hard stop during conflict recovery can lose a commit

If the process is killed while it continues a rebase, one of your run's commits can be missing afterwards.

**What you can do:** Stop a run with Ctrl+C and let it finish. After a hard stop, look for the commit with `git reflog`.

**Status:** [hard-stop-loses-commit](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#hard-stop-loses-commit)

### A hard stop during an update can leave a local file away

An ignored local file that is in the way of an update is moved for a moment. After a kill in that moment it can be missing, or lie next to its old place with `.ralph-aside-` in its name. Git does not ignore that name.

**What you can do:** After a hard stop, check `git status` for such a file before you resume the run, and move it back.

**Status:** [private-file-not-put-back](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#private-file-not-put-back), [set-aside-name-not-ignored](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#set-aside-name-not-ignored)

### Files that stop being ignored are committed

When a line disappears from `.gitignore`, the files it covered can end up in the next commit of Ralph Workflow.

**What you can do:** List private files in `.git/info/exclude` as well. Commits do not change that file.

**Status:** [unignored-files-committed](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#unignored-files-committed), [agent-removes-ignore-rule](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#agent-removes-ignore-rule)

### Linked skill folders are overwritten

If a skill folder or a file in it is a symbolic link, an update of the built-in skills can write to the place behind the link. If one skill root is a link to another, its skills can be destroyed.

**What you can do:** Copy skills into the folder instead of linking them.

**Status:** [linked-skills-overwritten](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#linked-skills-overwritten)

### An older installation replaces newer skills

If two versions of Ralph Workflow are used on the same project, the older one puts its older built-in skills back and commits them.

**What you can do:** Use one version per project.

**Status:** [older-version-replaces-skills](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#older-version-replaces-skills)

### Your uncommitted edits can end up in a policy commit

If git fails at the wrong moment, edits you made before a policy round can be committed as part of it.

**What you can do:** Commit your own edits before you start a run.

**Status:** [user-edits-in-policy-commit](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#user-edits-in-policy-commit)

### A second rescue can replace the first saved copy

If Ralph Workflow saves the same files twice on the same commit, the second copy can replace the first.

**Status:** [rescue-copy-overwritten](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#rescue-copy-overwritten)

### A hard stop during a policy landing leaves work in the stash

After a kill in that moment, development work is in the git stash and not in the working tree.

**What you can do:** Start the run again. It names the stash and the commands that bring the work back.

**Status:** [policy-kill-leaves-stash](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#policy-kill-leaves-stash)

### Nothing is pushed to an empty remote

If the remote does not have the target branch yet, Ralph Workflow treats it as unreachable and keeps the commits local.

**What you can do:** Push the target branch once by hand.

**Status:** [no-first-push-to-empty-remote](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#no-first-push-to-empty-remote)

### Some nested commands are not refused

The `exec` tool refuses certain commands, but does not recognize all of them inside another command.

**What you can do:** Do not rely on the refusal as a security boundary. Run agents with an account that has only the permissions they need.

**Status:** [nested-commands-not-refused](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#nested-commands-not-refused)

## Issues that cost a run time

### The planner is asked to repair an old check failure

A failed project check is still reported to the planner after the same check has passed in another worktree on the same files.

**Status:** [old-check-failure-reported](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#old-check-failure-reported)

### Interrupted tests count as failures

When a time limit stops a group of tests, scenarios that it interrupted can be reported as real failures.

**What you can do:** Look for a time limit in the output before you look for a fault in the code.

**Status:** [interrupted-tests-count-as-failures](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#interrupted-tests-count-as-failures)

### Agents repeat a full check on unchanged code

If steps of the project check are cut off by a time limit, an agent can run the whole check many times without changing anything.

**Status:** [full-check-repeated](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#full-check-repeated)

### A moved branch holds the run

If you move the branch by hand while a rebase of Ralph Workflow is paused, the run does not continue on its own. Nothing is lost.

**What you can do:** Do not move the branch while a run integrates changes.

**Status:** [moved-branch-holds-run](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#moved-branch-holds-run)

### A program that only reads delays the silence limit

A stuck agent is stopped later than configured while another program keeps reading project files.

**Status:** [reading-counts-as-activity](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#reading-counts-as-activity)

### An agent is checked although it just worked

After a failed attempt, Ralph Workflow can check whether the agent still answers even if it clearly did. Each check is a real agent call and takes up to 30 seconds.

**Status:** [agent-probed-after-work](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#agent-probed-after-work)

## Issues with tools and display

| What you see | What it means | Status |
|---|---|---|
| `exec` refuses a complete argument list that contains line breaks | The list is valid. Without raw line breaks the same call works. | [line-breaks-in-argument-list](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#line-breaks-in-argument-list) |
| A `grep_files` call fails as invalid JSON at `include` or `exclude` | The agent wrote a pattern without quotes or brackets. A list such as `["*.py"]` works. | [single-pattern-not-accepted](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#single-pattern-not-accepted) |
| `read_file` refuses `limit` next to `line_start` and `line_end` | The limit differs from the length of the range. The range alone works. | [read-limit-refused](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#read-limit-refused) |
| A command line that ends with an `rg` or `grep` search shows `FAIL` with exit code 1 | The search found nothing. This is not an error. | [search-in-chain-shown-as-failure](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#search-in-chain-shown-as-failure) |
| A line about a fallback says `cooldown 0ms` | The agent can still have a cooldown. The log has the remaining time. | [cooldown-shown-as-zero](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#cooldown-shown-as-zero) |
| After a resume, the header says `no plan loaded yet` | The run uses its existing plan if the line above says `plan=ready`. | [plan-shown-as-missing](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#plan-shown-as-missing) |
| Branches are reported as missing in a repository that uses the reftable format | Ralph Workflow reads only the default format of git. Use a repository in that format. | [reftable-branches-not-found](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#reftable-branches-not-found) |
| `~/.cache/ralph-workflow/dev/mcp-snapshots` keeps growing | Old folders are not removed. While no run is active, you can delete the folder. | [snapshot-folders-grow](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/status/open-bugs.md#snapshot-folders-grow) |

## Related pages

- [Troubleshooting](troubleshooting.md): symptoms, causes and fixes
- [Recovery](recovery.md): retries, checkpoints and resuming a run
- [Diagnostics](diagnostics.md): what `ralph --diagnose` checks
