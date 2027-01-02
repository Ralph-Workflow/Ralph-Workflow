from __future__ import annotations

import ast
import re
from datetime import UTC, datetime
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Mapping

import ralph
from ralph.process.manager import (
    ProcessEvent,
    ProcessRecord,
    ProcessStatus,
    loguru_event_listener,
)

_PACKAGE_DIR = Path(ralph.__file__).resolve().parent
_LABEL_ARGUMENT = re.compile(r"label=(?:f)?[\"']([^\"']*)[\"']")
_SEVERITY_TABLE_PATH = _PACKAGE_DIR / "process" / "manager" / "_process_manager_runtime.py"

_ANSWER_LABELS = (
    "commit:head-symbolic-ref",
    "git-branch-exists",
    "git-branch-sha",
    "integration-observation-head",
    "git-is-ancestor",
    "git-observe-target-sha",
    "git-ort-residue-label",
    "git-ort-residue-tracked",
    "git-rebase:merge-base",
    "git-symbolic-ref-head",
    "integration-ladder:ref-readable",
    "integration-observation-merge-base",
    "integration_diagnostic:check_merge_head",
    "integration_diagnostic:check_rebase_head",
    "integration_diagnostic:check_ancestor",
    "integration_diagnostic:head_parents",
    "integration_diagnostic:gitdir",
    "integration_diagnostic:diff_head",
    "operation_evidence:merge_object_resolvable",
    "operation_evidence:rebase_object_resolvable",
    "planning-residue:ref-exists",
    "recovery:feature-tip-exists",
    "recovery:head-symbolic-ref",
    "repair:commit-controls",
    "repair:proposed-path",
)

_NEW_ANSWER_LABELS = (
    "commit:head-symbolic-ref",
    "git-branch-exists",
    "git-branch-sha",
    "git-observe-target-sha",
    "git-ort-residue-label",
    "git-ort-residue-tracked",
    "git-rebase:merge-base",
    "git-remote-tracking-sha-origin",
    "git-symbolic-ref-head",
    "integration-ladder:ref-readable",
    "integration-observation-merge-base",
    "operation_evidence:merge_object_resolvable",
    "operation_evidence:rebase_object_resolvable",
    "planning-residue:ref-exists",
    "recovery:feature-tip-exists",
    "recovery:head-symbolic-ref",
    "repair:commit-controls",
    "repair:proposed-path",
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_every_emitted_label_has_an_exit_code_decision.own_skill_commit": (
        "the reviewed inventory gains own-skill-commit, which asks git about the skill commit that "
        "Ralph Workflow has just made; every failure stays a reported error, so only the pinned "
        "digest and the review text change"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.cleanup_steps_keep_work": (
        "the cleanup ladder no longer builds a temporary worktree, carries a commit into it, "
        "resets the original folder to it or deletes a folder to create it again, which drops six "
        "integration-ladder labels; whether the branch is contained in the target is asked under "
        "the reviewed label git-is-ancestor, so only the table and the pinned digest change"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.saved_changes": (
        "reclaiming a target worktree keeps a copy of its index instead of two patches and the "
        "preservation bundle no longer applies its diff to the index alone, which drops five "
        "labels; integration-preservation:list-work-diff, changed-lines and is-in-place prove that "
        "a saved diff holds every change and that every change is back, and "
        "integration-preservation:top-folder names the folder in which a diff is applied, so the "
        "table and the pinned digest of emitted labels change"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.verify_command_module": (
        "publication-gate-syntax is emitted from project_policy/verify_command.py instead of "
        "pipeline/publication_gate.py, because policy readiness now uses the same check; no "
        "label is added, removed or decided differently, and the digest covers the module path"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.gate_execution_module": (
        "publication-gate is emitted from pipeline/gate_execution.py instead of "
        "pipeline/publication_gate.py, because running the gate command moved into a module of its "
        "own; no label is added, removed or decided differently, and the digest covers the module "
        "path"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.plumbing_only_commits": (
        "user requirement: Ralph Workflow commits strictly via Git plumbing and must never "
        "run repository commit hooks; retired git-hook-*, git-hooks-path, git-commit, and "
        "git-split-commit labels, refreshing the pinned label-inventory digest"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.split_commit": (
        "Refresh the inventory for git-split-commit and the second git-hooks-path call site. "
        "Every nonzero split Git command is a failure, with the existing hook-path probe "
        "keeping its registered exit-code treatment."
    ),
    "test_every_emitted_label_has_an_exit_code_decision.land_fast_forward_check": (
        "the integration ladder's landing now asks git-is-ancestor whether the new tip descends "
        "from the target before it moves the target; the label is already reviewed (rc=1 is "
        "git's answer that it does not), so only the pinned per-file digest changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.absorbed_local_copies": (
        "user requirement: agents always work on the newest code; catch-up absorbs uncommitted "
        "copies that already match the incoming commit instead of staying behind forever, and "
        "its new probes add reviewed labels, so the label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.catchup_never_writes_files": (
        "catch-up no longer checks files out or deletes them to pass over matching copies; its "
        "per-file probes and checkouts are replaced by a fixed number of listings and one index "
        "update under catchup-{step}, so the retired labels leave the reviewed inventory"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.ignored_files_are_saved": (
        "before an update, Ralph asks git under ignored-files:{step} which ignored local files it "
        "would replace, so the label-site digest is refreshed; any non-zero exit there means that "
        "git gave no answer, and the update waits; catchup-set-index now also reports why it failed; "
        "ignored-files:try-update is a trial run of the update, and 128 there is git's refusal"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.interrupted_resolution": (
        "user requirement: an interrupted rebase or merge resolution whose finished edits "
        "are unstaged must go back to the resolver instead of being set aside; the new "
        "mechanical_finish.py probes add reviewed labels, so the label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.auto_merged_paths": (
        "user requirement: a rebase resolver may repair files both sides changed that git "
        "merged cleanly but wrongly; the new conflict_resolution/auto_merged_paths.py probes "
        "add reviewed labels, so the label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.git_hooks_path": (
        "user requirement: a commit hook rejection routes back to development; the new "
        "git-hooks-path probe in git/operations.py tells a hook rejection from a git error, "
        "so the reviewed label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.held_back_files": (
        "user requirement: changed agent files must not keep a run's work off the target branch; "
        "the new git/held_back_files.py calls add reviewed labels whose failures are real errors, "
        "so the reviewed label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.capture_output_tracked": (
        "the reviewed process-label inventory now includes the git ls-files that lists the tracked "
        "files in a capture output folder; its only answer is rc=0 and a failure is a real error, "
        "so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.write_leftovers": (
        "the reviewed process-label inventory now includes the listing of staging files that a "
        "kill left behind (git ls-files); its only answer is rc=0 and a failure is a real error, "
        "so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_review": (
        "the status bar now names the review of the policy (phase_label and outer_label), which "
        "the label search also finds; they name no process, so only the pinned digest changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.worktree_snapshot": (
        "every snapshot of the worktree now refreshes the index first (worktree-snapshot:refresh) "
        "and the set-aside step names its label in full (git-rebase:set-aside-save); both are real "
        "errors on any nonzero exit, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.last_cycle": (
        "planning now lists the commits since the last analysis; the new label's rc=128 is git's "
        "answer that the analysed commit no longer exists, so its row and the reviewed label-site "
        "digest are added"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.dirty_landing": (
        "user requirement: committed commits land while the worktree is dirty; the new "
        "pipeline/_dirty_landing.py probes reuse the reviewed git-transition-status and "
        "git-symbolic-ref-head labels, so the reviewed label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.publication_gate_syntax": (
        "the reviewed process-label inventory now includes the publication gate's sh -n "
        "syntax check, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.detached_head_branch_tip": (
        "the reviewed process-label inventory now includes the detached-HEAD branch-tip "
        "probe, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.shared_config_guard": (
        "the reviewed process-label inventory now includes the shared git config guard's "
        "restore label, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.publication_gate": (
        "the reviewed process-label inventory now includes the publication gate's command "
        "label and its tree probe, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_round_guard_downgrade_diff": (
        "the reviewed process-label inventory now includes the policy round landing's diff of "
        "the policy corpus against HEAD, a git diff without --exit-code whose only answer is "
        "rc=0, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_publication": (
        "the already reviewed policy-round:guard-downgrade-diff call moved from round_landing.py "
        "to publication.py, which rounds and the final policy commit now share, and "
        "policy-round:changed-from-head (diff --name-only HEAD; rc=128 is git's answer for an "
        "unreadable HEAD) and policy-round:untracked (ls-files; a failure is a real error) list "
        "the files whose content differs from the last commit; policy-round:latest (stash list; "
        "a failure is a real error) tells whether a failed stash push already moved the work"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_round_drop_restored": (
        "the reviewed process-label inventory now includes the policy round landing's stash "
        "drop after a conflicted restore is resolved in place; a failure is a real error, so "
        "the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_churn_diff": (
        "the reviewed process-label inventory now includes commit review's policy-churn diff, "
        "a git diff of the policy corpus without --exit-code whose only answer is rc=0, so the "
        "pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.planning_residue_is_ancestor": (
        "the reviewed process-label inventory now includes the planning-residue cleanup's "
        "ancestry probe, which tells Ralph's own fast-forward of HEAD apart from an "
        "unexplained HEAD move (rc=1 is git's 'not an ancestor' answer and rc=128 an "
        "unknown revision, both decisions rather than failures), so the pinned digest changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.agent_commit_fold": (
        "the reviewed process-label inventory now includes commit review's fold of commits made "
        "outside Ralph Workflow: a remote listing, a rev-list of unpublished commits and a HEAD "
        "reflog read (rc=128 is git's answer that HEAD does not exist yet) and the soft reset "
        "whose failure is a real error, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.agent_commit_fold_before_integration": (
        "the reviewed process-label inventory now includes the fold's record of where the agents' "
        "work starts: a rev-parse --quiet of refs that may not exist (rc=1, or rc=128 outside a "
        "repository), an ancestry probe (rc=1 is git's 'not an ancestor'), git var of the "
        "checkout's own identity (rc=128 when none is configured), a listing of the kept originals "
        "and update-ref calls whose failure is a real error, so the pinned digest of emitted "
        "labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_churn_base": (
        "the reviewed process-label inventory now includes commit review's read of a policy "
        "file at the proposal base, which counts its gate-lane review entries; rc=128 is git's "
        "answer that the path does not exist there, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.landed_revert_review": (
        "the reviewed process-label inventory now includes commit review's landed-revert "
        "check: a first-parent git log of recent mainline commits and a reflog read of the "
        "worktree's own commits (rc=128 is git's answer that the revision does not exist), "
        "and a cat-file batch-check whose only answer is rc=0, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.rollback_baseline_rev_parse": (
        "the reviewed process-label inventory now includes the rollback baseline refresh's "
        "rev-parse --verify --quiet of HEAD and the baseline's parent; rc=1 is git's answer "
        "that the revision does not exist, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_round_set_aside": (
        "the reviewed process-label inventory now includes the policy round landing's "
        "stash push and pop, which set development work aside while a remediation round "
        "lands; a failure of either is a real error, so the pinned digest of emitted labels "
        "changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.early_size_notice": (
        "the reviewed process-label inventory now includes the git status that looks for files "
        "over the size limit when development declares completion; a failure is a real error, "
        "so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.rebase_set_aside": (
        "the reviewed process-label inventory now names each git step that sets uncommitted "
        "changes aside for a rebase continuation; a failure of any of them is a real error, so "
        "the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.policy_resume_read_head": (
        "the reviewed process-label inventory now includes the ls-tree and show that read the "
        "committed policy when a run resumes; both only name what HEAD holds, so any failure is "
        "a real error and the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.own_set_aside": (
        "the policy round's stash commands moved to development_set_aside.py, which now confirms "
        "that the work is back; only merge-check answers with rc=1 (the work conflicts with what "
        "landed), and its caller handles that, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.keep_restored": (
        "restored_work.py keeps the commit of resolved development work under a ref; update-ref "
        "has no harmless failure, so the pinned digest of emitted labels changes"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.lint_bypass_diff": (
        "the reviewed process-label inventory now includes commit review's lint-bypass diff, "
        "a git diff without --exit-code whose only answer is rc=0, so the pinned digest of "
        "emitted labels changes"
    ),
    "_git_probe_answer_codes skips modules that never name run_git before parsing": (
        "the scan only records run_git calls, and a module whose source does not contain run_git cannot hold one, so skipping it before ast.parse yields the same answer-code table while cutting about 3 s of collection"
    ),
    "test_every_emitted_label_has_an_exit_code_decision": (
        "the reviewed inventory drops hooks-config together with ralph.git.wrapper, which nothing "
        "used; before that, "
        "the reviewed inventory gains git-capture-state, whose rc=128 is the answer of a folder "
        "without git; before that, "
        "the reviewed inventory gains git-ignored-folder, whose rc=1 is an answer, and "
        "git-file-list; before that, "
        "the reviewed inventory gains mcp:claude-version; before that, "
        "the reviewed inventory gains recovery:recorded-branch, a for-each-ref that exits 0 "
        "whether or not the branch exists; before that, "
        "the reviewed inventory gains the lookup of the commits of resolved conflicts; before that, "
        "the reviewed inventory gains the three labels for a conflict file that a resolver "
        "deleted; before that, "
        "the reviewed inventory gains recovery:feature-tip-exists, a cat-file -e probe whose "
        "rc=1 means the recorded feature tip is absent and is therefore an expected answer; "
        "prior notes still cover the integration-preservation reapply labels and the retired "
        "recovery:recorded-identity-status and hardening:porcelain-z probes"
    ),
    "test_every_git_probe_label_covers_the_answer_exit_codes_of_its_commands": (
        "the new cell derives every git probe label and the command it runs from the "
        "package source, classifies the exit codes git uses as answers for that command "
        "and requires the expected-exit table to cover them, so a benign git answer is "
        "never logged as a process failure"
    ),
    "test_unexpected_exit_code_stays_a_warning": (
        "the exit codes git uses as answers for a probe are excluded from the loud check "
        "of that probe, because a widened answer set turns those codes into expected "
        "answers instead of process failures"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.tracked_input_of_a_false_alarm": (
        "policy-review:input asks ls-tree whether the input of a false alarm is a file of the "
        "reviewed commit, so the label-site digest is refreshed; a non-zero exit is a real error "
        "and counts as no proof, so the finding starts no round"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.subfolder_project": (
        "git-subfolder-project asks whether a repository has a commit and whether the repository "
        "around it tracks files of that folder; a non-zero exit is a real error and refuses "
        "nothing, so the label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.state_before_agent": (
        "git-state-before-agent replaces git-stray-tracked, git-revert-stray, "
        "git-revert-unrequested-paths and git-worktree-dirty-paths, and git-kept-versions is new; "
        "no exit code of the two is an answer, so the label-site digest is refreshed"
    ),
    "registered_label.git-stray-tracked": (
        "the call is gone with restore_one_unrequested_path, so its label left both lists"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.capture_state_has_two_users": (
        "the call labelled git-capture-state moves unchanged into pictured_project.py, because the "
        "record of the pictured version needs it too, so the label-site digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.last_resort_cleans_nothing": (
        "the last resort no longer runs git clean, which deleted files that were not committed "
        "yet, so the label of that call leaves the inventory and the digest is refreshed"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.reclaim_clears_in_one_step": (
        "a reclaimed checkout is cleared by one git read-tree that refuses changed files, so the "
        "label of the replaced reset leaves the inventory; reclaim-try asks first whether it would "
        "refuse, without changing anything; reclaim-compare-with-head reads HEAD "
        "into the index, and any non-zero exit there means that git could not finish"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.the_last_fallback_is_read_back": (
        "integration-ladder:read-patch lists the files in the patch that the last fallback wrote; a "
        "non-zero exit means that it cannot be read, and then it does not count as a copy"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.edits_git_does_not_show": (
        "integration-preservation:list-committed reads the committed ids of files whose edits git "
        "does not show; a non-zero exit is a real error, and then nothing is reset"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.changes_are_compared_by_content": (
        "integration-preservation:list-content labels diff-index and ls-files now, and file-mode, "
        "hash-files, hash-link and submodule-commit compare files with the saved diff; a non-zero "
        "exit of any of them is a real error, and then the changes do not count as saved or back"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.half_started_rebase": (
        "half-rebase:tip, half-rebase:undo and half-rebase:quit are the calls that undo a rebase "
        "git was killed in while it began, and git-kept-versions are the calls that keep the "
        "replaced files; every non-zero exit there is a real error, and then nothing is undone; "
        "half-rebase:tip answers 128 when HEAD has no commit, and its caller reports that itself"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.unapplied_pick": (
        "unapplied-pick:merge-tree and left-out:merge-tree answer 1 when a commit conflicts, and "
        "landing-lacks:stop, landing-lacks:readable and backup-ref-release:commit answer 128 when there is no such commit; "
        "landing-lacks:moves and finished-rebase:moves answer 128 when git cannot read the branch, and their callers handle that; "
        "every other non-zero exit of the unapplied-pick, left-out, finished-rebase, landing-lacks "
        "and backup-ref-release calls is a real error, and then nothing lands or is deleted"
    ),
    "test_every_emitted_label_has_an_exit_code_decision.commits_of_project_checks": (
        "Two read-only git log calls are new: one names the commit that a project check ran on, the "
        "other finds the trees of the commits that passed in any worktree. Both have a row for rc=128."
    ),
}

_NON_BENIGN_LABEL_INVENTORY_DIGEST = (
    "20ee605e94c8bc17cb2868f41faa3011040ce2c4c05845e4fc1573674894fc95"
)
_NON_BENIGN_LABEL_INVENTORY_REVIEW = (
    "The reviewed inventory adds publication-gate-commit (log of the commit a project check ran on; "
    "rc=128 is git's answer that there is no such commit, and the text then names only the tree) and "
    "gate-pass-trees (log of the commits with a noted pass; rc=128 is git's answer that one cannot be "
    "read, and then no pass counts as known). "
    "The reviewed inventory adds git-no-longer-ignored (status, ls-files and diff-files before and "
    "after an update; a failure means that git did not say which files it ignored, so the update "
    "waits or no new file is committed) and a second auto-integrate:stale-resolution-status "
    "(diff-tree of a saved snapshot; a failure is read as user work, which is then kept). "
    "The reviewed inventory adds git-state-before-agent, which records index and files before a "
    "conflict agent and puts them back; every non-zero exit is an error. It replaces the four labels "
    "of the former check for unrequested paths. "
    "The reviewed inventory adds publication-gate in fan_out.py (the check after parallel workers runs the same project command as the gate, so every failure stays loud). "
    "The reviewed inventory adds git-subfolder-project (rev-list and ls-files before a start; a "
    "failure is a real error, and the start is then not refused). "
    "The reviewed inventory adds own-skill-commit (rev-parse and diff-tree of the commit "
    "that Ralph Workflow has just made; that commit exists, so a failure is a real error, and the "
    "project check then runs). "
    "The reviewed inventory drops hooks-config, whose only caller, ralph.git.wrapper, was unused. "
    "The reviewed inventory adds git-capture-state (status before and after the pictures of a "
    "capture; rc=128 is the answer of a folder without git, and the whole set is then taken again). "
    "The reviewed inventory adds git-ignored-folder (check-ignore of a folder; rc=1 is git's answer "
    "that the folder is not ignored) and git-file-list (ls-files of the files that git does not "
    "ignore; a failure is a real error, and the caller walks the folders instead). "
    "The reviewed inventory adds mcp:claude-version (claude --version before the caller plugin is "
    "used; a nonzero exit means that the version is unknown, and Claude starts without it). "
    "The reviewed inventory adds policy-review:input (ls-tree of one path in the reviewed commit; "
    "a failure is a real error), git-resolved-conflict-commits (log of HEAD or of one commit, for "
    "the notice about resolved conflicts; rc=128 is git's answer that there is no such commit, and the code warns itself). "
    "It adds git-conflict-project-files (ls-files when a conflict begins; a "
    "failure is a real error) and git-deleted-conflict-version (cat-file of a side whose file a "
    "resolver deleted; rc=128 is git's answer that it has no such version, which the notice "
    "names). It drops the two report labels of the explore index profiler, which "
    "never named a process, and adds git-hides-new-files (config --default normal --get of status.showUntrackedFiles; "
    "git answers a missing setting with the default and rc=0, so the rc=1 row only follows the rule for every config --get), rg-mcp-search (ripgrep for grep_files; rc=1 is the answer that nothing matches and rc=2 that it rejects the pattern or cannot read a file, which the result names), "
    "python-mcp-search (the search worker used without ripgrep; a failure is a real error), "
    "git-ls-remote-target-{remote} (ls-remote of the target "
    "branch before a catch-up fetch; a non-zero exit means the remote is unreachable, a real "
    "error), commit-review:lint-bypass-file (show of a changed file in the base or proposed "
    "tree; rc=128 is git's answer that the file does not exist there), "
    "git-approved-base-is-ancestor (merge-base --is-ancestor of the approved base and the "
    "current HEAD; rc=1 is git's answer that the branch no longer contains the approved base, "
    "and the commit is then refused), "
    "cursor-login:keychain-read (security find-generic-password "
    "of a Cursor login token; rc=44 is the keychain's answer that no such item exists), "
    "integration-preservation:list-content (ls-files of the "
    "tracked and unignored paths a preservation bundle archives; a failure is a real error), "
    "integration-preservation:changed-lines and integration-preservation:list-work-diff (diff "
    "--numstat and apply --numstat, whose answers must agree before anything is reset; a failure "
    "of either is a real error), integration-preservation:is-in-place (apply --check --reverse; "
    "rc=1 is git's answer that a change is not in the files), "
    "integration-preservation:reapply-work-diff (apply; rc=1 is git's answer that the diff does not "
    "fit as a whole, as when some files are already back), "
    "integration-preservation:top-folder (rev-parse --show-toplevel; rc=128 is git's answer that "
    "there is no repository), "
    "ignored-files:{step} (rev-parse, diff-index, log and ls-files; every non-zero exit means that git gave no answer, "
    "so the update waits), "
    "ignored-files:try-update (read-tree -n -m -u; rc=128 is git's answer that the update would "
    "overwrite something), "
    "catchup-{step} (diff-tree, diff, ls-files, hash-object, config --default and update-index "
    "while deciding whether uncommitted copies already match the incoming versions; a failure of "
    "any of them means git gave no answer, so the catch-up is put off), "
    "integration-resolution-rebase-head, "
    "integration-resolution-merge-head and integration-resolution-merge-base "
    "(rev-parse --verify --quiet of REBASE_HEAD or MERGE_HEAD and merge-base while "
    "checking an interrupted resolution for unstaged edits; rc=1 is git's answer that the "
    "ref or common ancestor does not exist), integration-resolution-replayed-paths, "
    "integration-resolution-merged-paths and integration-resolution-unstaged-edits (a "
    "failure is a real error), git-auto-merged-rev-parse and git-auto-merged-merge-base "
    "(rev-parse --verify --quiet and merge-base while listing the paths both sides of a "
    "replayed rebase commit changed; rc=1 is git's answer that the revision or common "
    "ancestor does not exist), git-auto-merged-diff-tree (a failure is a real error), "
    "declare-complete:changed-files (status --porcelain with a time limit of 2 seconds, for the early size notice; a failure is a real error and only means that there is no notice), "
    "worktree-snapshot:refresh (update-index -q --refresh before a snapshot; with -q a changed file is no "
    "failure, so a nonzero exit is a real error, and the snapshot after it decides), "
    "git-hooks-path (rev-parse --git-path hooks after a "
    "failed commit, to tell a commit hook rejection from a git error; rc=128 is git's "
    "answer outside a repository), publication-gate-output-tracked (ls-files --error-unmatch of the "
    "kept gate output; rc=1 is git's answer that it is not tracked and rc=128 that this is no "
    "repository), publication-gate-syntax (sh -n of the declared gate "
    "command; rc=2 is the shell's answer that the declaration is not a command), "
    "git-detached-head-branch-tip (rev-parse --verify of a "
    "candidate branch for a detached HEAD; rc=128 is git's answer when that branch does not "
    "exist), shared-config-guard:restore (git config --file on the "
    "shared config after an agent attempt broke core.bare or core.worktree; any nonzero "
    "exit stays loud), publication-gate-tree (rev-parse of the tree being "
    "published; rc=128 is git's answer for an unreadable commit) and publication-gate "
    "(the project's verify command; a nonzero exit is a red gate and stays loud), and "
    "recovery:feature-tip-exists (cat-file -e of a recorded "
    "feature tip; rc=1 is an expected answer when the tip is gone) alongside the prior "
    "replacements for git-rebase:diff, operation-snapshot:index-tree, "
    "auto-integrate:update-feature-ref, git-completion-in-place, git-append-only-attributes, "
    "git-rm-resolved, recovery:completed-rebase-*, pending-rebase:land-*, and "
    "integration-preservation:reapply-work-diff*. Retired probes recovery:recorded-identity-status "
    "and hardening:porcelain-z remain absent. pipeline/_dirty_landing.py reuses "
    "git-transition-status (status of the run worktree, also to name the files an integration waits for) and git-symbolic-ref-head (rc=1 is "
    "git's answer for a detached HEAD). held-back:{args[0]} and held-back:saved-files keep "
    "changed agent files on disk while an integration runs (diff, config --default, hash-object, "
    "mktree, update-ref, reset, ls-files, update-index, and ls-tree of the saved copy); a failure "
    "of any of them is a real error. last-cycle:commits-since-analysis lists the commits since the "
    "analysed one (rc=128 is git's answer that this commit no longer exists). git-conflict-text-versions lists the text versions of the conflicted files (git grep of their blobs; rc=1 is git's answer that no blob is on that list), git-conflict-merge-head (rev-parse --verify --quiet of MERGE_HEAD; rc=1 is git's answer that no merge is in progress, as when set-aside work is put back) and git-conflict-onto (merge-base; rc=1 is git's answer that there is no common ancestor) prepare the conflict prompt; git-conflict-mainline-commits is a real error on any nonzero exit. Real recovery and conflict-resolution operations "
    "whose nonzero exits are not answers keep the loud default. git-rebase:set-aside-{step} "
    "saves, compares, takes out and puts back uncommitted changes around a rebase continuation "
    "(stash create, diff, apply, checkout, restore); a failure of any of them is a real error. git-split-commit covers "
    "required Git commands during split recovery, so nonzero exits stay loud. "
    "recovery:recorded-branch asks for-each-ref whether the branch of a waiting landing still "
    "exists; it exits 0 either way, so a nonzero exit means that git gave no answer, and the "
    "landing is withheld."
)

_GIT_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {
        "cat-file",
        "config",
        "diff",
        "log",
        "ls-files",
        "merge-base",
        "rev-list",
        "rev-parse",
        "show",
        "show-ref",
        "symbolic-ref",
    }
)

_GIT_GLOBAL_OPTIONS_WITH_VALUE: Final[frozenset[str]] = frozenset(
    {
        "--exec-path",
        "--git-dir",
        "--namespace",
        "--work-tree",
        "-c",
    }
)

_GIT_CONFIG_MUTATIONS: Final[frozenset[str]] = frozenset(
    {
        "--add",
        "--remove-section",
        "--rename-section",
        "--replace-all",
        "--unset",
        "--unset-all",
    }
)

_GIT_ANSWER_RULES: Final[
    Mapping[str, tuple[tuple[frozenset[str], frozenset[str], frozenset[int]], ...]]
] = {
    "rev-parse": (
        (frozenset({"--verify", "--quiet"}), frozenset(), frozenset({1})),
        (frozenset({"--verify"}), frozenset({"--quiet"}), frozenset({128})),
        (frozenset(), frozenset({"--verify"}), frozenset({128})),
    ),
    "show-ref": (
        (frozenset({"--quiet"}), frozenset(), frozenset({1})),
        (frozenset(), frozenset({"--quiet"}), frozenset({128})),
    ),
    "cat-file": (
        (frozenset({"-e"}), frozenset(), frozenset({1})),
        (frozenset({"blob"}), frozenset(), frozenset({128})),
    ),
    "merge-base": ((frozenset(), frozenset(), frozenset({1})),),
    "symbolic-ref": ((frozenset({"--quiet"}), frozenset(), frozenset({1})),),
    "ls-files": ((frozenset({"--error-unmatch"}), frozenset(), frozenset({1})),),
    "show": ((frozenset(), frozenset(), frozenset({128})),),
    "config": ((frozenset(), _GIT_CONFIG_MUTATIONS, frozenset({1})),),
    "log": ((frozenset(), frozenset(), frozenset({128})),),
    "rev-list": ((frozenset({"--max-count"}), frozenset(), frozenset({128})),),
}


def _emitted_levels(label: str, returncode: int) -> list[str]:
    levels: list[str] = []
    sink_id = logger.add(
        lambda message: levels.append(str(message).strip()),
        level="DEBUG",
        format="{level}",
    )
    try:
        record = ProcessRecord(
            pid=4242,
            pgid=4242,
            command=("git", "symbolic-ref", "--quiet", "--", "HEAD"),
            cwd=None,
            started_at=datetime.now(tz=UTC),
            status=ProcessStatus.EXITED,
            returncode=returncode,
            label=label,
        )
        event = ProcessEvent(
            record=record,
            previous_status=ProcessStatus.RUNNING,
            new_status=ProcessStatus.EXITED,
            timestamp=datetime.now(tz=UTC),
        )
        loguru_event_listener(event)
    finally:
        logger.remove(sink_id)
    return levels


def _git_subcommand(argv: tuple[str, ...]) -> str | None:
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "*":
            index += 1
            continue
        if token in _GIT_GLOBAL_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token if token in _GIT_SUBCOMMANDS else None
    return None


def _mentions_revision(argv: tuple[str, ...]) -> bool:
    return any(
        token == "HEAD"
        or "^{" in token
        or (len(token) == 40 and all(character in "0123456789abcdefABCDEF" for character in token))
        for token in argv
    )


def _diff_answer_exit_codes(argv: tuple[str, ...]) -> frozenset[int]:
    flags = frozenset(argv)
    if "--check" in flags:
        return frozenset({2})
    if "--quiet" in flags:
        return frozenset({1, 128})
    if "--no-index" in flags:
        return frozenset({1})
    return frozenset({128}) if _mentions_revision(argv) else frozenset()


def _git_answer_exit_codes(argv: tuple[str, ...]) -> frozenset[int]:
    command = _git_subcommand(argv)
    if command is None:
        return frozenset()
    if command == "diff":
        return _diff_answer_exit_codes(argv)
    flags = frozenset(argv)
    for required, forbidden, codes in _GIT_ANSWER_RULES.get(command, ()):
        if required <= flags and not (forbidden & flags):
            return codes
    return frozenset()


def _probe_arguments(node: ast.expr) -> tuple[str, ...] | None:
    if not isinstance(node, ast.Tuple | ast.List):
        return None
    arguments: list[str] = []
    for element in node.elts:
        if isinstance(element, ast.Constant) and isinstance(element.value, str):
            arguments.append(element.value)
        elif isinstance(element, ast.Starred):
            arguments.append("*")
        else:
            arguments.append("{}")
    return tuple(arguments)


def _probe_label(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [
            value.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str)
            else "{}"
            for value in node.values
        ]
        return "".join(parts)
    return None


def _label_keyword(call: ast.Call) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == "label":
            return keyword.value
    return None


@cache
def _git_probe_answer_codes() -> dict[str, frozenset[int]]:
    answers: dict[str, set[int]] = {}
    for path in sorted(_PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "label=" not in source or "run_git" not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else None
            )
            if name != "run_git":
                continue
            arguments = _probe_arguments(node.args[0])
            label_node = _label_keyword(node)
            if arguments is None or label_node is None:
                continue
            codes = _git_answer_exit_codes(arguments)
            label = _probe_label(label_node)
            if not codes or label is None:
                continue
            answers.setdefault(label, set()).update(codes)
    return {label: frozenset(codes) for label, codes in answers.items()}


@cache
def _production_expected_exit_codes() -> dict[str, frozenset[int]]:
    source = _SEVERITY_TABLE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_SEVERITY_TABLE_PATH))
    table: dict[str, frozenset[int]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign | ast.Assign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(
            isinstance(target, ast.Name) and target.id == "EXPECTED_EXIT_CODES"
            for target in targets
        ):
            continue
        if not isinstance(node.value, ast.Dict):
            continue
        for key, entry in zip(node.value.keys, node.value.values, strict=True):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                continue
            codes = entry.args[0] if isinstance(entry, ast.Call) else entry
            if not isinstance(codes, ast.Set | ast.Tuple | ast.List):
                continue
            table[key.value] = frozenset(
                element.value
                for element in codes.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, int)
            )
    return table


def _pattern_matches(pattern: str, key: str) -> bool:
    if key.endswith("*"):
        prefix = key[:-1]
        head = pattern.split("{}", maxsplit=1)[0]
        return head.startswith(prefix) or prefix.startswith(head)
    expression = ".*".join(re.escape(part) for part in pattern.split("{}"))
    return re.fullmatch(expression, key) is not None


_GIT_PROBE_ANSWER_CODES: Final[Mapping[str, frozenset[int]]] = _git_probe_answer_codes()
_PRODUCTION_EXPECTED_EXIT_CODES: Final[Mapping[str, frozenset[int]]] = (
    _production_expected_exit_codes()
)


@pytest.mark.parametrize("label", _ANSWER_LABELS)
def test_expected_exit_code_is_debug_and_not_warning(label: str) -> None:
    levels = _emitted_levels(label, 1)

    assert levels == ["DEBUG"], f"label={label} rc=1 must be a quiet answer, got {levels}"


@pytest.mark.parametrize("label", _ANSWER_LABELS)
@pytest.mark.parametrize("returncode", [2, 128])
def test_unexpected_exit_code_stays_a_warning(label: str, returncode: int) -> None:
    if returncode in _GIT_PROBE_ANSWER_CODES.get(label, frozenset()):
        return
    levels = _emitted_levels(label, returncode)

    assert "WARNING" in levels, f"label={label} rc={returncode} must warn, got {levels}"
    assert "DEBUG" not in levels, f"label={label} rc={returncode} must not be quiet, got {levels}"


@pytest.mark.parametrize("label", _NEW_ANSWER_LABELS)
def test_new_expected_exit_codes_are_debug_only_for_one(label: str) -> None:
    assert _emitted_levels(label, 1) == ["DEBUG"]
    assert _emitted_levels(label, 2) == ["WARNING"]
    assert _emitted_levels(label, 128) == ["WARNING"]


def test_unregistered_label_keeps_the_loud_default() -> None:
    levels = _emitted_levels("some-unregistered-probe", 1)

    assert "WARNING" in levels, f"unknown labels must warn, got {levels}"
    assert "DEBUG" not in levels, f"unknown labels must not be quiet, got {levels}"


def test_git_rebase_continue_keeps_the_loud_default() -> None:
    levels = _emitted_levels("git-rebase:continue", 1)

    assert "WARNING" in levels, (
        "git rebase --continue exits 1 when the index still holds unresolved "
        f"conflicts, which is a real failure, so it must warn; got {levels}"
    )
    assert "DEBUG" not in levels, f"git-rebase:continue rc=1 must not be quiet, got {levels}"


def test_unlabeled_process_keeps_the_loud_default() -> None:
    levels = _emitted_levels("", 1)

    assert "WARNING" in levels, f"unlabeled processes must warn, got {levels}"
    assert "DEBUG" not in levels, f"unlabeled processes must not be quiet, got {levels}"


def test_successful_exit_emits_nothing() -> None:
    levels = _emitted_levels("integration-observation-head", 0)

    assert levels == [], f"a successful probe must stay silent, got {levels}"


@cache
def _emitted_label_patterns() -> tuple[re.Pattern[str], ...]:
    patterns: list[re.Pattern[str]] = []
    for path in sorted(_PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        for literal in _LABEL_ARGUMENT.findall(source):
            if "{" in literal:
                pieces = literal.split("{")
                head = pieces[0]
                tail = pieces[-1].split("}", 1)[-1]
                patterns.append(re.compile(f"{re.escape(head)}.*{re.escape(tail)}"))
            else:
                patterns.append(re.compile(re.escape(literal)))
    return tuple(patterns)


@cache
def _process_label_source_digest() -> str:
    entries: list[str] = []
    for path in sorted(_PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        relative = path.relative_to(_PACKAGE_DIR).as_posix()
        entries.extend(f"{relative}:{literal}" for literal in _LABEL_ARGUMENT.findall(source))
    return sha256("\n".join(sorted(entries)).encode()).hexdigest()


def test_every_emitted_label_has_an_exit_code_decision() -> None:
    assert _process_label_source_digest() == _NON_BENIGN_LABEL_INVENTORY_DIGEST, (
        _NON_BENIGN_LABEL_INVENTORY_REVIEW
    )


@pytest.mark.parametrize("label", _ANSWER_LABELS)
def test_registered_label_is_emitted_by_the_package(label: str) -> None:
    patterns = _emitted_label_patterns()

    assert any(pattern.fullmatch(label) for pattern in patterns), (
        f"label {label!r} is never passed as a process label, so the "
        "expected-exit table entry would never apply"
    )


def test_every_git_probe_label_covers_the_answer_exit_codes_of_its_commands() -> None:
    probes = _GIT_PROBE_ANSWER_CODES
    table = _PRODUCTION_EXPECTED_EXIT_CODES

    assert probes, "no git probe label was derived from the package source"

    for label, codes in sorted(probes.items()):
        if "{" in label:
            matching = [key for key in table if _pattern_matches(label, key)]
            assert matching, f"git probe pattern {label!r} has no expected-exit decision"
            assert any(codes <= table[key] for key in matching), (
                f"git probe pattern {label!r} answers with {sorted(codes)} but no row "
                f"covering it exists among {sorted(matching)}"
            )
            continue
        assert label in table, f"git probe label {label!r} has no expected-exit decision"
        assert codes <= table[label], (
            f"git probe label {label!r} answers with {sorted(codes)} but the expected-exit "
            f"table allows {sorted(table[label])}"
        )


@pytest.mark.parametrize("label", sorted(_GIT_PROBE_ANSWER_CODES))
def test_a_git_probe_answer_exit_code_is_quiet(label: str) -> None:
    if "{" in label:
        pytest.skip("a formatted label has no single concrete instance to probe")
    for code in sorted(_GIT_PROBE_ANSWER_CODES[label]):
        levels = _emitted_levels(label, code)
        assert levels == ["DEBUG"], (
            f"label={label} rc={code} is git's answer and must be quiet, got {levels}"
        )
