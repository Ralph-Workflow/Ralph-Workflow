from __future__ import annotations

import errno
import fcntl
import json
import os
from typing import TYPE_CHECKING
from unittest.mock import call, patch

import pytest

from ralph.skills._capability_entry import CapabilityEntry
from ralph.skills._capability_status import CapabilityStatus
from ralph.skills._recheck_policy import RecheckPolicy
from ralph.skills.manager import SkillManager

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_check_baseline_health_names_no_problem_after_a_clean_setup": (
        "the check returns the named problems instead of a status map"
    ),
    "test_check_baseline_health_checks_again_on_version_mismatch": (
        "a new version alone was reported as a fault without testing anything; it is checked again"
    ),
}


def test_ensure_baseline_capabilities_marks_skills_needs_repair_on_failure(
    tmp_path: Path,
) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None),
        patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=True),
        patch("ralph.skills.manager._visit_url_is_available", return_value=True),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.NEEDS_REPAIR),
            ["skills-materialize-failed"],
        )
        result, _failures = manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    assert result.skills.status == CapabilityStatus.NEEDS_REPAIR


def test_check_baseline_health_names_no_problem_after_a_clean_setup(tmp_path: Path) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None),
        patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=True),
        patch("ralph.skills.manager._visit_url_is_available", return_value=True),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY),
            [],
        )
        manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    assert manager.check_baseline_health() == []


def test_ensure_baseline_stamps_web_search_degraded_when_ddgs_unavailable(
    tmp_path: Path,
) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None),
        patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=False),
        patch("ralph.skills.manager._visit_url_is_available", return_value=True),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY),
            [],
        )
        result, _failures = manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    assert result.web_search.status == CapabilityStatus.INSTALLED_DEGRADED
    assert result.web_search.last_check_fail_iso != ""


def test_ensure_baseline_stamps_visit_url_needs_repair_when_extraction_unavailable(
    tmp_path: Path,
) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None),
        patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=True),
        patch("ralph.skills.manager._visit_url_is_available", return_value=False),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY),
            [],
        )
        result, _failures = manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    assert result.visit_url.status == CapabilityStatus.NEEDS_REPAIR
    assert result.visit_url.last_check_fail_iso != ""


def test_get_docs_mcp_available_cache_hit_returns_healthy(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    manager = SkillManager(state_path=state_path)
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch(
            "ralph.skills.manager._find_configured_docs_mcp_url",
            return_value="http://localhost:6280/mcp",
        ),
        patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=True),
        patch("ralph.skills.manager._visit_url_is_available", return_value=True),
        patch("ralph.skills.manager.probe_docs_mcp", return_value=True),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY),
            [],
        )
        manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    cached_manager = SkillManager(
        state_path=state_path,
        policy=RecheckPolicy(healthy_recheck_hours=10_000),
    )
    with patch(
        "ralph.skills.manager.probe_docs_mcp",
        side_effect=AssertionError("cache hit should not probe"),
    ):
        assert cached_manager.get_docs_mcp_available(workspace_root=tmp_path) is True


def test_get_docs_mcp_available_probe_hit_saves_healthy(tmp_path: Path) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch(
            "ralph.skills.manager._find_configured_docs_mcp_url",
            return_value="http://localhost:6280/mcp",
        ),
        patch("ralph.skills.manager.probe_docs_mcp", return_value=True),
    ):
        assert manager.get_docs_mcp_available(workspace_root=tmp_path) is True


def test_get_docs_mcp_available_no_url_saves_not_installed(tmp_path: Path) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None):
        assert manager.get_docs_mcp_available(workspace_root=tmp_path) is False


def test_check_baseline_health_checks_again_on_version_mismatch(
    tmp_path: Path,
) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch("ralph.skills.manager.install_baseline_skills") as mock_install,
        patch("ralph.skills.manager._find_configured_docs_mcp_url", return_value=None),
        patch("ralph.skills.manager._get_ralph_version", return_value="0.9.0"),
        patch("ralph.skills.manager._web_search_is_available", return_value=True),
        patch("ralph.skills.manager._visit_url_is_available", return_value=True),
    ):
        mock_install.return_value = (
            CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY),
            [],
        )
        manager.ensure_baseline_capabilities(workspace_root=tmp_path)

    with patch("ralph.skills.manager._get_ralph_version", return_value="1.0.0"):
        assert manager.check_baseline_health() == []

    saved = manager._load_state()
    assert saved.web_search.status == CapabilityStatus.INSTALLED_HEALTHY
    assert saved.web_search.ralph_version == "1.0.0"
    assert saved.visit_url.status == CapabilityStatus.INSTALLED_HEALTHY
    assert saved.visit_url.ralph_version == "1.0.0"


def test_check_skills_for_updates_marks_state_only_on_update(tmp_path: Path) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with (
        patch(
            "ralph.skills.manager.check_skills_update_available",
            return_value=True,
        ) as mock_check,
        patch("ralph.skills.manager.install_baseline_skills") as mock_reinstall,
    ):
        assert manager.check_skills_for_updates() is True
        mock_check.assert_called_once()
        mock_reinstall.assert_not_called()

    saved_state = manager._load_state()
    assert saved_state.skills.update_available is True
    assert saved_state.skills.last_check_ok_iso != ""


def test_check_skills_for_updates_saves_healthy_state_when_no_update_available(
    tmp_path: Path,
) -> None:
    manager = SkillManager(state_path=tmp_path / "state.json")
    with patch(
        "ralph.skills.manager.check_skills_update_available",
        return_value=False,
    ):
        result = manager.check_skills_for_updates()

    assert result is False
    saved = manager._load_state()
    assert saved.skills.status == CapabilityStatus.INSTALLED_HEALTHY
    assert saved.skills.last_check_ok_iso != ""
    assert saved.skills.update_available is False


def _recorded_without_docs_server(folder: Path) -> Path:
    folder.mkdir()
    state_file = folder / "state.json"
    SkillManager(state_path=state_file).get_docs_mcp_available(workspace_root=folder)
    return state_file


@pytest.fixture
def read_only_state(tmp_path: Path) -> Iterator[Path]:
    state_file = _recorded_without_docs_server(tmp_path / "config")
    for leftover in state_file.parent.glob(".*"):
        leftover.unlink()
    state_file.parent.chmod(0o555)
    yield state_file
    state_file.parent.chmod(0o755)


def test_an_unchanged_docs_state_needs_no_writable_folder(
    read_only_state: Path, tmp_path: Path
) -> None:
    recorded = read_only_state.read_text(encoding="utf-8")

    manager = SkillManager(state_path=read_only_state)

    assert manager.get_docs_mcp_available(workspace_root=tmp_path) is False
    assert read_only_state.read_text(encoding="utf-8") == recorded


def test_an_unchanged_skills_state_needs_no_writable_folder(
    read_only_state: Path,
) -> None:
    folder = read_only_state.parent
    manager = SkillManager(state_path=read_only_state)
    with (
        patch(
            "ralph.skills.manager.check_skills_update_available", return_value=True
        ) as mock_check,
        patch("ralph.skills.manager.datetime") as clock,
    ):
        clock.now.return_value.isoformat.return_value = "2020-01-01T00:00:00+00:00"
        folder.chmod(0o755)
        manager.check_skills_for_updates()
        for leftover in folder.glob(".*"):
            leftover.unlink()
        folder.chmod(0o555)

        assert manager.check_skills_for_updates() is True

    assert mock_check.call_args_list == [call(), call()]


def test_a_filesystem_without_locks_still_records_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def without_locks(_descriptor: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", without_locks)
    state_file = _recorded_without_docs_server(tmp_path / "config")

    assert json.loads(state_file.read_text(encoding="utf-8"))["docs_mcp"]["status"] == (
        "not_installed"
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write in any folder")
def test_a_state_that_cannot_be_saved_is_still_reported(
    read_only_state: Path, tmp_path: Path
) -> None:
    with (
        patch("ralph.skills.manager.check_skills_update_available", return_value=True),
        pytest.raises(PermissionError) as refused,
    ):
        SkillManager(state_path=read_only_state).check_skills_for_updates()

    assert not str(refused.value.filename).endswith(".lock")
