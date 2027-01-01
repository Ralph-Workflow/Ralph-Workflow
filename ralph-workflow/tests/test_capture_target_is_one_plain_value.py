from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.project_policy import check_capture_command_fact
from ralph.project_policy.capture_failure_record import (
    capture_block_notice,
    check_recorded_capture_failure,
    report_capture_failure,
)
from ralph.prompts.developer import (
    DeveloperPromptInputs,
    prompt_developer_iteration_xml_with_context,
)
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.visual.policy_facts import (
    DESIGN_SYSTEM_POLICY_RELPATH,
    capture_command_problem,
    parse_policy_facts,
)
from ralph.workspace.memory import MemoryWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_PROSE_TARGET = "http://localhost:4004/ (the review route served by bin/dev; see config/routes.rb)"
_COMMAND = "python3 script/ralph_capture.py {target}"
_PROBLEM = "design_target must be one plain value"


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_developer_is_told_why_the_capture_command_failed": "a recorded failure now belongs to the declared capture command instead of the text of the whole policy file, so the test records it for the command its policy declares; every assertion is unchanged",
    "test_the_developer_is_told_of_a_capture_failure_without_a_reason": "a recorded failure now belongs to the declared capture command instead of the text of the whole policy file, so the test records it for the command its policy declares; every assertion is unchanged",
}


def _policy(target: str) -> str:
    return (
        "RALPH-FACT: design_capture_command: python3 script/ralph_capture.py {target}\n"
        f"RALPH-FACT: design_target: {target}\n"
        "RALPH-FACT: viewports: 375x812, 1440x900\n"
        "RALPH-FACT: themes: light, dark\n"
        "RALPH-FACT: states: default, empty, loading, error, overflow\n"
    )


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    yield seen
    logger.remove(sink)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    policy = tmp_path / DESIGN_SYSTEM_POLICY_RELPATH
    policy.parent.mkdir(parents=True)
    policy.write_text(_policy(_PROSE_TARGET), encoding="utf-8")
    return tmp_path


def _carried(root: Path) -> MemoryWorkspace:
    workspace = MemoryWorkspace()
    for path in root.rglob("*"):
        if path.is_file():
            workspace.write(str(path.relative_to(root)), path.read_text(encoding="utf-8"))
    return workspace


def test_readiness_reports_a_target_followed_by_prose() -> None:
    (finding,) = check_capture_command_fact(
        _policy(_PROSE_TARGET), DESIGN_SYSTEM_POLICY_RELPATH, "design-system-policy.md"
    )

    assert "design_target" in finding.missing_evidence
    assert "(the review route" in finding.missing_evidence
    assert "`design_target:`" in finding.required_outcome


def test_prose_behind_the_target_does_not_start_remediation() -> None:
    (finding,) = check_capture_command_fact(
        _policy(_PROSE_TARGET), DESIGN_SYSTEM_POLICY_RELPATH, "design-system-policy.md"
    )

    assert finding.blocking is False


@pytest.mark.parametrize(
    ("right", "wrong", "evidence"),
    [
        ("1440x900", "wide", "wide"),
        ("default, empty, loading, error, overflow", "default", "states"),
        ("default, empty", "normal, empty", "missing required states ['default']"),
    ],
)
def test_another_wrong_fact_is_still_blocking_beside_a_target_with_prose(
    right: str, wrong: str, evidence: str
) -> None:
    policy = _policy(_PROSE_TARGET).replace(right, wrong)

    (finding,) = check_capture_command_fact(
        policy, DESIGN_SYSTEM_POLICY_RELPATH, "design-system-policy.md"
    )

    assert finding.blocking is True
    assert evidence in finding.missing_evidence


def test_a_failure_the_prose_caused_under_an_older_build_starts_no_remediation(root: Path) -> None:
    report_capture_failure(root, "python3 script/ralph_capture.py {target}", "unrecognized: (the")

    assert check_recorded_capture_failure(_carried(root)) == []


@pytest.mark.parametrize("quote", ["'", '"'])
def test_one_pair_of_quotes_around_the_target_is_not_part_of_it(quote: str) -> None:
    policy = _policy(f"{quote}http://h/a page{quote}")

    assert capture_command_problem(policy) is None
    assert parse_policy_facts(policy).target == "http://h/a page"


def test_quotes_that_do_not_enclose_the_whole_target_are_kept() -> None:
    assert capture_command_problem(_policy('"http://h/" or "http://i/"')) is not None


@pytest.mark.parametrize("target", ["/", "http://localhost:4004/a?b=1&c=2", "web/index.html"])
def test_a_plain_target_is_accepted(target: str) -> None:
    assert capture_command_problem(_policy(target)) is None


@pytest.mark.parametrize("command", ["", "python3 script/ralph_capture.py {target}"])
def test_the_same_capture_error_is_reported_once(
    root: Path, warnings: list[str], command: str
) -> None:
    for _attempt in range(3):
        report_capture_failure(root, command, _PROBLEM)

    (warning,) = warnings
    assert _PROBLEM in warning
    assert DESIGN_SYSTEM_POLICY_RELPATH in warning


def test_an_error_under_a_changed_policy_is_reported_again(root: Path, warnings: list[str]) -> None:
    report_capture_failure(root, "", _PROBLEM)
    (root / DESIGN_SYSTEM_POLICY_RELPATH).write_text(_policy("a b"), encoding="utf-8")
    report_capture_failure(root, "", _PROBLEM)

    assert len(warnings) == 2


def test_an_error_readiness_finds_by_itself_is_not_found_twice(root: Path) -> None:
    report_capture_failure(root, "", _PROBLEM)

    assert check_recorded_capture_failure(_carried(root)) == []


def _traceback(cause: str) -> str:
    frames = "".join(f'  File "capture.py", line {line}, in step\n' for line in range(80))
    return f"renderer exited with returncode=1: Traceback:\n{frames}{cause}"


def test_a_new_cause_at_the_end_of_a_long_traceback_is_reported(
    root: Path, warnings: list[str]
) -> None:
    for cause in ("OSError: port 3000 is taken", "OSError: Chrome is missing"):
        report_capture_failure(root, "capture", _traceback(cause))
        report_capture_failure(root, "capture", _traceback(cause))

    first, second = warnings
    assert "port 3000 is taken" in first
    assert "Chrome is missing" in second


def _developer_prompt(workspace: MemoryWorkspace, template: str) -> str:
    return prompt_developer_iteration_xml_with_context(
        context=TemplateContext.default(),
        inputs=DeveloperPromptInputs(prompt_content="Build it", plan_content="### [S-1] Build it"),
        workspace=workspace,
        session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
        template_name=template,
    )


@pytest.fixture(params=["developer_iteration.jinja", "developer_iteration_continuation.jinja"])
def template(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def test_the_developer_is_told_which_policy_line_blocks_the_capture(
    root: Path, template: str
) -> None:
    prompt = _developer_prompt(_carried(root), template)

    (line,) = (line for line in prompt.splitlines() if "Visual capture is blocked" in line)
    assert "(the review route" in line
    assert "`RALPH-FACT: design_target:`" in line
    assert DESIGN_SYSTEM_POLICY_RELPATH in line


@pytest.mark.parametrize(
    ("right", "wrong", "fact"),
    [
        ("python3 script/ralph_capture.py {target}", "make a; b", "design_capture_command"),
        ("375x812, 1440x900", "375x812, wide", "viewports"),
        ("default, empty", "empty", "states"),
    ],
)
def test_the_developer_is_told_the_line_that_is_wrong(right: str, wrong: str, fact: str) -> None:
    workspace = MemoryWorkspace()
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, _policy("/").replace(right, wrong))

    assert f"`RALPH-FACT: {fact}:`" in capture_block_notice(workspace)


def test_the_developer_is_told_why_the_capture_command_failed(root: Path, template: str) -> None:
    (root / DESIGN_SYSTEM_POLICY_RELPATH).write_text(_policy("/"), encoding="utf-8")
    report_capture_failure(root, _COMMAND, _traceback("OSError: Chrome is missing"))

    prompt = _developer_prompt(_carried(root), template)

    (line,) = (line for line in prompt.splitlines() if "Visual capture is blocked" in line)
    assert "OSError: Chrome is missing" in line
    assert "`RALPH-FACT: design_capture_command:`" in line


@pytest.mark.parametrize("policy", [None, _policy("/"), "# Design system\n"])
def test_the_developer_is_told_nothing_when_no_capture_is_blocked(
    template: str, policy: str | None
) -> None:
    workspace = MemoryWorkspace()
    if policy is not None:
        workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy)

    assert "Visual capture is blocked" not in _developer_prompt(workspace, template)


@pytest.mark.parametrize("reason", ["", " \n "])
def test_the_developer_is_told_of_a_capture_failure_without_a_reason(
    root: Path, reason: str
) -> None:
    (root / DESIGN_SYSTEM_POLICY_RELPATH).write_text(_policy("/"), encoding="utf-8")
    report_capture_failure(root, _COMMAND, reason)

    assert "gave no reason" in capture_block_notice(_carried(root))
