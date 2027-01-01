from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from git import Repo
from loguru import logger

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.git_command_queue import (
    WorktreeLeaseHolder,
    end_agent_lease,
    route_git_method,
    try_acquire_lease,
)
from ralph.pipeline import auto_integrate_catchup, runner
from ralph.pipeline.auto_integrate_catchup import catch_up_before_an_agent
from ralph.pipeline.auto_integrate_record import (
    IntegrationPhase,
    IntegrationRecord,
    record_path,
    write_record,
)
from ralph.pipeline.effects import FanOutEffect
from ralph.pipeline.state import PipelineState
from ralph.pipeline.work_units import WorkUnit
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(15)]


def _config(*, remote: bool = False) -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": remote,
                "auto_integrate_target": "main",
            }
        }
    )


def _git(root: Path, *args: str) -> str:
    with Repo(root) as repo:
        return str(route_git_method(repo, args[0].replace("-", "_"), args[1:])).strip()


@pytest.fixture
def behind(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    with Repo.init(root, initial_branch="main") as repo, repo.config_writer() as config:
        config.set_value("user", "name", "Ralph Test")
        config.set_value("user", "email", "test@ralph.internal")
    (root / "app.txt").write_text("v1\n", encoding="utf-8")
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / ".gitignore").write_text("local.env\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    feature = tmp_path / "wt"
    _git(root, "worktree", "add", "-q", "-b", "feature", str(feature))
    (root / "app.txt").write_text("v2\n", encoding="utf-8")
    (root / "new.txt").write_text("from main\n", encoding="utf-8")
    (root / "local.env").write_text("from main\n", encoding="utf-8")
    _git(root, "add", "-A", "-f")
    _git(root, "commit", "-q", "-m", "main moves ahead")
    return feature


@pytest.fixture
def messages() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="INFO", format="{message}")
    yield seen
    logger.remove(sink)


def _is_current(root: Path) -> bool:
    return _git(root, "rev-parse", "HEAD") == _git(root, "rev-parse", "main")


def test_the_branch_catches_up_once_and_says_so_in_one_line(
    behind: Path, messages: list[str]
) -> None:
    (behind / "notes.txt").write_text("draft\n", encoding="utf-8")

    catch_up_before_an_agent(_config(), behind, "execution")
    catch_up_before_an_agent(_config(), behind, "execution")

    assert _is_current(behind)
    assert (behind / "app.txt").read_text(encoding="utf-8") == "v2\n"
    assert (behind / "notes.txt").read_text(encoding="utf-8") == "draft\n"
    assert len(messages) == 1, messages
    assert "main" in messages[0]


@pytest.mark.parametrize("role", ["commit_review", "commit", "analysis", "review", None])
def test_nothing_moves_under_a_review_a_commit_or_an_analysis(
    behind: Path, role: str | None
) -> None:
    catch_up_before_an_agent(_config(), behind, role)

    assert not _is_current(behind)


@pytest.mark.parametrize("name", ["app.txt", "new.txt", "local.env"])
def test_a_local_file_that_main_also_changed_stays_as_it_is(
    behind: Path, messages: list[str], name: str
) -> None:
    (behind / name).write_text("mine\n", encoding="utf-8")

    catch_up_before_an_agent(_config(), behind, "execution")

    assert (behind / name).read_text(encoding="utf-8") == "mine\n"
    assert not _is_current(behind)
    assert messages == []
    assert not (behind / ".agent").exists()


@pytest.mark.parametrize("state", ["rebase-merge", "MERGE_HEAD"])
def test_nothing_moves_during_an_open_git_operation(behind: Path, state: str) -> None:
    with Repo(behind) as repo:
        git_dir = behind / repo.git_dir
    if state == "MERGE_HEAD":
        (git_dir / state).write_text(_git(behind, "rev-parse", "main") + "\n", encoding="utf-8")
    else:
        (git_dir / state).mkdir()

    catch_up_before_an_agent(_config(), behind, "execution")

    assert not _is_current(behind)


@pytest.mark.parametrize("phase", ["integrating", "integrated"])
def test_nothing_moves_while_an_integration_is_not_finished(
    behind: Path, phase: IntegrationPhase
) -> None:
    head = _git(behind, "rev-parse", "HEAD")
    write_record(
        behind,
        IntegrationRecord(phase=phase, target="main", pre_feature_sha=head, pre_target_sha=head),
    )

    catch_up_before_an_agent(_config(), behind, "execution")

    assert not _is_current(behind)


@pytest.mark.parametrize("content", ["{not json", '{"record_version": 99, "phase": "integrated"}'])
def test_nothing_moves_while_the_record_of_an_integration_cannot_be_read(
    behind: Path, content: str
) -> None:
    record = record_path(behind)
    record.parent.mkdir(exist_ok=True)
    record.write_text(content, encoding="utf-8")

    catch_up_before_an_agent(_config(), behind, "execution")

    assert not _is_current(behind)


def test_nothing_moves_while_the_worker_holds_the_checkout(behind: Path) -> None:
    lease = try_acquire_lease(behind, holder=WorktreeLeaseHolder(name="auto-integrate-catchup"))
    assert lease is not None
    try:
        catch_up_before_an_agent(_config(), behind, "execution")
        assert not _is_current(behind)
    finally:
        end_agent_lease(lease)


def test_the_remote_is_never_asked(behind: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def asked(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("the start of an agent asked the remote")

    monkeypatch.setattr(auto_integrate_catchup, "refresh_target_from_remote", asked)

    catch_up_before_an_agent(_config(remote=True), behind, "execution")

    assert _is_current(behind)


def test_parallel_workers_start_on_the_newest_target(
    behind: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    units = tuple(
        WorkUnit(unit_id=name, description=name, allowed_directories=[f"src/{name}"])
        for name in ("a", "b")
    )
    state = PipelineState(phase="development", work_units=units)
    started_on_newest: list[bool] = []

    def start_workers(**_kwargs: object) -> PipelineState:
        started_on_newest.append(_is_current(behind))
        return state

    monkeypatch.setattr(
        runner,
        "call_determine_effect_from_policy",
        lambda *_args, **_kwargs: FanOutEffect(
            work_units=units, max_workers=2, run_post_fanout_verification=False
        ),
    )
    monkeypatch.setattr(runner, "execute_fan_out_sync", start_workers)
    context = make_display_context()

    runner.run_pipeline_step(
        state=state,
        policy_bundle=load_policy(Path(runner.__file__).parents[1] / "policy" / "defaults"),
        workspace_scope=WorkspaceScope(behind),
        config=_config(),
        display=runner.ParallelDisplay(context),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
    )

    assert started_on_newest == [True]
