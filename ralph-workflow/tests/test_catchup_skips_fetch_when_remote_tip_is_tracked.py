from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ralph.pipeline import auto_integrate_sync
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_ALREADY_CURRENT,
    REFRESH_UNREACHABLE,
    refresh_target_from_remote,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_TRACKED = "a" * 40
_NEWER = "b" * 40


@dataclass
class _Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


@dataclass
class _FakeGit:
    remote_tip: str | None
    ls_remote_rc: int = 0
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def __call__(self, args: tuple[str, ...], **_kwargs: object) -> _Result:
        self.calls.append(args)
        if args[:2] == ("remote", "get-url"):
            return _Result(0, "git@example.invalid:repo.git\n")
        if args[0] == "ls-remote":
            tip = "" if self.remote_tip is None else f"{self.remote_tip}\trefs/heads/main\n"
            return _Result(self.ls_remote_rc, tip)
        if args[0] == "rev-parse":
            return _Result(0, f"{_TRACKED}\n")
        if args[0] == "fetch":
            return _Result(0)
        raise AssertionError(f"unexpected git call {args}")

    def fetched(self) -> bool:
        return any(call[0] == "fetch" for call in self.calls)


def _refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: _FakeGit) -> str:
    monkeypatch.setattr(auto_integrate_sync, "run_git", fake)
    monkeypatch.setattr(auto_integrate_sync, "branch_sha", lambda *_a, **_k: _TRACKED)
    return refresh_target_from_remote(tmp_path, "main", timeout_seconds=10.0)


def test_an_unchanged_remote_tip_is_not_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeGit(remote_tip=_TRACKED)

    assert _refresh(tmp_path, monkeypatch, fake) == REFRESH_ALREADY_CURRENT
    assert not fake.fetched()


def test_a_moved_remote_tip_is_fetched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeGit(remote_tip=_NEWER)

    _refresh(tmp_path, monkeypatch, fake)

    assert fake.fetched()


def test_an_unreachable_remote_is_reported_without_a_second_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeGit(remote_tip=None, ls_remote_rc=128)

    assert _refresh(tmp_path, monkeypatch, fake) == REFRESH_UNREACHABLE
    assert not fake.fetched()
