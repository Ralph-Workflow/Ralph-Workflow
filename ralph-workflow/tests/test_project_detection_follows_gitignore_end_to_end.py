from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.language_detector import detect_languages
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e


def _write(root: Path, name: str, text: str = "x = 1\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repository(root: Path, *tracked: str) -> None:
    _git(root, "init", "-q")
    _git(root, "add", "--force", "--", *tracked)
    _git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "start")


def test_tracked_and_new_files_count_and_ignored_ones_do_not(tmp_path: Path) -> None:
    _write(tmp_path, ".gitignore", "/tmp/\n")
    for name in ("app.py", "new.ts", "tmp/kept.rb", "tmp/loose.go", "engine/core.rs"):
        _write(tmp_path, name)
    _write(tmp_path, "engine/.gitignore", "out/\n")
    _write(tmp_path, "engine/out/made.php")
    _repository(tmp_path / "engine", "core.rs", ".gitignore")
    _repository(tmp_path, "app.py", ".gitignore", "tmp/kept.rb")

    assert detect_languages(tmp_path) == ["Python", "Ruby", "Rust", "TypeScript"]


def test_a_project_inside_an_ignored_folder_is_still_detected(tmp_path: Path) -> None:
    _write(tmp_path, ".gitignore", "/tmp/\n")
    _write(tmp_path, "tmp/sample/main.go")
    _repository(tmp_path, ".gitignore")
    assert detect_languages(tmp_path / "tmp" / "sample") == ["Go"]
