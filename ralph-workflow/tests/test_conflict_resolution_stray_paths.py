from __future__ import annotations

from ralph.pipeline.conflict_resolution.stray_paths import is_ralph_workspace_path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_stray_file_is_moved_aside_not_destroyed": (
        "a file moved aside stayed in the project and could get into a later commit; its content "
        "now survives under refs/ralph-kept/, tested with real git in "
        "test_conflict_round_keeps_only_the_resolution.py::"
        "test_a_round_commits_the_resolution_and_nothing_else, and it stays in place when it "
        "cannot be kept, see test_nothing_is_committed_when_a_stray_file_cannot_be_kept"
    ),
    "test_an_untracked_directory_does_not_discard_a_proven_resolution": (
        "restore_one_unrequested_path is gone; the same promise is tested with real git in "
        "test_conflict_round_keeps_only_the_resolution.py::test_only_a_folder_in_place_of_a_file_is_removed"
    ),
}


def test_ralphs_own_agent_directory_is_not_charged_to_the_resolver() -> None:
    assert is_ralph_workspace_path(".agent/tmp/rebase_conflict_resolution_prompt.md") is True
    assert is_ralph_workspace_path(".agent") is True
    assert is_ralph_workspace_path("src/agent_config.py") is False
    assert is_ralph_workspace_path("docs/.agentic.md") is False
