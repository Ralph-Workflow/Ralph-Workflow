from __future__ import annotations

import gzip
import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.auto_integrate_record import IntegrationRecord, read_record
from ralph.pipeline.auto_integrate_recovery_record import (
    resume_pending_merge,
    resume_pending_rebase,
)
from ralph.pipeline.auto_integrate_resolve import (
    mark_pending_merge,
    resolve_and_commit_with_reason,
)
from ralph.pipeline.conflict_resolution import interrupted_round, state_before_agent
from ralph.pipeline.conflict_resolution.interrupted_round import (
    remember_round,
    settle_interrupted_round,
)
from ralph.pipeline.conflict_resolution.rebase_loop import (
    RebaseStop,
    finish_resolved_rebase_stops,
    resolve_rebase_in_progress,
)
from ralph.pipeline.conflict_resolution.state_before_agent import record_state_before_agent

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
_RECORD = "ralph-before-agent.json.gz"


def _git(root: Path, *args: str, ok: bool = True) -> str:
    done = subprocess.run(
        ("git", *_IDENTITY, *args), cwd=root, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0 or not ok, done.stderr
    return done.stdout


def _write(root: Path, text: str, *names: str) -> None:
    for name in names:
        (root / name).write_text(text, encoding="utf-8")


def _read(root: Path, *names: str) -> list[str]:
    return [(root / name).read_text(encoding="utf-8") for name in names]


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    _write(root, "base\n", "conflict", "other", "mine")
    _write(root, ".env\n", ".gitignore")
    _git(root, "add", ".gitignore", "conflict", "other", "mine")
    _git(root, "commit", "--quiet", "-m", "base")
    _git(root, "checkout", "--quiet", "-b", "work")
    _write(root, "the commit\n", "conflict")
    _git(root, "commit", "--quiet", "-am", "work")
    _git(root, "checkout", "--quiet", "-b", "target", "HEAD~1")
    _write(root, "landed\n", "conflict", "other")
    _git(root, "commit", "--quiet", "-am", "landed")
    _git(root, "checkout", "--quiet", "work")
    _write(root, "secret\n", ".env")
    (root / ".env").chmod(0o600)
    return root


@pytest.fixture
def paused(project: Path) -> Path:
    _git(project, "rebase", "target", ok=False)
    return project


@pytest.fixture
def merging(project: Path) -> Path:
    _git(project, "merge", "target", ok=False)
    return project


@pytest.fixture
def said() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING")
    yield lines
    logger.remove(sink)


def _refs(root: Path, name: str) -> list[str]:
    listed = _git(root, "for-each-ref", "--format=%(refname)", f"refs/ralph-kept/{name}")
    return listed.split()


def _kill_a_round(root: Path, *, staged: bool = True) -> None:
    before = record_state_before_agent(root)
    assert before is not None
    remember_round(root, before, {"conflict"})
    _write(root, "both\n", "conflict")
    _write(root, "stray\n", "other", "created")
    if staged:
        _git(root, "add", "--all")
        _git(root, "add", "--force", ".env")


def _assert_only_the_conflict_was_committed(root: Path, since: str) -> None:
    assert _git(root, "diff", "--name-only", since, "HEAD").split() == ["conflict"]
    assert _read(root, "conflict", "other", ".env") == ["both\n", "landed\n", "secret\n"]
    assert (root / ".env").stat().st_mode & 0o777 == 0o600
    assert _git(root, "status", "--porcelain") == ""
    assert not (root / ".git" / _RECORD).exists()
    assert _refs(root, "before-agent") == []
    kept = _refs(root, "conflict-round")[0]
    assert _git(root, "show", f"{kept}:files/other", f"{kept}:files/created") == "stray\n" * 2
    assert ".env" not in _git(root, "ls-tree", "-r", "--name-only", kept)


def _never(_root: Path, _target: str, _stop: RebaseStop | None = None) -> bool:
    raise AssertionError("no agent may start")


def _commit_merge(root: Path, _target: str) -> bool:
    mark_pending_merge(root, "target")
    record = read_record(root)
    assert record is not None
    return isinstance(resume_pending_merge(root, record), IntegrationRecord)


def _merge(root: Path, target: str) -> bool:
    return resolve_and_commit_with_reason(root, target, _never).outcome == "success"


def _rebase(root: Path, target: str) -> bool:
    return resolve_rebase_in_progress(root, target, _never)


def test_a_finished_rebase_of_a_killed_round_lands_without_its_strays(paused: Path) -> None:
    _kill_a_round(paused)

    assert finish_resolved_rebase_stops(paused, "target") is True

    _assert_only_the_conflict_was_committed(paused, "target")


@pytest.mark.parametrize("go_on", [_commit_merge, _merge])
def test_a_finished_merge_of_a_killed_round_lands_without_its_strays(
    merging: Path, go_on: Callable[[Path, str], bool]
) -> None:
    _kill_a_round(merging)

    assert go_on(merging, "target") is True

    _assert_only_the_conflict_was_committed(merging, "target")


def test_the_next_agent_starts_from_the_state_before_the_killed_round(paused: Path) -> None:
    _kill_a_round(paused, staged=False)
    seen: list[list[str]] = []

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        seen.append([*_read(root, "conflict", "other"), str((root / "created").exists())])
        return True

    assert resolve_rebase_in_progress(paused, "target", _resolve) is True

    assert seen == [["both\n", "landed\n", "False"]]
    _assert_only_the_conflict_was_committed(paused, "target")


@pytest.mark.parametrize("operation", ["paused", "merging"])
def test_what_one_round_could_not_put_back_is_not_committed_by_the_next(
    operation: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    root: Path = request.getfixturevalue(operation)
    keep = state_before_agent.keep_versions
    rounds: list[int] = []

    def _full_disk(*_given: object, **_named: object) -> str:
        raise OSError("no space left")

    def _resolve(root: Path, _target: str, _stop: RebaseStop | None = None) -> bool:
        rounds.append(len(rounds))
        _write(root, "both\n", "conflict")
        if len(rounds) == 1:
            _write(root, "stray\n", "other", "created")
            _git(root, "add", "other", "created")
        return True

    def _go_on() -> bool:
        if operation == "paused":
            return resolve_rebase_in_progress(root, "target", _resolve)
        return resolve_and_commit_with_reason(root, "target", _resolve).outcome == "success"

    monkeypatch.setattr(state_before_agent, "keep_versions", _full_disk)
    assert _go_on() is False
    assert _go_on() is False
    assert len(rounds) == 1
    assert _read(root, "other", "created") == ["stray\n", "stray\n"]
    monkeypatch.setattr(state_before_agent, "keep_versions", keep)

    if operation == "merging":
        assert _go_on() is False
        assert "stray" not in _git(root, "show", ":other") + _read(root, "other")[0]
        assert not (root / "created").exists()
        return
    assert _go_on() is True

    _assert_only_the_conflict_was_committed(root, "target")


def test_git_may_clean_up_while_the_record_waits(paused: Path) -> None:
    _write(paused, "mine, staged\n", "mine")
    _git(paused, "add", "mine")
    _write(paused, "mine, newer\n", "mine")
    before = record_state_before_agent(paused)
    assert before is not None
    remember_round(paused, before, {"conflict"})
    _write(paused, "stray\n", "mine")
    _git(paused, "add", "mine")
    _git(paused, "prune", "--expire=now")

    assert settle_interrupted_round(paused) == ""

    assert _read(paused, "mine") == ["mine, newer\n"]
    assert _git(paused, "show", ":mine") == "mine, staged\n"


def test_nothing_is_put_back_after_somebody_went_on(paused: Path) -> None:
    changes: tuple[Callable[[], object], ...] = (
        lambda: _write(paused, "2\n", ".git/rebase-merge/msgnum"),
        lambda: _write(paused, _git(paused, "rev-parse", "target"), ".git/REBASE_HEAD"),
        lambda: os.utime(paused / ".git/rebase-merge/onto", ns=(1, 1)),
        lambda: _git(paused, "rebase", "--quit"),
    )
    for change in changes:
        _kill_a_round(paused)
        change()

        assert settle_interrupted_round(paused) == ""

        assert _read(paused, "other", "created") == ["stray\n", "stray\n"]
        assert not (paused / ".git" / _RECORD).exists()
        assert _refs(paused, "") == []


def test_a_moved_head_stops_the_run_and_is_named(paused: Path, said: list[str]) -> None:
    _kill_a_round(paused)
    old = _git(paused, "rev-parse", "HEAD").strip()
    _git(paused, "update-ref", "--no-deref", "HEAD", "HEAD~1")
    new = _git(paused, "rev-parse", "HEAD").strip()

    assert _rebase(paused, "target") is False
    assert finish_resolved_rebase_stops(paused, "target") is False

    assert f"HEAD moved from {old} to {new}" in "".join(said)
    assert f"delete {paused / '.git' / _RECORD}" in "".join(said)
    assert _read(paused, "other") == ["stray\n"]
    assert _refs(paused, "before-agent") != []


@pytest.mark.parametrize(
    "content",
    [
        b"no gzip",
        gzip.compress(b"[]"),
        gzip.compress(b"{}"),
        gzip.compress(b'{"position": []}'),
        gzip.compress(json.dumps({"position": {}, "kept": "", "scope": 1}).encode()),
        gzip.compress(b"x" * 99)[:-9],
        gzip.compress(b"x" * 99)[:10] + b"\xff" * 20,
    ],
    ids=[
        "no-gzip",
        "a-list",
        "no-fields",
        "a-position-that-is-a-list",
        "a-scope-that-is-a-number",
        "cut-off",
        "damaged",
    ],
)
def test_an_unreadable_record_stops_the_run_and_is_named(merging: Path, content: bytes) -> None:
    _kill_a_round(merging)
    (merging / ".git" / _RECORD).write_bytes(content)
    record = IntegrationRecord(
        phase="integrating", target="target", pre_feature_sha="", pre_target_sha=""
    )

    merged = resolve_and_commit_with_reason(merging, "target", _never)

    assert merged.outcome == "merge_commit_pending"
    for reason in (
        merged.reason,
        resume_pending_merge(merging, record),
        resume_pending_rebase(merging, record),
    ):
        assert isinstance(reason, str)
        assert "the state before it cannot be read" in reason
        assert f"delete {merging / '.git' / _RECORD}" in reason
    assert _read(merging, "other") == ["stray\n"]


@pytest.mark.parametrize("limit", [10, None])
def test_a_round_goes_on_when_its_state_cannot_be_saved(
    paused: Path, monkeypatch: pytest.MonkeyPatch, said: list[str], limit: int | None
) -> None:
    def _full_disk(*_given: object, **_named: object) -> str:
        raise OSError("no space left")

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        assert _refs(root, "before-agent") == []
        _write(root, "both\n", "conflict")
        return True

    if limit is None:
        monkeypatch.setattr(interrupted_round, "keep_versions", _full_disk)
    else:
        monkeypatch.setattr(interrupted_round, "LARGEST_RECORD", limit)

    assert resolve_rebase_in_progress(paused, "target", _resolve) is True

    assert "the state before this round could not be saved" in "".join(said)
    assert not (paused / ".git" / _RECORD).exists()
