# Open bugs

This is the register of confirmed bugs in Ralph Workflow that are not fixed on `main`, ordered by priority. [The status guide](README.md) explains every field and how to work on an entry. Paths are relative to `ralph-workflow/`.

## High priority

### conflict-cleanup-follows-links

- **Priority:** high
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#conflict-clean-up-follows-symbolic-links)
- **What happens:** Clean-up after a conflict puts back or moves aside paths that an agent changed without being asked. If a part of such a path is a symbolic link, the change is made behind the link, also outside the project.
- **Where:** `ralph/pipeline/conflict_resolution/stray_paths.py` (`restore_one_unrequested_path`, `move_stray_aside`, `revert_unrequested_paths`)
- **Done when:** With a folder replaced by a link, a link replaced by a folder, a link in the middle of a path and a dangling link, a conflict round changes nothing behind a link and its message names what it left alone.

### conflict-agent-change-lands

- **Priority:** high
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-conflict-agents-extra-change-can-land)
- **What happens:** If a conflict agent stages a change outside the conflict, the clean-up restores the file from the index, which already holds that change. The log says it was reverted, and the change is still in the commit.
- **Where:** `ralph/pipeline/conflict_resolution/stray_paths.py` (`revert_unrequested_paths`); `ralph/pipeline/conflict_resolution/rebase_loop.py` (`_touched_nothing_unexpected`)
- **Done when:** After a rebase stop and after a merge, an unrequested change that the agent staged is in neither the commit nor the working tree, and the replayed commit keeps all of its own changes.

### hard-stop-loses-commit

- **Priority:** high
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-hard-stop-during-conflict-recovery-can-lose-a-commit)
- **What happens:** If the process is killed while `git rebase --continue` runs, the resumed rebase can finish without one of the replayed commits, or the run cannot get past the rebase.
- **Where:** `ralph/git/rebase/rebase_continuation.py` (`continue_rebase_at`, `_continue_rebase_once`)
- **Done when:** Killing the process at any git call during the continuation loses no commit: after a resume every replayed commit has landed with its author and message, or the run names where it is kept.

### unignored-files-committed

- **Priority:** high
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#files-that-stop-being-ignored-are-committed)
- **What happens:** When an incoming commit removes a line from `.gitignore`, the files it covered become untracked files. The next `git add -A` stages them.
- **Where:** `ralph/git/operations.py` (`stage_all`); `ralph/git/commit_review.py` (`stage_all`)
- **Done when:** A file that only became visible through an update stays out of Ralph Workflow's commits until a person commits it, ignores it or deletes it, and the run names it once.

### linked-skills-overwritten

- **Priority:** high
- **Area:** skills
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#linked-skill-folders-are-overwritten)
- **What happens:** Installing the built-in skills writes through a linked skill root, `SKILL.md`, marker or `metadata.json`. If a sibling skill root is a link to the main one, each skill is deleted and replaced by a link to itself.
- **Where:** `ralph/skills/_installer.py` (`_mirror_skill_to_sibling_root`, `_mirror_baseline_skills_to_siblings`); `ralph/skills/_content.py` (`materialize_skills_to_claude_dir`)
- **Done when:** An install with a linked root, a linked skill folder and a linked file leaves everything behind the links unchanged and destroys no skill.

### user-edits-in-policy-commit

- **Priority:** high
- **Area:** project policy
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#your-uncommitted-edits-can-end-up-in-a-policy-commit)
- **What happens:** `list_dirty_paths` returns an empty set when `git status` fails. Edits from before a policy round then count as made by the round and can be committed and landed with it.
- **Where:** `ralph/git/_dirty_paths.py` (`list_dirty_paths`); `ralph/project_policy/round_landing.py` (`_land_policy_round`)
- **Done when:** When the status call fails, the round commits nothing that it cannot tell apart from earlier edits, says so, and lands at the next safe point.

### rescue-copy-overwritten

- **Priority:** high
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-second-rescue-can-replace-the-first-saved-copy)
- **What happens:** The name of a saved patch and archive comes only from the paths and the commit. A second rescue of the same paths on the same commit overwrites the first. Quarantine folders are named by the clock in whole seconds and can be shared the same way.
- **Where:** `ralph/pipeline/integration_ladder.py` (`preserve_via_temp_index`, `quarantine_and_restore`)
- **Done when:** Two rescues of the same paths on the same commit, also within one second, leave two complete copies.

### policy-kill-leaves-stash

- **Priority:** high
- **Area:** project policy
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-hard-stop-during-a-policy-landing-leaves-work-in-the-stash)
- **What happens:** Development work is stashed while a policy round lands and put back in a `finally` block. A kill skips that block. The next start names the stash and the commands to restore it, but does not restore it.
- **Where:** `ralph/project_policy/development_set_aside.py` (`development_work_set_aside`, `warn_of_work_left_in_a_stash`)
- **Done when:** After a kill at any point of the landing, the next start has the development work back in the working tree, or names the conflict that prevents it.

### nested-commands-not-refused

- **Priority:** high
- **Area:** agent tools
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#some-nested-commands-are-not-refused)
- **What happens:** `exec` checks the commands of a call against its rules, but does not find every command that a shell would run inside another one.
- **Where:** `ralph/mcp/tools/_exec_git_verbs.py` (`_in_shell_text`, `_substituted`, `refused_git_command`); `ralph/mcp/tools/_exec_safety.py` (`refuse_denied_parts`)
- **Done when:** Every command that the shell would run in a call gets the same verdict as the same command on its own, and quoted text that never runs is not refused.

### old-check-failure-reported

- **Priority:** high
- **Area:** project check
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#the-planner-is-asked-to-repair-an-old-check-failure)
- **What happens:** The planner is told that the verify command is red because of an older result of this worktree, even if the same command has since passed on the current files in another worktree. The notice names a tree hash instead of a commit.
- **Where:** `ralph/pipeline/publication_gate.py` (`_gate_notice`, `red_gate_planning_notice`)
- **Done when:** With a newer pass of the same command on exactly the current files, the planner gets no repair request. Every notice names the commit it is about.

## Medium priority

### agent-removes-ignore-rule

- **Priority:** medium
- **Area:** git integration
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#files-that-stop-being-ignored-are-committed)
- **What happens:** If an agent of the run removes a line from `.gitignore`, the files it covered are staged like new work.
- **Where:** `ralph/git/operations.py` (`stage_all`)
- **Done when:** Files that became visible through the run's own change to an ignore rule are held back and named to the development agent and the commit review.

### private-file-not-put-back

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-hard-stop-during-an-update-can-leave-a-local-file-away)
- **What happens:** An ignored file that is in the way of an update is moved away first. If the process is killed during the update, the file is not put back, and the next start says it was replaced. A copy is kept.
- **Where:** `ralph/git/saved_local_files.py` (`save_files`, `_was_put_back`)
- **Done when:** After a kill at any git call of an update, the next start puts the file back if its place is empty and git does not track it, and otherwise names both versions.

### set-aside-name-not-ignored

- **Priority:** medium
- **Area:** git integration
- **Evidence:** reproduced
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#a-hard-stop-during-an-update-can-leave-a-local-file-away)
- **What happens:** While a local file is moved away it has a temporary name next to its old place. Ignore rules for the old name do not match it, so after a kill its content can be committed.
- **Where:** `ralph/git/saved_local_files.py` (`_aside`, `_took_away`)
- **Done when:** After a kill at any point, no file with the content of an ignored file lies in the working tree under a name that git does not ignore.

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
- **What happens:** The check whether a lock file still has a live owner gets 0.5 seconds. On a busy machine it does not answer in time, and an integration can wait for minutes on a lock nobody holds.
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

### work-set-aside-during-check

- **Priority:** medium
- **Area:** project policy
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** The project check after a policy round runs while development work is still stashed. The work is missing for the whole check, and a kill in that time leaves it in the stash.
- **Where:** `ralph/project_policy/round_landing.py` (`_land_policy_round`)
- **Done when:** Development work is back in the working tree before the project check of a policy round starts.

### interrupted-tests-count-as-failures

- **Priority:** medium
- **Area:** project check
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#interrupted-tests-count-as-failures)
- **What happens:** When a stop signal ends a parallel group of scenarios before its closing summary, scenarios that failed only because of the stop are reported as real failures.
- **Where:** `ralph/pipeline/gate_killed_scenarios.py` (`without_killed_scenarios`)
- **Done when:** Failures that appear only after the group's own stop signal and come only from the stop are left out. Any failure before the signal stays a real failure, and a group without a summary never counts as passed.

### full-check-repeated

- **Priority:** medium
- **Area:** project check
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#agents-repeat-a-full-check-on-unchanged-code)
- **What happens:** The development prompt forbids repeating the full check to wait for a quiet machine. A plan can still demand a green full run as the finishing condition, and the agent then follows the plan.
- **Where:** `ralph/prompts/templates/shared/_no_exemption_for_failures.j2`; `ralph/prompts/templates/planning.jinja`; `ralph/prompts/templates/planning_analysis.jinja`
- **Done when:** The planning prompts ask for a run of the full check and a repair of every named failure, and do not make a green run the finishing condition when steps were only cut off by time.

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

### line-breaks-in-argument-list

- **Priority:** medium
- **Area:** agent tools
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** `exec` refuses a complete argument list sent as text if a string in it contains a raw line break or tab, and says that the list is incomplete.
- **Where:** `ralph/mcp/tools/_exec_stringified_argv.py` (`list_written_as_text`, `_args_tokens`)
- **Done when:** A complete list with raw line breaks and tabs runs with exactly those arguments. An incomplete list is still refused.

### single-pattern-not-accepted

- **Priority:** medium
- **Area:** agent tools
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** The schema of `grep_files` shows `include` and `exclude` only as lists. Some agents then write one pattern without quotes or brackets, and their client rejects the call as invalid JSON. The handler itself accepts one plain string.
- **Where:** `ralph/mcp/tools/bridge/_specs_file_list.py`; `ralph/mcp/tools/workspace/_path_patterns.py` (`path_patterns_param`)
- **Done when:** The schema that each client gets offers a plain string for fields that take one pattern or path, and a broken list as text gets a message that shows the right form.

### snapshot-folders-grow

- **Priority:** medium
- **Area:** run state
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** Every tool server creates a folder under `~/.cache/ralph-workflow/dev/mcp-snapshots`, and nothing removes old ones.
- **Where:** `ralph/mcp/server/_snapshots.py` (`snapshot_dir`)
- **Done when:** A start removes snapshot folders older than the retention setting and keeps those of live runs, also of runs on an older version.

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

### agent-probed-after-work

- **Priority:** low
- **Area:** agent supervision
- **Evidence:** found in code
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#an-agent-is-checked-although-it-just-worked)
- **What happens:** The probe of a failed attempt runs before the verdict. It therefore also runs for an agent that is no suspect, which [the specification](../../ralph-workflow/docs/agents/broken-agent-detection.md) excludes. Policy remediation counts its probes separately.
- **Where:** `ralph/recovery/controller.py` (`_resolve_dead_agent_verdict`)
- **Done when:** No probe runs after a clear provider signal or an attempt that changed files, conflict agents keep their probe, and the limit counts for the whole run.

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

### read-limit-refused

- **Priority:** low
- **Area:** agent tools
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#issues-with-tools-and-display)
- **What happens:** `read_file` refuses `limit` next to `line_start` and `line_end` unless it equals the length of the range.
- **Where:** `ralph/mcp/tools/workspace/_read_window.py` (`limit_as_lines`, `refused_combination`)
- **Done when:** A limit next to a line range is an upper bound: a larger one gives the range, a smaller one gives the first lines and names the next call.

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

### older-version-replaces-skills

- **Priority:** low
- **Area:** skills
- **Evidence:** seen in runs
- **State:** open
- **User page:** [known issues](../../ralph-workflow/docs/sphinx/known-issues.md#an-older-installation-replaces-newer-skills)
- **What happens:** The marker of an installed skill holds a hash and no version. An older Ralph Workflow treats a newer skill as outdated, replaces it and commits that.
- **Where:** `ralph/skills/_content.py` (`materialize_skills_to_claude_dir`, `managed_skill_marker`)
- **Done when:** A version that knows the order of skill texts leaves a newer skill in place, commits nothing and says so in one line.

### skill-metadata-deleted-by-name

- **Priority:** low
- **Area:** skills
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Installing skills deletes any `metadata.json` in a sibling skill root, also a folder or file that Ralph Workflow did not create.
- **Where:** `ralph/skills/_installer.py` (`_mirror_baseline_skills_to_siblings`)
- **Done when:** A `metadata.json` that Ralph Workflow did not create stays unchanged and is named.

### tool-catalog-write-collision

- **Priority:** low
- **Area:** run state
- **Evidence:** found in code
- **State:** open
- **User page:** none
- **What happens:** Two runs that save the tool catalog of one project use the same temporary name. If one write fails, the saved catalog is deleted.
- **Where:** `ralph/mcp/upstream/tool_catalog_cache.py` (`_write_catalog_file`)
- **Done when:** Two writers at the same time leave one complete catalog, and a failed write leaves the previous one.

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
