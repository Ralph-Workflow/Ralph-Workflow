from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ralph.config.mcp_models import McpConfig
from ralph.mcp.tools.bridge import tool_specs
from ralph.mcp.tools.coordination import CapabilityDeniedError, InvalidParamsError, ToolResult
from ralph.mcp.tools.names import GREP_FILES_TOOL
from ralph.mcp.tools.workspace import WORKSPACE_READ_CAPABILITY, handle_grep_files
from ralph.workspace.fs import FsWorkspace
from tests._support.grep_text import grep_rows, grep_text
from tests.mock_session import MockSession

pytestmark = pytest.mark.timeout_seconds(5)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_grep_finds_matches": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_accepts_a_single_file_path": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_literal_mode": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_case_insensitive": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_whole_word": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_with_context": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_invalid_regex_raises": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
    "test_grep_missing_capability_raises": (
        "grep_files returns text, so the test reads real files and parses rows, not mocked JSON"
    ),
}


type FindRg = Callable[[], str | None]


def _no_rg() -> None:
    return None


def _installed_rg() -> str | None:
    return shutil.which("rg")


_ENGINES = [pytest.param(_no_rg, id="in-process")]
if _installed_rg() is not None:
    _ENGINES.append(pytest.param(_installed_rg, id="rg"))


@pytest.fixture(params=_ENGINES)
def engine(request: pytest.FixtureRequest) -> FindRg:
    selected: FindRg = request.param
    return selected


@pytest.fixture
def root(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "app.py").write_text("import os\n\n\ndef foo():\n    return 'Foo'\n")
    (workspace / "src" / "notes.md").write_text("foo.bar and fooling\r\nsecond line\r\n")
    (workspace / ".hidden.py").write_text("def foo(): ...\n")
    return workspace


def _text(root: Path, engine: FindRg, **params: object) -> str:
    return grep_text(_grep(root, engine, **params))


def _grep(root: Path, engine: FindRg, **params: object) -> ToolResult:
    return handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root),
        {"path": ".", **params},
        find_rg=engine,
    )


def _places(root: Path, engine: FindRg, **params: object) -> list[tuple[object, object]]:
    return [(row["path"], row["line"]) for row in grep_rows(_grep(root, engine, **params))]


def _git_init(root: Path) -> None:
    for name in ("objects", "refs"):
        (root / ".git" / name).mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (root / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n")


def test_grep_finds_matches(root: Path, engine: FindRg) -> None:
    assert _text(root, engine, pattern="def foo") == (
        "2 matches in 2 files\n\n.hidden.py\n1:def foo(): ...\n\nsrc/app.py\n4:def foo():"
    )


def test_grep_accepts_a_single_file_path(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="foo", path="src/app.py") == [("src/app.py", 4)]
    assert _places(root, engine, pattern="foo", path=str(root / "src/app.py")) == [
        ("src/app.py", 4)
    ]


def test_grep_literal_mode(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="foo.", path="src", regex=False) == [("src/notes.md", 1)]


def test_grep_case_insensitive(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="FOO", path="src/app.py", case_sensitive=False) == [
        ("src/app.py", 4),
        ("src/app.py", 5),
    ]


@pytest.mark.parametrize("regex", [True, False])
def test_grep_whole_word(root: Path, engine: FindRg, regex: bool) -> None:
    (root / "src" / "words.txt").write_text("fooling\nfoo_bar\nafoo\na foo b\n")
    params: dict[str, object] = {"pattern": "foo", "path": "src/words.txt", "regex": regex}

    assert _places(root, engine, whole_word=True, **params) == [("src/words.txt", 4)]


def test_grep_with_context(root: Path, engine: FindRg) -> None:
    text = _text(root, engine, pattern="def foo", path="src", context_before=1, context_after=1)

    assert text == "1 matches in 1 files\n\nsrc/app.py\n3-\n4:def foo():\n5-    return 'Foo'"


def test_grep_invalid_regex_raises(root: Path, engine: FindRg) -> None:
    with pytest.raises(InvalidParamsError, match="Invalid regex pattern"):
        _grep(root, engine, pattern="[invalid")


def test_grep_missing_capability_raises(root: Path) -> None:
    with pytest.raises(CapabilityDeniedError):
        handle_grep_files(MockSession(), FsWorkspace(root), {"pattern": "foo", "path": "."})


def test_a_line_end_is_not_part_of_the_line(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="line$") == [("src/notes.md", 2)]
    assert "\r" not in _text(root, engine, pattern="line$")


def test_look_around_works_on_every_engine(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="(?<=def )foo", path="src") == [("src/app.py", 4)]


def test_include_and_exclude_select_files(root: Path, engine: FindRg) -> None:
    assert _places(root, engine, pattern="foo", include=["*.md"]) == [("src/notes.md", 1)]
    assert _places(root, engine, pattern="foo", include="src/**/*.py") == [("src/app.py", 4)]
    assert _places(root, engine, pattern="foo", exclude=["src", "*.txt"]) == [(".hidden.py", 1)]


def test_ignored_files_are_searched_only_on_request(root: Path, engine: FindRg) -> None:
    _git_init(root)
    (root / ".gitignore").write_text("out/\n*.log\n")
    (root / "out").mkdir()
    (root / "out" / "bundle.js").write_text("needle\n")
    (root / "run.log").write_text("needle\n")

    text = _text(root, engine, pattern="needle", include=["*.log", "*.js"])
    assert text.startswith("No matches.")
    assert "include_ignored=true" in text
    assert _places(root, engine, pattern="needle", include_ignored=True) == [
        ("out/bundle.js", 1),
        ("run.log", 1),
    ]


def test_version_control_metadata_is_never_searched(root: Path, engine: FindRg) -> None:
    _git_init(root)

    assert _places(root, engine, pattern="repositoryformatversion", include_ignored=True) == []
    with pytest.raises(InvalidParamsError, match="version-control metadata"):
        _grep(root, engine, pattern="repositoryformatversion", path=".git")


def test_cut_off_results_say_how_to_narrow_the_search(root: Path, engine: FindRg) -> None:
    (root / "many.txt").write_text("needle\n" * 5)

    text = _text(root, engine, pattern="needle", limit=4)
    assert text.startswith("TRUNCATED: only the first 4 matches are shown. Narrow the search")
    assert text.count("needle") == 4
    assert _text(root, engine, pattern="needle", limit=5).startswith("5 matches in 1 files")


def test_a_very_long_line_is_shown_around_its_match(root: Path, engine: FindRg) -> None:
    (root / "min.js").write_text(f"{'é' * 3000}needle{'b' * 3000}\n")

    text = _text(root, engine, pattern="needle")
    assert "needle" in text
    assert "[line has 6006 characters]" in text
    assert len(text) < 700


def test_binary_and_large_files_are_left_out(root: Path, engine: FindRg) -> None:
    (root / "data.bin").write_bytes(b"\0\1needle\n")
    (root / "big.txt").write_text("needle\n" + "x" * 5000)

    text = _text(root, engine, pattern="needle", max_file_bytes=4000)
    assert text.startswith("No matches.")
    assert "larger than 4000 bytes" in text


def test_a_large_file_that_is_named_as_path_is_searched(root: Path, engine: FindRg) -> None:
    (root / "big.txt").write_text("x" * 5000 + "\nneedle\n")

    found = _places(root, engine, pattern="needle", path="big.txt", max_file_bytes=4000)
    assert found == [("big.txt", 2)]


def test_context_reaches_over_a_large_distance_in_the_file(root: Path, engine: FindRg) -> None:
    lines = [f"{number} {'x' * 90}" for number in range(1, 40_001)]
    for number in (10_309, 10_311, 21_000, 40_000):
        lines[number - 1] = f"needle {number}"
    (root / "long.txt").write_text("\n".join(lines))

    for around in (0, 1, 12_000):
        text = _text(root, engine, pattern="needle", context_before=around, context_after=around)
        numbers = [int(row[1]) for row in re.finditer(r"^(\d+)[:-]", text, re.MULTILINE)]
        near = {
            number + distance
            for number in (10_309, 10_311, 21_000, 40_000)
            for distance in range(-around, around + 1)
        }
        assert numbers == sorted(near & set(range(1, 40_001)))


def test_a_nul_byte_far_after_the_first_match_is_mentioned(root: Path, engine: FindRg) -> None:
    filler = f"{'x' * 90}\n" * 12_000
    (root / "late.txt").write_text(f"needle\n{filler}\0\n{filler}needle\n")

    text = _text(root, engine, pattern="needle")
    assert "INCOMPLETE, not fully searched: late.txt (it has a NUL byte" in text
    assert [row["line"] for row in grep_rows(_grep(root, engine, pattern="needle"))] == [1]


def test_the_unread_end_of_an_endless_line_is_mentioned(root: Path) -> None:
    (root / "big.txt").write_text("needle " + "x" * 17_000_000 + "thread\nthread\n")

    result = _grep(root, _no_rg, pattern="needle|thread", path="big.txt")
    text = grep_text(result)
    assert "big.txt (a very long line was not searched or shown to its end)" in text
    assert [row["line"] for row in grep_rows(result)] == [1, 2]


def test_the_description_names_the_size_limit_and_the_way_around_it() -> None:
    spec = next(
        spec for spec in tool_specs(McpConfig()) if spec.metadata.definition.name == GREP_FILES_TOOL
    )
    assert "larger than max_file_bytes (5 MB) unless path names the file" in " ".join(
        spec.metadata.definition.description.split()
    )


def test_text_that_is_not_utf_8_is_searched(root: Path, engine: FindRg) -> None:
    (root / "latin.txt").write_bytes(b"caf\xe9 needle\n")

    assert _places(root, engine, pattern="needle") == [("latin.txt", 1)]


@pytest.mark.parametrize("pattern", ["--files", "-v", "--pre=touch pwned", "-e foo"])
def test_a_pattern_is_never_an_option(root: Path, engine: FindRg, pattern: str) -> None:
    (root / "options.txt").write_text(f"use {pattern} here\n")

    assert _places(root, engine, pattern=pattern) == [("options.txt", 1)]


def test_a_path_is_never_an_option(root: Path, engine: FindRg) -> None:
    (root / "--files").mkdir()
    (root / "--files" / "a.txt").write_text("needle\n")

    assert _places(root, engine, pattern="needle", path="--files") == [("--files/a.txt", 1)]


def test_shell_syntax_is_plain_text(root: Path, engine: FindRg) -> None:
    pattern = "$(touch pwned); `touch pwned`"
    (root / "script.txt").write_text(f"{pattern}\n")

    assert _places(root, engine, pattern=pattern, regex=False) == [("script.txt", 1)]
    assert not (root / "pwned").exists()


def test_the_users_ripgrep_configuration_is_not_read(
    root: Path, engine: FindRg, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = root.parent / "ripgreprc"
    config.write_text("--invert-match\n")
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(config))

    assert _places(root, engine, pattern="def foo", path="src") == [("src/app.py", 4)]


@pytest.mark.parametrize("path", ["../outside", "link", "link/secret.txt", "file-link"])
def test_nothing_outside_the_workspace_is_searched(root: Path, engine: FindRg, path: str) -> None:
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("needle\n")
    (root / "link").symlink_to(outside)
    (root / "file-link").symlink_to(outside / "secret.txt")

    with pytest.raises(InvalidParamsError, match="outside the workspace"):
        _grep(root, engine, pattern="needle", path=path)
    assert _places(root, engine, pattern="needle") == []
    assert _places(root, engine, pattern="needle", include_ignored=True) == []


def test_another_allowed_root_can_be_searched(root: Path, engine: FindRg) -> None:
    shared = root.parent / "shared"
    shared.mkdir()
    (shared / "a.txt").write_text("needle\n")

    result = handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root, allowed_roots=[root, shared]),
        {"pattern": "needle", "path": str(shared)},
        find_rg=engine,
    )

    assert grep_rows(result) == [{"path": str(shared / "a.txt"), "line": 1, "text": "needle"}]


def test_a_named_pipe_never_blocks(root: Path, engine: FindRg) -> None:
    os.mkfifo(root / "pipe")

    assert _places(root, engine, pattern="def foo", path="src") == [("src/app.py", 4)]
    assert _places(root, engine, pattern="nothing", include_ignored=True) == []
    with pytest.raises(InvalidParamsError, match="neither a file nor a directory"):
        _grep(root, engine, pattern="foo", path="pipe")


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"pattern": "foo", "path": "missing"}, "'missing' does not exist"),
        (
            {"pattern": "foo", "path": "src tests"},
            "one existing file or directory, or a list of them; use include",
        ),
        ({"pattern": "foo", "context": 2}, "does not accept: context. Accepted arguments: pattern"),
        ({"pattern": "foo", "use_index": "never"}, "does not accept: use_index"),
        ({"pattern": ""}, "pattern is empty"),
        ({"pattern": "a\nb"}, "contains a newline"),
        ({"pattern": r"foo\n\s+bar"}, "contains a newline"),
        ({"pattern": "foo", "limit": 0}, "'limit' must be at least 1"),
        ({"pattern": "foo", "include": 3}, "'include' must be a list"),
    ],
)
def test_a_wrong_call_says_what_is_wrong(
    root: Path, params: dict[str, object], message: str
) -> None:
    with pytest.raises(InvalidParamsError, match=message):
        _grep(root, _no_rg, **params)


def test_an_escaped_backslash_or_a_class_is_not_a_newline(root: Path, engine: FindRg) -> None:
    (root / "paths.txt").write_text("C:\\new\n")

    assert _places(root, engine, pattern=r"C:\\new") == [("paths.txt", 1)]
    assert _places(root, engine, pattern=r"C:[^\n]+") == [("paths.txt", 1)]


def test_the_schema_names_exactly_the_accepted_arguments(root: Path) -> None:
    spec = next(s for s in tool_specs(McpConfig()) if s.metadata.definition.name == GREP_FILES_TOOL)
    properties = spec.metadata.definition.input_schema["properties"]
    assert isinstance(properties, dict)

    with pytest.raises(InvalidParamsError) as error:
        _grep(root, _no_rg, pattern="foo", bogus=1)
    accepted = str(error.value).split("Accepted arguments: ")[1].rstrip(".").split(", ")
    assert set(accepted) == set(properties)


def test_a_search_that_ripgrep_rejects_runs_in_process(root: Path) -> None:
    engine = _fake_rg(root, "echo 'error: unrecognized flag' >&2; exit 2")

    assert _places(root, engine, pattern="def foo", path="src") == [("src/app.py", 4)]


@pytest.mark.parametrize("uses_rg", [True, False])
def test_a_search_that_takes_too_long_stops_and_says_so(root: Path, uses_rg: bool) -> None:
    result = handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root),
        {"pattern": "def foo", "path": "."},
        find_rg=_fake_rg(root, "exec sleep 30") if uses_rg else _no_rg,
        timeout_s=0.05 if uses_rg else -1.0,
    )

    text = grep_text(result)
    assert text.startswith("TRUNCATED: the search stopped after")
    assert "Narrow the search" in text


def test_other_ignore_files_do_not_hide_matches(root: Path, engine: FindRg) -> None:
    (root / ".ignore").write_text("src/\n")

    assert _places(root, engine, pattern="import os") == [("src/app.py", 1)]


def _fake_rg(tmp_path: Path, script: str) -> FindRg:
    executable = tmp_path / "fake-rg"
    executable.write_text(f"#!/bin/sh\n{script}\n")
    executable.chmod(0o755)
    return lambda: str(executable)


def test_a_search_from_a_worker_thread_starts_ripgrep_without_a_helper_process(
    root: Path, tmp_path: Path
) -> None:
    engine = _fake_rg(tmp_path, r"printf './src/app.py\0%d:1:line\n' $PPID")
    with ThreadPoolExecutor(max_workers=1) as server_thread:
        places = server_thread.submit(_places, root, engine, pattern="line").result()

    assert places == [("src/app.py", os.getpid())]


@pytest.mark.parametrize("path", [".", "src/late.txt"])
def test_a_file_cut_off_at_a_nul_byte_is_named(root: Path, engine: FindRg, path: str) -> None:
    (root / "src" / "late.txt").write_bytes(b"needle\n" + b"x\n" * 100_000 + b"\0\nneedle\n")

    text = _text(root, engine, pattern="needle", path=path)

    notice = "INCOMPLETE, not fully searched: src/late.txt (it has a NUL byte"
    assert "\n1:needle" in text
    assert notice in text or "\n100003:needle" in text


def test_a_binary_file_that_was_asked_for_is_named(root: Path, engine: FindRg) -> None:
    (root / "image.bin").write_bytes(b"\0\nneedle\n")

    text = _text(root, engine, pattern="needle", path="image.bin")

    assert text.startswith("No matches in the rest.")
    assert "INCOMPLETE, not fully searched: image.bin (it has a NUL byte" in text


def test_a_file_that_ripgrep_gave_up_on_is_not_an_empty_result(root: Path, tmp_path: Path) -> None:
    engine = _fake_rg(
        tmp_path,
        "echo 'rg: ./src/app.py: PCRE2: error matching: match limit exceeded' >&2; exit 2",
    )

    text = _text(root, engine, pattern="(?=f)foo")

    assert text.startswith("No matches in the rest.")
    assert "src/app.py (PCRE2: error matching: match limit exceeded)" in text


def test_unreadable_files_are_summed_up_in_one_line(root: Path, engine: FindRg) -> None:
    for number in range(5):
        path = root / f"locked{number}.txt"
        path.write_text("foo\n")
        path.chmod(0)
    (root / "closed").mkdir()
    (root / "closed").chmod(0)
    try:
        text = _text(root, engine, pattern="foo", include_ignored=True)
    finally:
        (root / "closed").chmod(0o755)

    summary = text.splitlines()[1]
    assert summary.startswith("INCOMPLETE, not fully searched: ")
    assert " and 3 more (Permission denied" in summary


def test_an_error_in_an_unselected_file_is_left_out(root: Path, engine: FindRg) -> None:
    (root / "locked.bin").write_text("foo\n")
    (root / "locked.bin").chmod(0)

    assert "INCOMPLETE" not in _text(root, engine, pattern="foo", include=["*.py"])


def test_a_search_that_breaks_off_is_never_complete(root: Path, tmp_path: Path) -> None:
    engine = _fake_rg(tmp_path, r"printf './src/app.py\0004:5:def foo():\n'; exit 101")

    text = _text(root, engine, pattern="foo")

    assert "INCOMPLETE, not fully searched: . (the search stopped early, exit status 101)" in text
    assert "4:def foo():" in text


@pytest.mark.parametrize(
    ("ending", "limit", "timeout_s"),
    [("exec sleep 30", 1, 30.0), ("exec sleep 30", 10, 1.0)],
)
def test_a_cut_off_search_still_names_the_files_it_could_not_read(
    root: Path, tmp_path: Path, ending: str, limit: int, timeout_s: float
) -> None:
    engine = _fake_rg(
        tmp_path,
        "echo 'rg: ./src/app.py: Permission denied (os error 13)' >&2\n"
        r"printf './src/a.py\0001:1:foo\n./src/a.py\0002:1:foo\n'"
        f"\n{ending}",
    )

    text = grep_text(
        handle_grep_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            FsWorkspace(root),
            {"pattern": "foo", "path": ".", "limit": limit},
            find_rg=engine,
            timeout_s=timeout_s,
        )
    )

    assert text.startswith("TRUNCATED: ")
    assert "INCOMPLETE, not fully searched: src/app.py (Permission denied" in text


def test_many_errors_do_not_block_the_search(root: Path, tmp_path: Path) -> None:
    engine = _fake_rg(
        tmp_path,
        "yes 'rg: ./src/app.py: Permission denied (os error 13)' | head -n 20000 >&2; exit 2",
    )

    assert "INCOMPLETE" in _text(root, engine, pattern="foo")


def test_an_empty_folder_does_not_send_the_search_in_circles(root: Path) -> None:
    _git_init(root)
    (root / "vendor" / "empty").mkdir(parents=True)
    _git_init(root / "vendor")

    assert _places(root, _no_rg, pattern="def foo", path="vendor/empty") == []
    assert ("src/app.py", 4) in _places(root, _no_rg, pattern="def foo")


def test_a_pattern_that_backtracks_forever_is_stopped(root: Path) -> None:
    (root / "src" / "long.txt").write_text("a" * 64 + "!\n")

    result = handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root),
        {"pattern": "(a+)+$", "path": "src/long.txt"},
        find_rg=_no_rg,
        timeout_s=0.4,
    )

    assert grep_text(result).startswith("TRUNCATED: the search stopped after 0.4 s")


@pytest.mark.parametrize("arguments", [{}, {"path": None}])
def test_a_search_without_a_path_covers_the_workspace(
    root: Path, engine: FindRg, arguments: dict[str, object]
) -> None:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    workspace = FsWorkspace(root)
    everywhere: dict[str, object] = {"pattern": "."}

    result = handle_grep_files(session, workspace, {**everywhere, **arguments}, find_rg=engine)

    assert result.content[0].text == _text(root, engine, **everywhere, path=".")
    assert not result.content[0].text.startswith("No matches")


@pytest.mark.parametrize("name", ["grep_files", "search_files"])
def test_the_tool_description_marks_the_path_as_optional(name: str) -> None:
    spec = next(spec for spec in tool_specs(McpConfig()) if spec.metadata.definition.name == name)

    assert spec.metadata.definition.input_schema["required"] == ["pattern"]
    assert "Optional: path" in spec.metadata.definition.description


def test_the_description_says_how_to_include_ignored_files() -> None:
    spec = next(s for s in tool_specs(McpConfig()) if s.metadata.definition.name == GREP_FILES_TOOL)
    assert "include_ignored=true" in spec.metadata.definition.description
