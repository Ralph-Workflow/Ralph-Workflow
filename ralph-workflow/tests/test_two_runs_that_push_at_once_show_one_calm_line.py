from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import remote_push
from ralph.git.git_run_result import GitRunResult
from ralph.git.remote_push import PushResult, PushStatus, push_branch_to_single_remote
from ralph.pipeline.auto_integrate_remote_push import (
    PUSH_RETRY_DELAYS_SECONDS,
    push_target_after_landing,
    reconcile_after_rejected_push,
)
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_LOCAL_AHEAD,
    REFRESH_NO_REMOTE,
    REFRESH_UNREACHABLE,
)
from ralph.pipeline.rebase_state import RebaseState
from ralph.process.manager import (
    ProcessEvent,
    ProcessRecord,
    ProcessStatus,
    loguru_event_listener,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

pytestmark = pytest.mark.usefixtures("instant_push_retries")

_REPO = Path("/repo")
_CALM = "main moved on origin while pushing; trying again"
_REFS = "refs/heads/main:refs/heads/main"
_OTHER_RUN_WAS_FASTER = (
    "[remote rejected] (cannot lock ref 'refs/heads/main': is at fc41c3c68 but expected 62c81f1ff)"
)
_BRANCH_JUST_CREATED = (
    "[remote rejected] (cannot lock ref 'refs/heads/main': reference already exists)"
)
_FETCH_FIRST = "[rejected] (fetch first)"
_SIGN_IN = "git@github.com: Permission denied (publickey)."
_NETWORK = "ssh: Could not resolve hostname github.com"
_HOOK = "[remote rejected] (pre-receive hook declined)"
_HOOK_WORDS = "remote: main is at fc41c3c68 but expected 62c81f1ff, fetch first (non-fast-forward)"


@pytest.fixture
def lines() -> Iterator[list[tuple[str, str]]]:
    seen: list[tuple[str, str]] = []
    sink = logger.add(
        lambda message: seen.append((message.record["level"].name, message.record["message"])),
        level="DEBUG",
        filter=lambda record: str(record["name"]).endswith("remote_push"),
    )
    yield seen
    logger.remove(sink)


def _shown(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [line for line in lines if line[0] != "DEBUG"]


_STATUS = {
    _FETCH_FIRST: PushStatus.NON_FAST_FORWARD,
    _SIGN_IN: PushStatus.AUTH_FAILED,
    _HOOK: PushStatus.HOOK_REJECTED,
}
_RACES = {_OTHER_RUN_WAS_FASTER, _BRANCH_JUST_CREATED, _FETCH_FIRST}


def _refuse(detail: str) -> PushResult:
    status = _STATUS.get(detail, PushStatus.UNREACHABLE)
    return PushResult(status, "origin", "main", detail, lost_race=detail in _RACES)


class _Remote:
    def __init__(self, answers: Sequence[str | None], refresh: str = REFRESH_LOCAL_AHEAD) -> None:
        self._answers = list(answers)
        self._refresh = refresh
        self.pushes = 0

    def refresh_target(
        self, repo_root: Path, target: str, *, timeout_seconds: float, remote: str
    ) -> str:
        del repo_root, target, timeout_seconds, remote
        return self._refresh

    def observe_remote_sha(self, repo_root: Path, target: str, *, remote: str) -> str | None:
        del repo_root, target, remote
        return None

    def push_branch(
        self, repo_root: Path, branch: str, *, remote: str, timeout_seconds: float
    ) -> PushResult:
        del repo_root, timeout_seconds
        answer = self._answers[min(self.pushes, len(self._answers) - 1)]
        self.pushes += 1
        return PushResult(PushStatus.PUSHED, remote, branch) if answer is None else _refuse(answer)


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_remote_enabled": True, "auto_integrate_remote": "origin"}}
    )


def _landed() -> RebaseState:
    return RebaseState(last_action="rebased", last_target="main", fast_forwarded=True)


def _land(remote: _Remote) -> RebaseState:
    return push_target_after_landing(_config(), _REPO, "main", _landed(), remote_client=remote)


def _reconcile(remote: _Remote) -> RebaseState:
    return reconcile_after_rejected_push(_config(), _REPO, "main", _landed(), remote_client=remote)


@pytest.mark.parametrize("races", [1, 3])
@pytest.mark.parametrize("answer", [_OTHER_RUN_WAS_FASTER, _BRANCH_JUST_CREATED])
def test_a_lost_race_that_the_retry_settles_is_one_calm_line(
    lines: list[tuple[str, str]], races: int, answer: str
) -> None:
    remote = _Remote([answer] * races + [None])

    assert _land(remote).last_push_status == "pushed"

    assert remote.pushes == races + 1
    assert _shown(lines) == [("INFO", _CALM)]


def test_a_lost_race_that_leads_to_a_reconcile_is_one_calm_line(
    lines: list[tuple[str, str]],
) -> None:
    remote = _Remote([_OTHER_RUN_WAS_FASTER, _FETCH_FIRST, None])

    assert _land(remote).last_push_status == "non_fast_forward"
    assert _reconcile(remote).last_push_status == "pushed"

    assert remote.pushes == 3
    assert _shown(lines) == [("INFO", _CALM)]


def test_a_race_lost_every_time_ends_in_one_warning(lines: list[tuple[str, str]]) -> None:
    remote = _Remote([_OTHER_RUN_WAS_FASTER])

    _land(remote)

    assert remote.pushes == 1 + len(PUSH_RETRY_DELAYS_SECONDS)
    calm, (level, warning) = _shown(lines)
    assert calm == ("INFO", _CALM)
    assert level == "WARNING"
    assert "still unpublished on 'origin'" in warning
    assert "main kept moving" in warning
    assert "cannot lock ref" not in warning


def test_a_reconcile_that_uses_up_its_attempts_ends_in_one_warning(
    lines: list[tuple[str, str]],
) -> None:
    remote = _Remote([_FETCH_FIRST])

    _reconcile(remote)

    assert remote.pushes == 3
    calm, (level, warning) = _shown(lines)
    assert calm == ("INFO", _CALM)
    assert level == "WARNING"
    assert "still unpublished on 'origin' after 3 attempt(s)" in warning
    assert "main kept moving" in warning


@pytest.mark.parametrize("answer", [_SIGN_IN, _HOOK])
@pytest.mark.parametrize("push", [_land, _reconcile])
def test_a_push_refused_for_another_reason_is_a_warning_with_the_reason(
    lines: list[tuple[str, str]], push: Callable[[_Remote], RebaseState], answer: str
) -> None:
    push(_Remote([answer]))

    [(level, warning)] = _shown(lines)
    assert level == "WARNING"
    assert answer in warning


def test_a_network_failure_still_warns_before_every_retry(lines: list[tuple[str, str]]) -> None:
    _land(_Remote([_NETWORK, None]))

    [(level, warning)] = _shown(lines)
    assert level == "WARNING"
    assert _NETWORK in warning
    assert "retry 1 of 5" in warning


def test_a_remote_that_cannot_be_fetched_is_named_in_the_final_warning(
    lines: list[tuple[str, str]],
) -> None:
    _reconcile(_Remote([None], refresh=REFRESH_UNREACHABLE))

    [(level, warning)] = _shown(lines)
    assert level == "WARNING"
    assert "remote unreachable" in warning


def test_a_reconcile_names_every_cause_it_met(lines: list[tuple[str, str]]) -> None:
    _reconcile(_Remote([_HOOK, _FETCH_FIRST, _FETCH_FIRST]))

    assert [level for level, _ in _shown(lines)] == ["INFO", "WARNING"]
    assert _HOOK in _shown(lines)[-1][1]
    assert "main kept moving" in _shown(lines)[-1][1]


def test_a_reconcile_that_stops_early_warns_with_the_cause(lines: list[tuple[str, str]]) -> None:
    remote = _Remote([_FETCH_FIRST], refresh=REFRESH_NO_REMOTE)

    _reconcile(remote)

    assert remote.pushes == 0
    [(level, warning)] = _shown(lines)
    assert level == "WARNING"
    assert "remote 'origin' not configured" in warning


def test_a_refusal_that_is_not_proven_to_be_a_race_is_a_warning(
    lines: list[tuple[str, str]],
) -> None:
    class _Unproven(_Remote):
        def push_branch(
            self, repo_root: Path, branch: str, *, remote: str, timeout_seconds: float
        ) -> PushResult:
            del repo_root, timeout_seconds
            return PushResult(PushStatus.NON_FAST_FORWARD, remote, branch, "no idea why")

    _land(_Unproven([None]))

    [(level, warning)] = _shown(lines)
    assert level == "WARNING"
    assert "no idea why" in warning


@pytest.mark.parametrize(
    ("answer", "words", "status", "lost_race"),
    [
        (_OTHER_RUN_WAS_FASTER, "", PushStatus.UNREACHABLE, True),
        (_BRANCH_JUST_CREATED, "", PushStatus.UNREACHABLE, True),
        ("[remote rejected] (incorrect old value provided)", "", PushStatus.UNREACHABLE, True),
        (_FETCH_FIRST, "", PushStatus.NON_FAST_FORWARD, True),
        ("[rejected] (non-fast-forward)", "", PushStatus.NON_FAST_FORWARD, True),
        (_HOOK, _HOOK_WORDS, PushStatus.HOOK_REJECTED, False),
        ("[remote rejected] (hook declined)", _HOOK_WORDS, PushStatus.HOOK_REJECTED, False),
        ("[remote rejected] (failed to update ref)", _HOOK_WORDS, PushStatus.UNREACHABLE, False),
        ("[remote rejected] (unpacker error)", _HOOK_WORDS, PushStatus.UNREACHABLE, False),
        (None, _HOOK_WORDS, PushStatus.UNREACHABLE, False),
        (None, _SIGN_IN, PushStatus.AUTH_FAILED, False),
    ],
)
def test_only_the_answer_for_the_ref_itself_proves_a_race(
    lines: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    answer: str | None,
    words: str,
    status: PushStatus,
    lost_race: bool,
) -> None:
    porcelain = "" if answer is None else f"To github.com:x/y.git\n!\t{_REFS}\t{answer}\nDone\n"

    def _git(args: Sequence[str], **_kwargs: object) -> GitRunResult:
        if "push" in args:
            return GitRunResult(args=tuple(args), returncode=1, stdout=porcelain, stderr=words)
        unchanged = "fc41c3c68\trefs/heads/main\n" if "ls-remote" in args else "origin\n"
        return GitRunResult(args=tuple(args), returncode=0, stdout=unchanged, stderr="")

    monkeypatch.setattr(remote_push, "run_git", _git)
    monkeypatch.setattr(remote_push, "branch_sha", lambda *_args: "62c81f1ff")

    result = push_branch_to_single_remote(_REPO, "main", remote="origin")

    assert (result.status, result.lost_race) == (status, lost_race)
    assert _shown(lines) == []
    assert any((answer or words) in message for _, message in lines)


@pytest.mark.parametrize(("returncode", "level"), [(1, "DEBUG"), (128, "WARNING")])
def test_a_refused_push_is_not_also_reported_as_a_failed_process(
    returncode: int, level: str
) -> None:
    levels: list[str] = []
    now = datetime.now(tz=UTC)
    record = ProcessRecord(
        pid=4242,
        pgid=4242,
        command=("git", "push", "--", "origin", "main"),
        cwd=None,
        started_at=now,
        status=ProcessStatus.EXITED,
        returncode=returncode,
        label="git-push-to-origin",
    )
    sink = logger.add(lambda message: levels.append(message.record["level"].name), level="DEBUG")

    loguru_event_listener(ProcessEvent(record, ProcessStatus.RUNNING, ProcessStatus.EXITED, now))

    logger.remove(sink)
    assert levels == [level]
