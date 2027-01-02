# Open bugs

This is the register of confirmed bugs in Ralph Workflow that are not fixed on `main`, ordered by priority. [The status guide](README.md) explains every field and how to work on an entry. Paths are relative to `ralph-workflow/`.

## Medium priority

### nested-commands-not-refused

- **Priority:** medium
- **Area:** agent tools
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#some-nested-commands-are-not-refused)
- **What happens:** `exec` applies its rules to most commands that a shell would run inside another one. Some nested forms are still not recognized.
- **Where:** `ralph/mcp/tools/_exec_git_verbs.py` (`_in_shell_text`, `_substituted`, `refused_git_command`); `ralph/mcp/tools/_exec_safety.py` (`refuse_denied_parts`)
- **Done when:** Every command that the shell would run in a call gets the same verdict as the same command on its own, and quoted text that never runs is not refused.

### local-file-lost-after-abort

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-local-file-is-missing-after-an-aborted-rebase)
- **What happens:** A local file that is in the way of an update is moved away first. If the update stops at a conflict, the incoming file is at its place, and the local one counts as replaced. When the rebase is then aborted, the incoming file goes away and the local one is not put back. A copy is kept and named once.
- **Where:** `ralph/git/saved_local_files.py` (`taken_away`, `_is_replaced`)
- **Done when:** After an aborted rebase, the local file is back if its place is empty, and otherwise both versions are named.

### agent-removes-ignore-rule

- **Priority:** medium
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#files-that-an-agent-stops-ignoring-are-committed)
- **What happens:** If an agent of the run removes a line from `.gitignore`, the files it covered are staged like new work.
- **Where:** `ralph/git/operations.py` (`stage_all`)
- **Done when:** Files that became visible through the run's own change to an ignore rule are held back and named to the development agent and the commit review.

### failed-git-answer-means-clean

- **Priority:** medium
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Several callers treat a failed or empty answer from git as proof that nothing changed. A stale resolution can then be replayed together with files that were never committed.
- **Where:** `ralph/pipeline/_owned_landing_reintegration.py` (`replay_stale_resolution`); `ralph/git/held_back_files.py`
- **Done when:** For each caller, a failing or cut-off git answer leads to `unknown`: nothing is committed, moved or deleted, and the step is retried.

### lock-owner-check-too-short

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** none
- **What happens:** The check whether a lock file still has a live owner gets 0.5 seconds. On a busy machine it does not answer in time, and an integration can wait for minutes on a lock nobody holds. Only `packed-refs.lock` gets more time.
- **Where:** `ralph/git/_lock_liveness.py` (`_PROBE_TIMEOUT_S`, `_scan_proc`)
- **Done when:** On a machine under full load, an abandoned lock is recognized in the first attempts, and a lock with a live owner is never removed.

### moved-branch-holds-run

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-moved-branch-holds-the-run)
- **What happens:** If the branch is moved by hand while Ralph Workflow has a rebase paused, every check finds the same mismatch and the run is held without an end.
- **Where:** `ralph/pipeline/conflict_resolution/rebase_loop.py` (`current_rebase_identity`)
- **Done when:** After three identical checks the run saves the paused work under a ref, ends its own rebase, names the ref and integrates again.

### unowned-target-not-reconciled

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** none
- **What happens:** If the target branch is checked out nowhere and has diverged from the remote, its remote tip is looked up under `refs/heads` and never found. The branch is not reconciled.
- **Where:** `ralph/pipeline/auto_integrate_remote_reconcile.py` (`_unowned_target_preconditions`); `ralph/git/merge.py` (`observe_branch_sha`)
- **Done when:** A diverged target branch without a checkout is reconciled with the remote in a temporary worktree and pushed.

### feature-branch-name-collision

- **Priority:** medium
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Two steps compare the paused rebase with a branch that is literally called `feature`. If the repository has such a branch, the rebase is aborted and resolved conflicts are lost.
- **Where:** `ralph/pipeline/auto_integrate_planning.py` (`_abort_and_fallback_merge`, `_finish_paused_rebase`)
- **Done when:** An unrelated branch called `feature` changes nothing: the paused rebase is finished, and the branch keeps its commit.

### no-first-push-to-empty-remote

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#nothing-is-pushed-to-an-empty-remote)
- **What happens:** If the remote does not have the target branch yet, the failed fetch counts as an unreachable remote. The first push never happens.
- **Where:** `ralph/pipeline/auto_integrate_sync.py` (`_fetch_target`)
- **Done when:** A whole run against an empty bare remote creates the target branch there. An unreachable remote is still reported as unreachable.

### rollback-repeated-on-resume

- **Priority:** medium
- **Area:** run state
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** If git fails while a resumed run checks whether a rejected proposal was already rolled back, the answer is `no` and the rollback runs again. Newer work can be lost.
- **Where:** `ralph/git/proposal_seal.py` (`rollback_completed`)
- **Done when:** A failing git call during that check stops the resume with a message and does not start a second rollback.

### interrupted-tests-count-as-failures

- **Priority:** medium
- **Area:** project check
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#interrupted-tests-count-as-failures)
- **What happens:** When a stop signal ends a parallel group of tests before its closing summary, failures that come only from the stop are left out if the output is from Cucumber and the error is a lost connection to the same machine. For other test programs and other errors they are reported as real failures.
- **Where:** `ralph/pipeline/gate_stopped_lanes.py` (`without_what_follows_from_a_stopped_lane`); `ralph/pipeline/gate_killed_scenarios.py` (`without_killed_scenarios`)
- **Done when:** Failures that appear only after the group's own stop signal and come only from the stop are left out. Any failure before the signal stays a real failure, and a group without a summary never counts as passed.

### reading-counts-as-activity

- **Priority:** medium
- **Area:** agent supervision
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-program-that-only-reads-delays-the-silence-limit)
- **What happens:** Opening and closing a file without a change is reported as source activity and restarts the silence limit.
- **Where:** `ralph/agents/invoke/_workspace.py` (`record_access`)
- **Done when:** A program that only reads does not extend the silence limit, and an agent whose subagents or jobs only read is not stopped as silent.

### dead-run-ids-kept

- **Priority:** medium
- **Area:** run state
- **Evidence:** reproduced
- **State:** open
- **User page:** none
- **What happens:** A run that ends through a closed terminal, a termination signal or a kill stays listed as active. Its temporary files are never removed by age.
- **Where:** `ralph/workspace/agent_dir_retention.py` (`register_active_run`, `unregister_active_run`, `_active_run_ids`)
- **Done when:** The next start removes ids of runs whose process is gone and keeps those of live runs.

### unit-tests-start-real-agent

- **Priority:** medium
- **Area:** test suite
- **Evidence:** reproduced
- **State:** open
- **User page:** none
- **What happens:** Three unit tests reach the agent check of the recovery and start the installed `claude` program.
- **Where:** `tests/project_policy/test_policy_handback_working_tree.py` (`test_blocked_handback_leaves_no_policy_scope_path_dirty`, `test_post_remediation_ready_handback_leaves_no_policy_scope_path_dirty`, `test_post_preflight_footer_is_neutralized_after_handback`); `ralph/recovery/canary_probe.py` (`run_canary_probe`)
- **Done when:** With stand-ins for all agent programs first on `PATH`, the unit suite starts none of them, and a unit test that tries to start an installed agent fails by name.

## Low priority

### stopped-series-loses-commits

- **Priority:** low
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Recovery ends an open cherry-pick or revert series with `--quit`. The commits that were still to come are dropped without a message.
- **Where:** `ralph/pipeline/auto_integrate_recovery_legacy.py` (`_recover_sequencer_state`); `ralph/pipeline/_auto_integrate_recovery_git_state.py` (`run_sequencer_quit`)
- **Done when:** The remaining commits of a series that is ended are kept under a ref and named.

### refusal-snapshot-always-fails

- **Priority:** low
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** The snapshot before a refused integration asks for the branch `HEAD`, which does not exist under `refs/heads`. It always ends with `HEAD unreadable; snapshot refused`.
- **Where:** `ralph/pipeline/auto_integrate_rebase_merge.py` (`_preserve_refusal_paths`); `ralph/git/merge.py` (`observe_branch_sha`)
- **Done when:** In a normal repository the snapshot is created and its ref is named.

### reftable-branches-not-found

- **Priority:** low
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** Branches are read from the files of the git folder. In a repository that stores refs as a reftable every branch counts as missing.
- **Where:** `ralph/git/merge.py` (`observe_branch_sha`)
- **Done when:** In a reftable repository, branches are found through git, or the start ends with a clear message.

### search-in-chain-shown-as-failure

- **Priority:** low
- **Area:** agent tools
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** A search that is the whole command and finds nothing is shown as `no match`. As the last part of a longer command line it is shown as `FAIL` with exit code 1.
- **Where:** `ralph/mcp/tools/_exec_completed_process.py`
- **Done when:** A command line whose only non-zero exit comes from a search without a match is not shown as a failure. Every other failure still is.

### cooldown-shown-as-zero

- **Priority:** low
- **Area:** display
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** The line about a fallback prints the retry delay as the cooldown. It can say `cooldown 0ms` while minutes remain, and calls an agent unavailable that only left its work unfinished. [The cooldown rules](../../ralph-workflow/docs/agents/cooldown-invariant.md) define the terms.
- **Where:** `ralph/pipeline/run_loop.py` (`_display_recovery_event`)
- **Done when:** The line shows the remaining cooldown and the actual reason.

### plan-shown-as-missing

- **Priority:** low
- **Area:** display
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** After a resume the start header says `plan=ready`, and the lines below say `no plan loaded yet` and `no decisions recorded yet`.
- **Where:** `ralph/display/parallel_display.py` (`_plan_lines`, `_decision_log_lines`)
- **Done when:** After a resume with a plan and recorded decisions, neither line says that they are missing.

### unsaved-result-shown-as-not-run

- **Priority:** low
- **Area:** project check
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** If the result of the project check cannot be saved, for example on a full disk, the closing line says that the check did not run.
- **Where:** `ralph/pipeline/advisory_gate.py` (`run_advisory_publication_gate`); `ralph/pipeline/publication_gate.py` (`_save_record`)
- **Done when:** With a failing write, the closing line gives the result and says that it could not be saved.

### declared-check-limit-ignored

- **Priority:** low
- **Area:** project check
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** The project check after a landing uses a fixed limit and the time of the last pass. It ignores `verification_enforced_limit` in the project's verification policy.
- **Where:** `ralph/pipeline/publication_gate.py` (`gate_timeout_seconds`)
- **Done when:** A longer limit declared in the verification policy applies to the project check after a landing.

### skill-metadata-deleted-by-name

- **Priority:** low
- **Area:** skills
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Installing skills deletes any `metadata.json` in a sibling skill root, also a folder or file that Ralph Workflow did not create.
- **Where:** `ralph/skills/_installer.py` (`_mirror_baseline_skills_to_siblings`)
- **Done when:** A `metadata.json` that Ralph Workflow did not create stays unchanged and is named.

### secret-names-incomplete

- **Priority:** low
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** The list of file names that are never committed has `.env` and `.env.local`, but not names such as `.env.production`.
- **Where:** `ralph/git/secret_content.py` (`NEVER_COMMITTED_SECRET_NAMES`)
- **Done when:** Environment files with a stage in their name are held back, and example files such as `.env.example` are not.

### lint-bypasses-not-recognized

- **Priority:** low
- **Area:** project policy
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** The check for new lint bypasses does not know some whole-file forms, such as `pylint: skip-file`.
- **Where:** `ralph/project_policy/_lint_bypass.py` (`LintBypass`)
- **Done when:** A new whole-file bypass for each supported tool is reported, and existing ones are not.
