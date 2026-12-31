from __future__ import annotations

import importlib.abc
import importlib.metadata
import io
import json
import shlex
import socket
import sys
import threading
from typing import TYPE_CHECKING

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from rich.console import Console

from ralph.cli.commands.run import warn_if_capabilities_degraded
from ralph.display.context import make_display_context
from ralph.display.theme import RALPH_THEME
from ralph.skills.manager import SkillManager

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_warning_panel_printed_when_web_search_degraded": (
        "the box now names the capability, the reason and the repair instead of one vague line; "
        "the real check runs instead of a mocked manager"
    ),
    "test_warning_emitted_for_degraded_visit_url": (
        "the box now names the capability, the reason and the repair instead of one vague line; "
        "the real check runs instead of a mocked manager"
    ),
    "test_warning_emitted_for_degraded_skills": (
        "the box now names the capability, the reason and the repair instead of one vague line; "
        "the real check runs instead of a mocked manager"
    ),
}

_HEALTHY = "installed_healthy"
_OLD_VERSION = "0.0.1"


@pytest.fixture(autouse=True)
def state_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "ralph-workflow-capabilities.json"


def _record(
    path: Path,
    *,
    version: str,
    web_search: str = _HEALTHY,
    visit_url: str = _HEALTHY,
    skills: str = _HEALTHY,
    installation: str = sys.prefix,
) -> None:
    path.write_text(
        json.dumps(
            {
                "web_search": {
                    "status": web_search,
                    "ralph_version": version,
                    "installation": installation,
                },
                "visit_url": {
                    "status": visit_url,
                    "ralph_version": version,
                    "installation": installation,
                },
                "skills": {"status": skills},
            }
        ),
        encoding="utf-8",
    )


def _shown(root: Path) -> str:
    output = io.StringIO()
    console = Console(
        file=output, force_terminal=False, color_system=None, width=100, theme=RALPH_THEME
    )
    warn_if_capabilities_degraded(make_display_context(console=console), root)
    return output.getvalue()


def _box(root: Path) -> str:
    return " ".join(_shown(root).replace("\u2502", " ").split())


def _break(monkeypatch: pytest.MonkeyPatch, package: str, *importers: str) -> None:
    for name in [name for name in sys.modules if name.split(".")[0] == package]:
        monkeypatch.delitem(sys.modules, name)
    for importer in importers:
        monkeypatch.delitem(sys.modules, importer, raising=False)
    monkeypatch.setitem(sys.modules, package, None)


class _Faulty(importlib.abc.MetaPathFinder):
    def __init__(self, fault: BaseException) -> None:
        self._fault = fault

    def find_spec(self, fullname: str, path: object, target: object = None) -> None:
        del path, target
        if fullname == "ddgs":
            raise self._fault


def _version() -> str:
    return importlib.metadata.version("ralph-workflow")


class TestWarnIfCapabilitiesDegraded:
    def test_no_warning_when_state_file_absent(self, tmp_path: Path) -> None:
        assert _box(tmp_path) == ""

    def test_no_warning_when_all_mandatory_capabilities_healthy(
        self, state_file: Path, tmp_path: Path
    ) -> None:
        _record(state_file, version=_version())

        assert _box(tmp_path) == ""

    @pytest.mark.parametrize("recorded", [_HEALTHY, "installed_outdated"])
    def test_a_new_version_with_everything_working_is_no_warning(
        self, state_file: Path, tmp_path: Path, recorded: str
    ) -> None:
        _record(state_file, version=_OLD_VERSION, web_search=recorded, visit_url=recorded)

        assert _box(tmp_path) == ""
        saved = state_file.read_text(encoding="utf-8")
        assert saved.count(_version()) == 2
        assert "installed_outdated" not in saved

    def test_an_offline_start_checks_without_the_network(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: object, **_kwargs: object) -> None:
            pytest.fail("the start check used the network")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)
        _record(state_file, version=_OLD_VERSION)

        assert _box(tmp_path) == ""

    def test_warning_panel_printed_when_web_search_degraded(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _break(monkeypatch, "ddgs")
        _record(state_file, version=_OLD_VERSION)

        box = _box(tmp_path)

        assert "Baseline Capability Warning" in box
        assert "Web search does not work: import of ddgs halted" in box
        assert "Page retrieval" not in box
        assert "Skills" not in box
        assert "--init" not in box
        assert _box(tmp_path) == box

    def test_warning_emitted_for_degraded_visit_url(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        declared = {"readability-lxml": ">=0.8.1", "selectolax": ">=0.3.21,<1"}
        monkeypatch.setattr(
            importlib.metadata,
            "requires",
            lambda _package: [f"{name}{limits}" for name, limits in declared.items()],
        )
        _break(monkeypatch, "readability", "ralph.mcp.webvisit.extractor")
        _record(state_file, version=_OLD_VERSION)

        box = _box(tmp_path)

        assert "Page retrieval (visit_url) does not work: import of readability halted" in box
        command = next(line for line in _shown(tmp_path).splitlines() if "selectolax" in line)
        reinstalled = map(Requirement, shlex.split(command)[-len(declared) :])
        assert {package.name: package.specifier for package in reinstalled} == {
            name: SpecifierSet(limits) for name, limits in declared.items()
        }
        assert "Web search" not in box

    @pytest.mark.parametrize(
        ("started_as", "program"), [("/usr/bin/ralph", "ralph"), ("rdev", "rdev")]
    )
    def test_warning_emitted_for_degraded_skills(
        self,
        state_file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        started_as: str,
        program: str,
    ) -> None:
        monkeypatch.setattr(sys, "argv", [started_as])
        _record(state_file, version=_version(), skills="needs_repair")

        box = _box(tmp_path)

        assert "Skills do not work: their last installation failed" in box
        assert f"{program} --force-init-skills" in _shown(tmp_path).splitlines()

    def test_a_repaired_capability_is_quiet_again(self, state_file: Path, tmp_path: Path) -> None:
        _record(
            state_file,
            version=_version(),
            web_search="installed_degraded",
            visit_url="needs_repair",
        )

        assert _box(tmp_path) == ""

    def test_a_state_file_that_cannot_be_saved_does_not_stop_the_start(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: object, **_kwargs: object) -> None:
            raise PermissionError("read-only")

        _record(state_file, version=_OLD_VERSION)
        monkeypatch.setattr("ralph.skills.manager.update_capability_state", refuse)

        assert _box(tmp_path) == ""

    def test_the_repair_command_is_one_line_outside_the_box(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _break(monkeypatch, "readability", "ralph.mcp.webvisit.extractor")
        _record(state_file, version=_OLD_VERSION)

        lines = _shown(tmp_path).splitlines()

        command = next(line for line in lines if sys.executable in line)
        assert lines[lines.index(command) - 1] == "To repair page retrieval, run:"
        assert "\u2502" not in command
        assert "readability-lxml>=" in command

    @pytest.mark.parametrize("fault", [KeyError("x"), NameError("y"), AssertionError(), OSError(5)])
    def test_no_import_fault_stops_the_start(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Exception
    ) -> None:
        _break(monkeypatch, "ddgs")
        monkeypatch.delitem(sys.modules, "ddgs")
        monkeypatch.setattr(sys, "meta_path", [_Faulty(fault), *sys.meta_path])
        _record(state_file, version=_OLD_VERSION)

        assert f"Web search does not work: {type(fault).__name__}" in _box(tmp_path)

    @pytest.mark.parametrize("stop", [KeyboardInterrupt(), SystemExit(1)])
    def test_the_user_can_still_stop_the_start(
        self,
        state_file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        stop: BaseException,
    ) -> None:
        _break(monkeypatch, "ddgs")
        monkeypatch.delitem(sys.modules, "ddgs")
        monkeypatch.setattr(sys, "meta_path", [_Faulty(stop), *sys.meta_path])
        _record(state_file, version=_OLD_VERSION)

        with pytest.raises(type(stop)):
            _box(tmp_path)

    @pytest.mark.parametrize(
        "unreadable", ["", '{"skills": {"sta', '{"skills": {"status": "from_a_newer_build"}}']
    )
    def test_an_unreadable_state_file_is_left_alone(
        self, state_file: Path, tmp_path: Path, unreadable: str
    ) -> None:
        state_file.write_text(unreadable, encoding="utf-8")

        assert _box(tmp_path) == ""
        assert state_file.read_text(encoding="utf-8") == unreadable

    def test_another_installation_of_the_same_version_is_checked_itself(
        self, state_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _break(monkeypatch, "ddgs")
        _record(state_file, version=_version(), installation="/another/installation")

        assert "Web search does not work" in _box(tmp_path)

    def test_simultaneous_starts_neither_warn_nor_lose_an_entry(
        self, state_file: Path, tmp_path: Path
    ) -> None:
        starts = 8
        shown: list[str] = []
        lost: list[str] = []
        for _round in range(15):
            _record(state_file, version=_OLD_VERSION)
            barrier = threading.Barrier(starts)

            def start(name: str, ready: threading.Barrier = barrier) -> None:
                ready.wait(5)
                manager = SkillManager(state_path=state_file)
                shown.extend(problem.fault for problem in manager.check_baseline_health())
                if name == "0":
                    manager.get_docs_mcp_available(workspace_root=tmp_path)

            threads = [
                threading.Thread(target=start, args=(str(number),), daemon=True)
                for number in range(starts)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            saved = state_file.read_text(encoding="utf-8")
            if saved.count(_version()) != 2 or saved.count(_HEALTHY) != 3:
                lost.append(saved)

        assert shown == []
        assert lost == []
