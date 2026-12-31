from __future__ import annotations

from pathlib import Path

import pytest

from ralph.phases.commit_review_sent_back import Finding, sent_back_note, stage_one_note
from ralph.policy.loader import effective_pipeline_file
from ralph.workspace import scope

_FILE = Path("/project/.agent/pipeline.toml")


def _large(path: str, size: int = 1_072_284) -> Finding:
    return Finding(category="binary_size", message="too large", path=path, count=size)


def _note(*findings: Finding, limit: int = 1_000_000, defects: tuple[str, ...] = ()) -> str:
    return sent_back_note(
        findings, binary_size_limit=limit, limit_file=_FILE, other_defects=defects
    )


def test_the_file_its_size_the_limit_and_the_setting_are_named() -> None:
    assert _note(_large("public/demo/avatar.glb")) == (
        "1 file too large: 'public/demo/avatar.glb' (1,072,284 bytes), limit 1,000,000 bytes. "
        "To allow it, set a higher binary_size_limit under [commit_review] in "
        "/project/.agent/pipeline.toml"
    )


def test_many_files_do_not_fill_the_screen() -> None:
    note = _note(*(_large(f"{index}.bin") for index in range(40)))

    assert note.startswith("40 files too large: '0.bin' (")
    assert "and 37 more, limit" in note
    assert "3.bin" not in note


def test_every_reason_is_named_and_a_secret_only_by_its_file() -> None:
    secret = Finding(category="secret", message="AWS key", path="config/dev.env")

    note = _note(secret, secret, defects=("adds lint",))

    assert note == "1 file with a possible secret: 'config/dev.env'; adds lint"


def test_without_a_known_reason_nothing_is_added() -> None:
    assert _note() == ""


@pytest.mark.parametrize("category", ["binary_size", "secret"])
def test_a_file_name_cannot_write_to_the_terminal(category: str) -> None:
    name = "a\nERROR fake\x1b[2J\u202egnp.glb"
    note = _note(Finding(category=category, message="", path=name, count=1))

    assert note.isprintable()
    assert r"'a\nERROR fake\x1b[2J\u202egnp.glb'" in note


def test_a_very_long_name_is_cut() -> None:
    assert len(_note(_large("x" * 4000))) < 400
    assert len(stage_one_note([Finding(category="protected", message="x" * 4000)])) < 400


def test_the_file_that_takes_effect_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    monkeypatch.setattr(scope, "find_repo_root", lambda _root: worktree)
    monkeypatch.setattr(scope, "find_main_worktree_root", lambda _root: main)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    candidates = [
        tmp_path / "config" / "ralph-workflow-pipeline.toml",
        main / ".agent" / "pipeline.toml",
        worktree / ".agent" / "pipeline.toml",
    ]
    worktree.mkdir()

    named = [effective_pipeline_file(worktree)]
    for candidate in candidates:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.touch()
        named.append(effective_pipeline_file(worktree))

    assert named == [candidates[1], *candidates]
