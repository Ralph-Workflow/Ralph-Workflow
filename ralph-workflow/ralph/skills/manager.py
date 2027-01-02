from __future__ import annotations

import importlib.metadata
import sys
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger as _logger

from ralph.config.mcp_loader import McpConfigError, load_mcp_config
from ralph.git.operations import create_commit
from ralph.git.scoped_auto_commit import ScopedCommitStatus
from ralph.program_name import started_program_name
from ralph.skills._auto_commit import commit_skill_writes
from ralph.skills._baseline_problem import BaselineProblem, reinstall_command
from ralph.skills._capability_entry import CapabilityEntry
from ralph.skills._capability_state import CapabilityState
from ralph.skills._capability_status import CapabilityStatus
from ralph.skills._docs_mcp_probe import is_supported_docs_mcp_url, probe_docs_mcp
from ralph.skills._installer import (
    check_skills_update_available,
    install_baseline_skills,
    install_project_baseline_skills_with_diff,
    outdated_skill_root,
)
from ralph.skills._recheck_policy import DEFAULT_POLICY, RecheckPolicy, needs_recheck
from ralph.skills._state_store import (
    load_capability_state,
    read_capability_state,
    update_capability_state,
)
from ralph.workspace.scope import resolve_workspace_scope

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import TracebackType


def _now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _get_ralph_version() -> str:
    try:
        return importlib.metadata.version("ralph-workflow")
    except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
        return ""


def _find_configured_docs_mcp_url(workspace_root: Path | None = None) -> str | None:
    try:
        scope = (
            resolve_workspace_scope(workspace_root) if workspace_root else resolve_workspace_scope()
        )
        mcp_config = load_mcp_config(workspace_scope=scope)
    except (McpConfigError, OSError, ValueError, RuntimeError):
        return None
    for server in mcp_config.mcp_servers.values():
        if server.url and is_supported_docs_mcp_url(server.url):
            return server.url
    return None


class _ImportAttempt:
    def __init__(self) -> None:
        self.failure = ""

    def __enter__(self) -> _ImportAttempt:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        fault: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        del traceback
        if kind is None or not issubclass(kind, Exception):
            return False
        printable = "".join(char if char.isprintable() else " " for char in str(fault))
        said = " ".join(printable.split())
        clear = said and issubclass(kind, ImportError)
        self.failure = said if clear else f"{kind.__name__}: {said}".rstrip(": ")
        return True


def _import_failure(module: str, attribute: str) -> str:
    with _ImportAttempt() as attempt:
        getattr(import_module(module), attribute)
    return attempt.failure


def _web_search_failure() -> str:
    return _import_failure("ddgs", "DDGS")


def _visit_url_failure() -> str:
    return _import_failure("ralph.mcp.webvisit.extractor", "HTMLParser")


def _web_search_is_available() -> bool:
    return not _web_search_failure()


def _visit_url_is_available() -> bool:
    return not _visit_url_failure()


def _checked_entry(*, works: bool, failed: CapabilityStatus, version: str) -> CapabilityEntry:
    return CapabilityEntry(
        status=CapabilityStatus.INSTALLED_HEALTHY if works else failed,
        last_check_ok_iso=_now_iso() if works else "",
        last_check_fail_iso="" if works else _now_iso(),
        ralph_version=version,
        installation=sys.prefix,
    )


def _skills_problem(entry: CapabilityEntry) -> BaselineProblem | None:
    if entry.status == CapabilityStatus.INSTALLED_HEALTHY:
        return None
    if entry.status == CapabilityStatus.NEEDS_REPAIR:
        reason = "their last installation failed"
    elif entry.status == CapabilityStatus.NOT_INSTALLED:
        reason = "they are not installed"
    else:
        reason = f"they are recorded as {entry.status.value}"
    return BaselineProblem(
        capability="skills",
        fault=f"Skills do not work: {reason}",
        repair=f"{started_program_name()} --force-init-skills",
    )


class SkillManager:
    def __init__(
        self,
        state_path: Path | None = None,
        policy: RecheckPolicy = DEFAULT_POLICY,
    ) -> None:
        self._state_path = state_path
        self._policy = policy

    def _load_state(self) -> CapabilityState:
        return load_capability_state(self._state_path)

    def _update_state(
        self, updates: Mapping[str, object], *, replace_unreadable: bool = False
    ) -> CapabilityState:
        return update_capability_state(
            updates, self._state_path, replace_unreadable=replace_unreadable
        )

    def ensure_baseline_capabilities(
        self, *, workspace_root: Path
    ) -> tuple[CapabilityState, list[str]]:
        current_version = _get_ralph_version()

        skills_entry, failures = install_baseline_skills()
        if failures:
            skills_entry = CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            )

        docs_mcp_url = _find_configured_docs_mcp_url(workspace_root)
        if docs_mcp_url:
            reachable = probe_docs_mcp(docs_mcp_url)
            docs_mcp_entry = CapabilityEntry(
                status=(
                    CapabilityStatus.INSTALLED_HEALTHY
                    if reachable
                    else CapabilityStatus.CONFIGURED_UNREACHABLE
                ),
                last_check_ok_iso=_now_iso() if reachable else "",
                last_check_fail_iso="" if reachable else _now_iso(),
            )
        else:
            docs_mcp_entry = CapabilityEntry(status=CapabilityStatus.NOT_INSTALLED)

        web_search_entry = _checked_entry(
            works=_web_search_is_available(),
            failed=CapabilityStatus.INSTALLED_DEGRADED,
            version=current_version,
        )
        visit_url_entry = _checked_entry(
            works=_visit_url_is_available(),
            failed=CapabilityStatus.NEEDS_REPAIR,
            version=current_version,
        )

        updated = self._update_state(
            {
                "web_search": web_search_entry,
                "visit_url": visit_url_entry,
                "docs_mcp": docs_mcp_entry,
                "skills": skills_entry,
            },
            replace_unreadable=True,
        )
        return updated, failures

    def check_baseline_health(self) -> list[BaselineProblem]:
        recorded = read_capability_state(self._state_path)
        state = recorded or CapabilityState()
        version = _get_ralph_version()
        problems: list[BaselineProblem] = []
        updates: dict[str, object] = {}
        for field, entry, failure_of, failed, capability, fault, packages in (
            (
                "web_search",
                state.web_search,
                _web_search_failure,
                CapabilityStatus.INSTALLED_DEGRADED,
                "web search",
                "Web search does not work",
                ("ddgs",),
            ),
            (
                "visit_url",
                state.visit_url,
                _visit_url_failure,
                CapabilityStatus.NEEDS_REPAIR,
                "page retrieval",
                "Page retrieval (visit_url) does not work",
                ("selectolax", "readability-lxml"),
            ),
        ):
            if (
                entry.status == CapabilityStatus.INSTALLED_HEALTHY
                and entry.ralph_version == version
                and entry.installation == sys.prefix
            ):
                continue
            failure = failure_of()
            updates[field] = _checked_entry(works=not failure, failed=failed, version=version)
            if failure:
                problems.append(
                    BaselineProblem(capability, f"{fault}: {failure}", reinstall_command(packages))
                )
        if updates:
            try:
                self._update_state(updates)
            except OSError as exc:
                _logger.debug("The capability check could not be saved: {}", exc)
        skills_problem = _skills_problem(state.skills) if recorded is not None else None
        return [*problems, skills_problem] if skills_problem else problems

    def reinstall_baseline_skills(self, workspace_root: Path) -> tuple[CapabilityState, list[str]]:
        try:
            user_entry, user_failures = install_baseline_skills(replace_newer=True)
            project_outcome = install_project_baseline_skills_with_diff(
                workspace_root, replace_newer=True
            )
            project_entry = project_outcome.entry
            project_failures = project_outcome.failures
            if project_outcome.written_paths:
                try:
                    result = commit_skill_writes(
                        workspace_root,
                        written_paths=project_outcome.written_paths,
                        pre_contents=project_outcome.pre_contents,
                        create_commit_fn=create_commit,
                        intentional_transitions=project_outcome.intentional_transitions,
                    )
                    if result.status is ScopedCommitStatus.FAILED:
                        _logger.warning(
                            "Skill auto-commit during --force-init-skills failed (non-fatal): {}",
                            result.error,
                        )
                except (OSError, RuntimeError, ValueError) as exc:
                    _logger.warning(
                        "Skill auto-commit during --force-init-skills raised (non-fatal): {}",
                        exc,
                    )
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
            return self._load_state(), ["reinstall-exception"]

        merged_failures: list[str] = list(user_failures) + list(project_failures)

        def _rank(status: CapabilityStatus) -> int:
            order: dict[CapabilityStatus, int] = {
                CapabilityStatus.NEEDS_REPAIR: 5,
                CapabilityStatus.INSTALLED_DEGRADED: 4,
                CapabilityStatus.INSTALLED_OUTDATED: 3,
                CapabilityStatus.CONFIGURED_UNREACHABLE: 2,
                CapabilityStatus.INSTALLED_HEALTHY: 1,
                CapabilityStatus.NOT_INSTALLED: 0,
            }
            return order.get(status, 0)

        worst = (
            user_entry.status
            if _rank(user_entry.status) >= _rank(project_entry.status)
            else project_entry.status
        )
        now_iso = _now_iso()
        if worst == CapabilityStatus.NEEDS_REPAIR:
            merged_entry = CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=now_iso,
            )
        else:
            merged_entry = CapabilityEntry(
                status=CapabilityStatus.INSTALLED_HEALTHY,
                last_check_ok_iso=now_iso,
            )

        updated = self._update_state({"skills": merged_entry}, replace_unreadable=True)
        return updated, merged_failures

    def check_skills_for_updates(self) -> bool:
        state = self._load_state()
        entry = state.skills
        if not needs_recheck(entry, self._policy):
            return entry.update_available

        update_available = check_skills_update_available()
        now_iso = _now_iso()
        if update_available:
            updated_entry = entry.model_copy(
                update={
                    "update_available": True,
                    "last_check_ok_iso": now_iso,
                }
            )
        else:
            updated_entry = entry.model_copy(
                update={
                    "status": CapabilityStatus.INSTALLED_HEALTHY,
                    "update_available": False,
                    "last_check_ok_iso": now_iso,
                    "last_check_fail_iso": "",
                }
            )
        self._update_state({"skills": updated_entry})
        return update_available

    def outdated_skills_to_mention(self) -> Path | None:
        outdated = outdated_skill_root()
        shown_for = f"{_get_ralph_version()} {Path.home()}"
        if outdated is None or self._load_state().skills_hint_shown_for == shown_for:
            return None
        try:
            self._update_state({"skills_hint_shown_for": shown_for})
        except OSError as exc:
            _logger.debug("The hint about outdated skills could not be noted: {}", exc)
        return outdated

    def get_docs_mcp_available(self, *, workspace_root: Path) -> bool:
        state = self._load_state()
        entry = state.docs_mcp
        if not needs_recheck(entry, self._policy):
            return entry.status == CapabilityStatus.INSTALLED_HEALTHY

        docs_mcp_url = _find_configured_docs_mcp_url(workspace_root)
        if not docs_mcp_url:
            updated_entry = CapabilityEntry(status=CapabilityStatus.NOT_INSTALLED)
            self._update_state({"docs_mcp": updated_entry})
            return False

        reachable = probe_docs_mcp(docs_mcp_url)
        updated_entry = CapabilityEntry(
            status=(
                CapabilityStatus.INSTALLED_HEALTHY
                if reachable
                else CapabilityStatus.CONFIGURED_UNREACHABLE
            ),
            last_check_ok_iso=_now_iso() if reachable else "",
            last_check_fail_iso="" if reachable else _now_iso(),
        )
        self._update_state({"docs_mcp": updated_entry})
        return reachable


__all__ = ["SkillManager"]
