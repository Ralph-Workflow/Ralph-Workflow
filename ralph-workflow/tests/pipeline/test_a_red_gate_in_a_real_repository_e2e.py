from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path

import pytest
from git import Repo

from ralph.git.commit_tree_mismatch_error import CommitTreeMismatchError
from ralph.git.operations import create_commit, get_head_sha, stage_all
from ralph.git.proposal_seal import seal_pending
from ralph.pipeline.gate_output import GATE_OUTPUT_PATH
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.memory import MemoryWorkspace

pytestmark = pytest.mark.subprocess_e2e

_FAILED = "❌ Style: Ruby failed in 26.42s\ntest_error (suite.Case) ... ok\n"


def _check(root: Path, output: str, *, tree: str, exit_code: int = 1) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8")
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_args: PublicationGateRun(exit_code=exit_code, output=output),
        tree_of=lambda _root, _commit: tree,
    )
    assert result is not None
    return result


RALPH_TEST_CHANGE_REASONS = {
    "test_the_kept_output_never_enters_a_commit_of_a_project_that_tracks_agent_files": (
        "user requirement: changes under .agent/ never enter a project's commit, tracked or not; "
        "stage_all used to stage them, so the two checks that pinned it now require that the "
        "tracked file keeps the content of HEAD"
    ),
}


def test_the_kept_output_never_enters_a_commit_of_a_project_that_tracks_agent_files(
    tmp_git_repo: Path,
) -> None:
    with Repo(tmp_git_repo) as repo:
        repo.git.config("core.excludesFile", os.devnull)
        (Path(repo.git_dir) / "info" / "exclude").write_text("", encoding="utf-8")
        (tmp_git_repo / ".agent").mkdir(exist_ok=True)
        (tmp_git_repo / ".agent" / "notes.md").write_text("ours\n", encoding="utf-8")
        repo.git.add("--force", ".agent/notes.md")
        repo.index.commit("track an agent file, ignore nothing")
        (tmp_git_repo / ".agent" / "notes.md").write_text("ours, edited\n", encoding="utf-8")

        _check(tmp_git_repo, _FAILED, tree="a" * 40)

        assert (tmp_git_repo / GATE_OUTPUT_PATH).is_file()
        sealed = seal_pending(tmp_git_repo, "run", 1)
        assert "publication_gate/" not in repo.git.ls_tree("-r", "--name-only", sealed.tree_sha)
        stage_all(tmp_git_repo)
        staged = repo.git.diff("--cached", "--name-only")
        assert ".agent" not in staged
        assert "publication_gate/" not in staged
        assert repo.git.show("HEAD:.agent/notes.md") == "ours"


def test_an_output_file_that_git_already_tracks_is_not_written(tmp_git_repo: Path) -> None:
    with Repo(tmp_git_repo) as repo:
        log = tmp_git_repo / GATE_OUTPUT_PATH
        log.parent.mkdir(parents=True)
        log.write_text("committed once\n", encoding="utf-8")
        repo.git.add("--force", GATE_OUTPUT_PATH)

        result = _check(tmp_git_repo, _FAILED, tree="a" * 40)

    assert result.output_file == ""
    assert log.read_text(encoding="utf-8") == "committed once\n"


def test_a_reviewed_commit_never_holds_the_output_even_when_it_was_force_added(
    tmp_git_repo: Path,
) -> None:
    _check(tmp_git_repo, _FAILED, tree="a" * 40)
    with Repo(tmp_git_repo) as repo:
        repo.git.add("--force", ".agent/")
        assert GATE_OUTPUT_PATH in repo.git.diff("--cached", "--name-only")

        sealed = seal_pending(tmp_git_repo, "run", 1)
        stage_all(tmp_git_repo)
        with suppress(CommitTreeMismatchError):
            create_commit(
                str(tmp_git_repo),
                "feat: work",
                expected_head=get_head_sha(tmp_git_repo),
                expected_tree_sha=sealed.tree_sha,
            )

        assert ".agent" not in repo.git.ls_tree("-r", "--name-only", sealed.tree_sha)
        assert ".agent" not in repo.git.ls_tree("-r", "--name-only", "HEAD")


def _planning_prompt(root: Path) -> str:
    workspace = MemoryWorkspace(root=str(root))
    workspace.write("PROMPT.md", "Build the next feature.")
    bundle = cached_default_policy_bundle()
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            "planning",
            workspace,
            bundle.pipeline,
            SessionCapabilities.defaults_for_drain(SessionDrain.PLANNING),
            root,
        ),
        PromptPhaseOptions(
            artifacts_policy=bundle.artifacts, previous_phase="development_final_commit"
        ),
    )
    return workspace.read(path)


def test_the_planning_prompt_of_the_next_cycle_carries_the_notice(tmp_git_repo: Path) -> None:
    with Repo(tmp_git_repo) as repo:
        head_tree = repo.head.commit.tree.hexsha
    assert "VERIFY COMMAND IS RED" not in _planning_prompt(tmp_git_repo)

    _check(tmp_git_repo, "3 passed\n", exit_code=0, tree="c" * 40)
    _check(tmp_git_repo, _FAILED, tree=head_tree)

    prompt = _planning_prompt(tmp_git_repo)
    assert "THE VERIFY COMMAND IS RED" in prompt
    assert "Style: Ruby" in prompt
    assert "... ok" not in prompt

    (tmp_git_repo / "repair.txt").write_text("fixed\n", encoding="utf-8")
    with Repo(tmp_git_repo) as repo:
        repo.index.add(["repair.txt"])
        repaired_tree = repo.index.commit("repair").tree.hexsha
    assert "VERIFY COMMAND IS RED" not in _planning_prompt(tmp_git_repo)

    _check(tmp_git_repo, _FAILED, tree=repaired_tree)
    assert "VERIFY COMMAND IS RED" in _planning_prompt(tmp_git_repo)


def test_the_planning_prompt_drops_the_notice_once_the_gate_passed(tmp_git_repo: Path) -> None:
    with Repo(tmp_git_repo) as repo:
        head_tree = repo.head.commit.tree.hexsha
    _check(tmp_git_repo, _FAILED, tree="b" * 40)
    _check(tmp_git_repo, "3 passed\n", exit_code=0, tree=head_tree)

    assert "VERIFY COMMAND IS RED" not in _planning_prompt(tmp_git_repo)
