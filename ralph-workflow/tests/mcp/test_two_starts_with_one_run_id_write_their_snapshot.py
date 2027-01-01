from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from ralph.mcp.server import lifecycle


def _write(folder: Path, session_id: str) -> None:
    lifecycle.write_snapshot(
        folder, session_id=session_id, run_id="same", broker_secret_fingerprint=None
    )


def _saved_session(folder: Path) -> str:
    return json.loads((folder / "session.json").read_text(encoding="utf-8"))["session_id"]


def test_a_second_writer_between_write_and_rename_disturbs_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    really_replace = Path.replace
    seen_between: list[str] = []

    def replace(self: Path, target: Path) -> Path:
        if not seen_between:
            seen_between.append("started")
            _write(tmp_path, "second")
            seen_between.append(_saved_session(tmp_path))
        return really_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace)

    _write(tmp_path, "first")

    assert seen_between == ["started", "second"]
    assert _saved_session(tmp_path) == "first"
    assert [path.name for path in tmp_path.iterdir()] == ["session.json"]


@pytest.mark.parametrize("step", ["write", "rename"])
def test_a_failed_write_leaves_the_old_snapshot_and_no_other_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _write(tmp_path, "old")
    really_open = Path.open

    def full(self: Path, *args: object, **kwargs: object) -> object:
        mode = args[0] if args else kwargs.get("mode", "r")
        if step == "rename" or "w" not in str(mode):
            return really_open(self, *args, **kwargs)
        really_open(self, *args, **kwargs).close()
        raise OSError(errno.ENOSPC, "no space left")

    def refused(self: Path, target: Path) -> Path:
        raise OSError(errno.ENOSPC, "no space left", str(self), None, str(target))

    with monkeypatch.context() as disk:
        disk.setattr(Path, "open", full)
        disk.setattr(Path, "replace", refused)
        with pytest.raises(OSError, match="no space left"):
            _write(tmp_path, "new")

    assert _saved_session(tmp_path) == "old"
    assert [path.name for path in tmp_path.iterdir()] == ["session.json"]
