from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_time_limit import failed_on_time_only
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)

if TYPE_CHECKING:
    from pathlib import Path

_TOO_SLOW = "Lint exceeded its 60 second timeout\n❌ Lint failed in 60.2s\n"
_RETRIED = "WARN client: request timed out after 5s, retrying\n"
_OTHER_TARGET = "make[1]: *** [Makefile:9: types] Error 1\n"
_DOCS_PASSED = "✅ Docs passed in 3s\n"
_CLOSING = "make: *** [Makefile:3: verify] Error 2\n"


def _check(root: Path, output: str, command: str = "make verify") -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(2, output, elapsed_seconds=119.0),
        tree_of=lambda *_: "a" * 40,
    )
    assert result is not None
    return result


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(f"{_TOO_SLOW}{_RETRIED}{_OTHER_TARGET}{_CLOSING}", id="after-a-retry"),
        pytest.param(f"{_TOO_SLOW}{_OTHER_TARGET}{_CLOSING}", id="another-target"),
        pytest.param(f"{_TOO_SLOW}{_OTHER_TARGET}{_DOCS_PASSED}{_CLOSING}", id="before-a-pass"),
        pytest.param(f"{_OTHER_TARGET}{_TOO_SLOW}{_CLOSING}", id="before-the-time-limit"),
        pytest.param(f"{_TOO_SLOW}{_CLOSING}{_OTHER_TARGET}", id="after-the-closing-line"),
        pytest.param(
            f"{_TOO_SLOW}make: *** [Makefile:9: types] Error 1\n"
            f"make: *** Waiting for unfinished jobs....\n{_DOCS_PASSED}",
            id="parallel-jobs",
        ),
        pytest.param(
            f"{_TOO_SLOW}{_CLOSING}make: Target 'all' not remade because of errors.\n",
            id="keep-going",
        ),
        pytest.param(f"{_TOO_SLOW}ValueError: x\n{_DOCS_PASSED}{_CLOSING}", id="an-exception"),
        pytest.param(f"{_TOO_SLOW}{_CLOSING}ValueError: x\n{_DOCS_PASSED}", id="one-afterwards"),
        pytest.param(f"{_TOO_SLOW}make: *** [Makefile:3: verify] Error 137\n", id="killed"),
        pytest.param(f"{_TOO_SLOW}make: *** [Makefile:3: verify] Error 143\n", id="stopped"),
        pytest.param(f"{_TOO_SLOW}make: *** [Makefile:4: _verify] Error 1\n", id="a-helper"),
        pytest.param(
            f"{_TOO_SLOW}make: *** [Makefile:4: verify-all] Error 1\n", id="a-longer-name"
        ),
        pytest.param(f"{_TOO_SLOW}make[1]: *** [Makefile:3: verify] Error 2\n", id="nested"),
        pytest.param(
            f"{_TOO_SLOW}{_RETRIED}make[1]: *** [a.mk:3: verify] Error 2\n", id="nested-2"
        ),
        pytest.param(f"{_TOO_SLOW}make: *** No rule to make target 'x'.  Stop.\n", id="no-rule"),
        pytest.param(f"{_TOO_SLOW}{_CLOSING}{_CLOSING}", id="two-closing-lines"),
        pytest.param(_CLOSING, id="the-closing-line-alone"),
        pytest.param(f"{_RETRIED}{_CLOSING}", id="only-a-retry-before-it"),
    ],
)
def test_a_real_failure_never_passes_as_time_only(tmp_path: Path, output: str) -> None:
    assert not _check(tmp_path, output).only_time_failed


@pytest.mark.parametrize(
    "closing",
    [
        "",
        _CLOSING,
        "make: *** [Makefile:3: verify] Error 1\n",
        "make: *** [verify] Error 2\n",
        "make: *** [Makefile:3: verify] Error 124\n",
        f"{_RETRIED}{_CLOSING}",
        f"{_DOCS_PASSED}{_CLOSING}",
    ],
)
def test_the_line_of_the_verify_target_leaves_a_time_failure_as_it_is(
    tmp_path: Path, closing: str
) -> None:
    assert _check(tmp_path, f"{_TOO_SLOW}{closing}").only_time_failed


@pytest.mark.parametrize(
    "command", ["make -k verify", "make lint verify", "bin/ci", "make verify && make docs", "make"]
)
def test_only_a_plain_make_command_names_its_target(tmp_path: Path, command: str) -> None:
    assert not _check(tmp_path, f"{_TOO_SLOW}{_CLOSING}", command).only_time_failed


@pytest.mark.parametrize(
    "command", ["make -C sub verify", "make -Csub verify", "make --directory=sub verify"]
)
@pytest.mark.parametrize("other_target", ["", _OTHER_TARGET])
def test_a_command_may_name_the_folder_of_its_makefile(
    tmp_path: Path, command: str, other_target: str
) -> None:
    output = (
        f"make: Entering directory '/work/sub'\n{_TOO_SLOW}{other_target}{_CLOSING}"
        "make: Leaving directory '/work/sub'\n"
    )

    assert _check(tmp_path, output, command).only_time_failed is not bool(other_target)


@pytest.mark.parametrize(
    "command",
    [
        "make -C verify",
        "make -C sub lint verify",
        "make -C sub -k verify",
        "make -C a -C b verify",
        "make -C a; verify",
        "make -C a\nverify",
        "make\nverify",
        "make -C a&&b verify",
        "make -C $(pwd) verify",
    ],
)
def test_a_folder_without_one_plain_target_names_no_target(tmp_path: Path, command: str) -> None:
    assert not _check(tmp_path, f"{_TOO_SLOW}{_CLOSING}", command).only_time_failed


@pytest.mark.parametrize("signal", ["Terminated", "Killed", "Interrupt", "Hangup"])
@pytest.mark.parametrize("stopped_by_limit", [False, True])
def test_a_target_stopped_by_a_signal_is_no_real_failure(
    signal: str, stopped_by_limit: bool
) -> None:
    output = f"{_TOO_SLOW}make[1]: *** [Makefile:9: test] {signal}\nmake: *** [verify] {signal}\n"

    assert failed_on_time_only(
        output.splitlines(), stopped_by_limit=stopped_by_limit, command="make verify"
    )


def test_a_target_that_crashed_is_a_real_failure() -> None:
    output = f"{_TOO_SLOW}make: *** [Makefile:9: test] Segmentation fault\n"

    assert not failed_on_time_only(
        output.splitlines(), stopped_by_limit=True, command="make verify"
    )


def test_a_scenario_step_before_the_closing_line_is_no_failed_step(tmp_path: Path) -> None:
    step = "  Then Lint failed in 60.2s # steps/a.rb:3\n"
    output = f"Lint exceeded its 60 second timeout\n{step}{_CLOSING}    timed out after 60s\n"

    assert not _check(tmp_path, output).only_time_failed
