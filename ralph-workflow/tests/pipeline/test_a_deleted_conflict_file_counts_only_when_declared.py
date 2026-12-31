from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.git.conflict_stage_entries import ConflictStageEntries
from ralph.git.git_run_result import GitRunResult
from ralph.pipeline.accepted_conflict_deletions import (
    accepted_deletions_notice,
    remember_accepted_deletions,
)
from ralph.pipeline.conflict_resolution import declared_deletions, unfinished_round
from ralph.pipeline.conflict_resolution.declared_deletions import (
    DECLARATION_PATH,
    DeclaredDeletions,
    open_declaration,
)
from ralph.pipeline.conflict_resolution.deletion_entry import DeletionEntry
from ralph.pipeline.conflict_resolution.prompt import render_conflict_prompt

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_file_that_may_be_deleted_anyway_needs_no_declaration": (
        "a failed file list also opens no declaration, so the list succeeds here and only the "
        "rule under test can decide"
    ),
}
_STOP = "0123456789abcdef"
_BLOBS = {"old.py": {2: "b2", 3: "b3"}}
_FILES = frozenset({"old.py", "new.py", "gone.py"})
_ENTRY: dict[str, object] = {
    "path": "old.py",
    "version_2_is_now_in": ["new.py"],
    "version_3_is_now_in": [],
    "reason": "split up",
}


def _judge(root: Path, declaration: object) -> tuple[list[str], dict[str, str]]:
    (root / "new.py").write_text("a = 1\n", encoding="utf-8")
    path = root / DECLARATION_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    text = declaration if isinstance(declaration, str) else json.dumps(declaration)
    path.write_text(text, encoding="utf-8")
    declared = DeclaredDeletions(root=root, stop=_STOP, blobs=_BLOBS, files=_FILES)
    accepted, refused = declared.judge(("old.py", "other.py"))
    return list(accepted), refused


def test_a_complete_entry_is_accepted(tmp_path: Path) -> None:
    assert _judge(tmp_path, {"stop": _STOP, "deletions": [_ENTRY]}) == (["old.py"], {})


@pytest.mark.parametrize(
    ("declaration", "told"),
    [
        ({"stop": _STOP, "deletions": []}, "it has no entry"),
        ({"stop": "of an earlier stop", "deletions": [_ENTRY]}, "belongs to another conflict"),
        ({"deletions": [_ENTRY]}, "has no field 'stop'"),
        ({"stop": _STOP, "deletions": {}}, "is not a list"),
        ("{", "cannot be used"),
        ({"stop": _STOP, "deletions": [{**_ENTRY, "reason": " \n"}]}, "gives no reason"),
        ({"stop": _STOP, "deletions": [{"path": "old.py"}]}, "'version_2_is_now_in'"),
        ({"stop": _STOP, "deletions": [{**_ENTRY, "version_3_is_now_in": "new.py"}]}, "be lists"),
        *(
            ({"stop": _STOP, "deletions": [{**_ENTRY, "version_3_is_now_in": [name]}]}, told)
            for name, told in (
                ("gone.py", "does not exist any more"),
                ("/etc/hostname", "was no project file"),
                ("../new.py", "was no project file"),
                (DECLARATION_PATH, "was no project file"),
            )
        ),
    ],
)
def test_an_incomplete_entry_is_refused_with_its_reason(
    tmp_path: Path, declaration: object, told: str
) -> None:
    accepted, refused = _judge(tmp_path, declaration)

    assert accepted == []
    assert list(refused) == ["old.py"]
    assert told in refused["old.py"]


def test_a_missing_declaration_accepts_nothing(tmp_path: Path) -> None:
    declared = DeclaredDeletions(root=tmp_path, stop=_STOP, blobs=_BLOBS, files=_FILES)

    assert declared.judge(("old.py",)) == ({}, {"old.py": "the declaration file is gone"})


def _declare(root: Path, *paths: str) -> None:
    entries = [{**_ENTRY, "path": path} for path in paths]
    (root / DECLARATION_PATH).write_text(
        json.dumps({"stop": _STOP, "deletions": entries}), encoding="utf-8"
    )


def test_an_accepted_deletion_counts_for_the_rest_of_the_stop(tmp_path: Path) -> None:
    (tmp_path / DECLARATION_PATH).parent.mkdir(parents=True)
    paths = ("old.py", "b.py")
    for name in ("new.py", "b.py"):
        (tmp_path / name).write_text("a = 1\n", encoding="utf-8")
    declared = DeclaredDeletions(
        root=tmp_path, stop=_STOP, blobs=dict.fromkeys(paths, _BLOBS["old.py"]), files=_FILES
    )
    _declare(tmp_path, "old.py")
    assert list(declared.judge(paths)[0]) == ["old.py"]

    (tmp_path / "b.py").unlink()
    _declare(tmp_path, "b.py")
    assert list(declared.judge(paths)[0]) == ["old.py", "b.py"]
    (tmp_path / DECLARATION_PATH).unlink()
    assert list(declared.judge(paths)[0]) == ["old.py", "b.py"]

    (tmp_path / "old.py").write_text("back\n", encoding="utf-8")
    assert list(declared.judge(paths)[0]) == ["b.py"]
    (tmp_path / "old.py").unlink()
    assert declared.judge(paths)[1] == {"old.py": "the declaration file is gone"}

    (tmp_path / "new.py").unlink()
    accepted, refused = declared.judge(paths)
    assert accepted == {}
    assert "does not exist any more" in refused["b.py"]


def test_a_long_list_says_how_many_deletions_it_leaves_out(tmp_path: Path) -> None:
    blobs: dict[str, dict[int, str]] = {f"{number}.py": {} for number in range(25)}
    declared = DeclaredDeletions(root=tmp_path, stop=_STOP, blobs=blobs, files=_FILES)
    entries = {path: DeletionEntry(path=path, now_in={}, reason="gone") for path in blobs}
    remember_accepted_deletions(declared, entries, {})

    notice = accepted_deletions_notice(tmp_path)

    assert "`24.py`" in notice
    assert "`5.py`" in notice
    assert "`4.py`" not in notice
    assert "and 5 more" in notice


@pytest.mark.parametrize(
    ("sides", "decided_by_presence"), [((2, 3), {"old.py"}), ((1, 3), set[str]())]
)
def test_a_file_that_may_be_deleted_anyway_needs_no_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sides: tuple[int, ...],
    decided_by_presence: set[str],
) -> None:
    earlier = tmp_path / DECLARATION_PATH
    earlier.parent.mkdir(parents=True)
    earlier.write_text(json.dumps({"stop": _STOP, "deletions": [_ENTRY]}), encoding="utf-8")
    stages = {"old.py": {side: ("100644", f"b{side}") for side in sides}}
    monkeypatch.setattr(
        declared_deletions,
        "conflict_stage_entries",
        lambda _root, _paths: ConflictStageEntries(stages),
    )
    monkeypatch.setattr(
        declared_deletions,
        "run_git",
        lambda args, **_options: GitRunResult(tuple(args), 0, "old.py\0", ""),
    )

    opened = open_declaration(tmp_path, ("old.py",), decided_by_presence=decided_by_presence)

    assert opened is None
    assert not earlier.exists()


def _prompt(root: Path, *, refused: tuple[tuple[str, str], ...] = ()) -> str:
    path = render_conflict_prompt(
        root=root,
        target="main",
        conflicted_paths=("old.py",),
        round_index=2,
        round_cap=3,
        surviving_marker_paths=("old.py",),
        refused_deletions=refused,
    )
    assert path is not None
    return path.read_text(encoding="utf-8")


def test_the_prompt_explains_the_declaration_only_when_there_is_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stages = {"old.py": {side: ("100644", f"b{side}") for side in (2, 3)}}
    monkeypatch.setattr(
        unfinished_round, "conflict_stage_entries", lambda _r, _p: ConflictStageEntries(stages)
    )
    assert DECLARATION_PATH not in _prompt(tmp_path)

    _judge(tmp_path, {"stop": _STOP, "deletions": []})
    text = _prompt(tmp_path, refused=(("old.py", "it has no entry"),))

    assert f"list in `{DECLARATION_PATH}`" in text
    assert "`:3:old.py` (not accepted: it has no entry)" in text
    assert "If the deletion is right, declare it" in text
    assert "only so that the file exists" in text
