from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import InvalidParamsError
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_directory_tree,
    handle_grep_files,
    handle_search_files,
    match_glob,
)
from ralph.workspace.fs import FsWorkspace
from tests._support.grep_text import grep_rows
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

_FILES = (
    "a.gd",
    "b.tscn",
    "c.md",
    "a/one.py",
    "b/two.py",
    "c/three.py",
    "deep/a/four.py",
    "deep/a/note.md",
    "test_mood.gd",
    "test_mood_long.gd",
    "x{1}.txt",
    "star*.txt",
    "star1.txt",
)
_PATTERNS = {
    "*.{gd,tscn}": ["a.gd", "b.tscn", "test_mood.gd", "test_mood_long.gd"],
    "**/{a,b}/*.py": ["a/one.py", "b/two.py", "deep/a/four.py"],
    "{a,deep/**}/*.py": ["a/one.py", "deep/a/four.py"],
    "test_{mood*,rating}.gd": ["test_mood.gd", "test_mood_long.gd"],
    "*.{g{d,o},{md}}": ["a.gd", "c.md", "deep/a/note.md", "test_mood.gd", "test_mood_long.gd"],
    r"x\{1\}.txt": ["x{1}.txt"],
    r"x{\{,q}1[}].txt": ["x{1}.txt"],
    r"star\*.txt": ["star*.txt"],
    "[^abct]*.txt": ["star*.txt", "star1.txt", "x{1}.txt"],
    "deep/": ["deep/a/four.py", "deep/a/note.md"],
    "deep/**/**/*.py": ["deep/a/four.py"],
    "a/**": ["a/one.py"],
}
_BAD_PATTERNS = {
    "*.{gd,tscn": "has no '}'",
    "*.gd}": "has no '{'",
    "[ab.py": "has no ']'",
    "a\\": "ends with a backslash",
    r"a\one.py": "Use '/' between folders",
    "{a,b}" * 9: "stands for more than 256 patterns",
    "x{1..3}.txt": "{1,2,3}",
    "/a/*.py": "Leave out the '/' at the start",
    "a/../*.py": "'..'",
    "!*.py": "'!'",
    "": "is empty",
    ".": "names no file",
    "{./,a.gd}": "names no file",
    "[].txt": "has an empty '[]'",
    "[!].txt": "has an empty '[]'",
    "[z-a].txt": "has a range that runs backwards",
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in _FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("needle\n")
    return tmp_path


def _searched(root: Path, **params: object) -> list[str]:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    result = handle_search_files(session, FsWorkspace(root), params)
    return [str(match) for match in json.loads(result.content[0].text)["matches"]]


def _grepped(root: Path, **params: object) -> list[str]:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    result = handle_grep_files(session, FsWorkspace(root), {"pattern": "needle", **params})
    return sorted(str(row["path"]) for row in grep_rows(result))


def _tree(root: Path, **params: object) -> list[str]:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    result = handle_directory_tree(session, FsWorkspace(root), {"path": ".", **params})
    pending = [json.loads(result.content[0].text)]
    files = []
    while pending:
        entry = pending.pop()
        pending.extend(entry.get("children", ()))
        if entry["type"] == "file":
            files.append(entry["path"])
    return sorted(files)


@pytest.mark.parametrize(("pattern", "expected"), _PATTERNS.items())
def test_every_tool_reads_a_path_pattern_alike(
    root: Path, pattern: str, expected: list[str]
) -> None:
    others = sorted(set(_FILES) - set(expected))
    assert _searched(root, pattern=pattern) == expected
    assert _grepped(root, include=[pattern]) == expected
    assert _searched(root, pattern="*", exclude=[pattern]) == others
    assert _grepped(root, exclude=[pattern]) == others
    assert _tree(root, exclude_patterns=[pattern]) == others


@pytest.mark.parametrize(
    ("given", "left_out"),
    [
        ("*.py", {"a/one.py", "b/two.py", "c/three.py", "deep/a/four.py"}),
        ('["c.md", "a.gd"]', {"c.md", "a.gd"}),
        ("['c.md', 'a.gd']", {"c.md", "a.gd"}),
        (' [\n  "c.md"\n] ', {"c.md"}),
        ("[bc].*", {"b.tscn", "c.md"}),
        ("[]", set()),
        ([], set()),
    ],
)
def test_one_pattern_or_a_list_may_come_as_text(
    root: Path, given: object, left_out: set[str]
) -> None:
    others = sorted(set(_FILES) - left_out)
    assert _grepped(root, include=given) == (sorted(left_out) or others)
    assert _grepped(root, exclude=given) == others
    assert _searched(root, pattern="*", exclude=given) == others
    assert _tree(root, exclude_patterns=given) == others


@pytest.mark.parametrize("text", ['["*.py"', '["*.py", *.md]', "['*.py', 5]", '[ "*.py" *.md ]'])
def test_an_incomplete_list_is_refused_with_the_right_form(root: Path, text: str) -> None:
    for name, search in (("include", _grepped), ("exclude", _grepped), ("exclude_patterns", _tree)):
        with pytest.raises(InvalidParamsError, match="not a complete list") as refused:
            search(root, **{name: text})
        assert '["*.py", "*.md"]' in str(refused.value)


@pytest.mark.subprocess_e2e
@pytest.mark.skipif(shutil.which("rg") is None, reason="rg is not installed")
@pytest.mark.parametrize("pattern", [pattern for pattern in _PATTERNS if pattern != "deep/"])
def test_the_files_are_those_that_ripgrep_lists(root: Path, pattern: str) -> None:
    listed = subprocess.run(
        ["rg", "--no-config", "--files", "--glob", pattern],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert _searched(root, pattern=pattern) == sorted(listed.stdout.splitlines())


def test_many_double_stars_do_not_multiply_the_work() -> None:
    deep = "/".join(["folder"] * 40)
    assert not match_glob(f"{deep}/a.py", "**/*/" * 40 + "a.md")
    assert match_glob(f"{deep}/a.py", "**/*/" * 40 + "a.py")
    assert match_glob(f"{deep}/a.py", "**/" * 200 + "a.py")


def test_an_empty_alternative_stands_for_nothing(root: Path) -> None:
    assert _searched(root, pattern="test_mood{,_long}.gd") == ["test_mood.gd", "test_mood_long.gd"]


def test_a_single_exclude_pattern_may_be_given_as_text(root: Path) -> None:
    kept = ["a.gd", "b.tscn", "c.md", "deep/a/note.md", "test_mood.gd", "test_mood_long.gd"]
    assert _searched(root, pattern="*", exclude="*.{py,txt}") == kept
    assert _tree(root, exclude_patterns="*.{py,txt}") == kept


@pytest.mark.parametrize(("pattern", "reason"), _BAD_PATTERNS.items())
def test_a_pattern_that_cannot_work_is_refused_with_an_example(
    root: Path, pattern: str, reason: str
) -> None:
    for call in (
        lambda: _searched(root, pattern=pattern),
        lambda: _searched(root, pattern="*", exclude=[pattern]),
        lambda: _grepped(root, include=[pattern]),
        lambda: _grepped(root, exclude=[pattern]),
        lambda: _tree(root, exclude_patterns=[pattern]),
    ):
        with pytest.raises(InvalidParamsError) as caught:
            call()
        assert reason in str(caught.value)
        assert "**/*.{py,md}" in str(caught.value)
