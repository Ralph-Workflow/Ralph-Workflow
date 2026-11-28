from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.auto_integrate_remote_sync import settle_published_deferral
from ralph.pipeline.rebase_state import PublicationDecision, RebaseState
from tests.test_pending_merge_commit_recovery import _commit, _git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]


def _published_repo(tmp_path: Path) -> Path:
    remote = tmp_path / "origin.git"
    assert _git(tmp_path, "init", "--bare", "-b", "main", str(remote)).returncode == 0
    root = tmp_path / "repo"
    root.mkdir()
    assert _git(root, "init", "-b", "main").returncode == 0
    assert _git(root, "config", "user.name", "Test").returncode == 0
    assert _git(root, "config", "user.email", "test@example.com").returncode == 0
    _commit(root, "shared.txt", "landed\n")
    assert _git(root, "remote", "add", "origin", str(remote)).returncode == 0
    assert _git(root, "push", "-q", "origin", "main").returncode == 0
    assert _git(root, "fetch", "-q", "origin").returncode == 0
    return root


def _deferred() -> RebaseState:
    return RebaseState(
        last_target="main",
        last_reason="remote origin unreachable; recovery will retry",
    ).set_publication_decision(PublicationDecision.PUBLISH_DEFERRED_REMOTE)


def test_a_deferral_whose_commits_are_already_on_the_remote_stops_reading_as_publishing(
    tmp_path: Path,
) -> None:
    root = _published_repo(tmp_path)
    stale = _deferred()
    assert stale.operation_display_state == "publishing"

    settled = settle_published_deferral(root, stale, target="main", remote="origin")

    assert settled.last_publication_decision == PublicationDecision.PUBLICATION_TERMINAL.value
    assert settled.operation_display_state != "publishing"
    assert "unreachable" not in (settled.last_reason or "")


def test_a_deferral_with_unpublished_commits_stays_pending(tmp_path: Path) -> None:
    root = _published_repo(tmp_path)
    _commit(root, "shared.txt", "not yet pushed\n")
    stale = _deferred()

    settled = settle_published_deferral(root, stale, target="main", remote="origin")

    assert settled is stale
