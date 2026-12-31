from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ralph.agents.completion_signals import (
    completion_signals_terminal,
    counting_refused_declaration,
    evaluate_completion,
)
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.protocol.env import MCP_SESSION_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.lifecycle import McpServerError, session_payload_json
from ralph.mcp.server.runtime_session import FileBackedSession, session_from_env
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.phases import oversized_binary_notice
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.policy.loader import load_policy
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

_DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
_LIMIT = 1000


_SPEC = """---
type: product_spec
schema_version: 1
---
## Title
- [T1] Spec
## Scope
- [S1] Scope
## Goals
- [G1] Goal
## Users
- [U1] Agents
## Success Criteria
- [C1] Submitted before the end
"""


def _session(session_id: str = "development-1", limit: int | None = _LIMIT) -> AgentSession:
    return AgentSession(
        session_id=session_id,
        run_id="run-1",
        drain="development",
        capabilities={"artifact.submit"},
        reviewed_binary_size_limit=limit,
    )


def _declare(root: Path, session: AgentSession | None = None) -> str | None:
    result = handle_declare_complete(session or _session(), FsWorkspace(root), {"summary": "done"})
    return result.content[0].text if result.is_error else None


def _binary(root: Path, name: str, size: int) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)


def test_the_agent_is_told_once_while_it_can_still_act(tmp_git_repo: Path) -> None:
    _binary(tmp_git_repo, "public/demo dir/avatar.glb", _LIMIT + 1)

    notice = _declare(tmp_git_repo)

    assert notice is not None
    assert "1 file too large: 'public/demo dir/avatar.glb' (1,001 bytes)" in notice
    assert "limit 1,000 bytes" in notice
    assert "Only the user may raise the limit" in notice
    assert not completion_signals_terminal(evaluate_completion(tmp_git_repo, run_id="run-1"))
    assert _declare(tmp_git_repo) is None
    assert completion_signals_terminal(evaluate_completion(tmp_git_repo, run_id="run-1"))
    assert _declare(tmp_git_repo, _session("development-2")) is not None


def test_an_agent_that_ends_after_the_notice_has_completed(tmp_git_repo: Path) -> None:
    _binary(tmp_git_repo, "avatar.glb", _LIMIT + 1)
    session = _session()
    session.required_artifact_type = "product_spec"
    submitted = handle_submit_md_artifact(
        session, FsWorkspace(tmp_git_repo), {"artifact_type": "product_spec", "content": _SPEC}
    )
    assert not submitted.is_error

    assert _declare(tmp_git_repo, session) is not None

    required = RequiredArtifact(
        phase="development",
        artifact_type="product_spec",
        artifact_path=".agent/artifacts/product_spec.md",
        markdown_path=None,
        normalizer=None,
    )
    working, ended = (
        completion_signals_terminal(
            evaluate(tmp_git_repo, required_artifact=required, run_id="run-1")
        )
        for evaluate in (evaluate_completion, counting_refused_declaration(evaluate_completion))
    )
    assert not working
    assert ended


@pytest.mark.parametrize("attribute", ["filter=lfs", "working-tree-encoding=UTF-16"])
def test_a_file_that_git_stores_in_another_form_is_left_to_the_review(
    tmp_git_repo: Path, attribute: str
) -> None:
    (tmp_git_repo / ".gitattributes").write_text(f"*.glb {attribute}\n", encoding="utf-8")
    _binary(tmp_git_repo, "avatar.glb", _LIMIT + 1)
    assert _declare(tmp_git_repo) is None

    _binary(tmp_git_repo, "plain.bin", _LIMIT + 1)
    notice = _declare(tmp_git_repo)
    assert notice is not None
    assert "1 file too large: 'plain.bin'" in notice


def test_only_a_binary_over_the_limit_that_would_be_committed_counts(tmp_git_repo: Path) -> None:
    _binary(tmp_git_repo, "small.bin", _LIMIT)
    _binary(tmp_git_repo, ".agent/raw/dump.bin", _LIMIT + 1)
    _binary(tmp_git_repo, "ignored/big.bin", _LIMIT + 1)
    (tmp_git_repo / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (tmp_git_repo / "long.txt").write_text("a" * (_LIMIT + 1), encoding="utf-8")

    assert _declare(tmp_git_repo) is None


def test_without_a_limit_nothing_is_checked(tmp_git_repo: Path) -> None:
    _binary(tmp_git_repo, "avatar.glb", _LIMIT + 1)

    assert _declare(tmp_git_repo, _session(limit=None)) is None


def test_a_git_that_does_not_answer_in_time_holds_nobody_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed: list[float | None] = []

    def slow_git(*args: object, options: object, **kwargs: object) -> object:
        allowed.append(getattr(options, "timeout", None))
        raise subprocess.TimeoutExpired("git", 2)

    monkeypatch.setattr(oversized_binary_notice, "run_git", slow_git)
    _binary(tmp_path, "avatar.glb", _LIMIT + 1)

    assert _declare(tmp_path) is None
    assert allowed == [2.0]


def test_a_folder_that_is_no_repository_holds_nobody_up(tmp_path: Path) -> None:
    _binary(tmp_path, "avatar.glb", _LIMIT + 1)

    assert _declare(tmp_path) is None


@pytest.mark.parametrize("limit", [_LIMIT, None])
def test_the_tool_server_learns_the_limit(tmp_path: Path, limit: int | None) -> None:
    payload = session_payload_json(_session(limit=limit))
    session_file = tmp_path / "session.json"
    session_file.write_text(payload, encoding="utf-8")

    from_file = FileBackedSession(session_file, workspace_root=tmp_path)
    from_env = session_from_env({str(MCP_SESSION_ENV): payload})

    assert from_file.reviewed_binary_size_limit == limit
    assert isinstance(from_env, AgentSession)
    assert from_env.reviewed_binary_size_limit == limit


@pytest.mark.parametrize(
    ("phase", "parallel_worker", "expected"),
    [("development", False, 4321), ("development", True, None), ("planning", False, None)],
)
def test_only_the_lead_of_a_reviewed_phase_gets_the_limit_of_the_review(
    tmp_path: Path, phase: str, parallel_worker: bool, expected: int | None
) -> None:
    bundle = load_policy(_DEFAULT_POLICY)
    review = bundle.pipeline.commit_review.model_copy(update={"binary_size_limit": 4321})
    bundle = bundle.model_copy(
        update={"pipeline": bundle.pipeline.model_copy(update={"commit_review": review})}
    )
    registry = MagicMock()
    registry.get.return_value = AgentConfig(cmd="dev")
    told: list[object] = []

    def bridge_factory(**kwargs: object) -> object:
        told.append(kwargs["reviewed_binary_size_limit"])
        raise McpServerError("stop here", restart_count=0, last_stage="spawn")

    execute_agent_effect(
        InvokeAgentEffect(agent_name="dev", phase=phase, prompt_file="PROMPT.md"),
        UnifiedConfig(),
        make_test_pipeline_deps(
            make_display_context(),
            bridge_factory=bridge_factory,
            registry_factory=lambda _config: registry,
        ),
        WorkspaceScope(tmp_path),
        display_context=make_display_context(),
        policy_bundle=bundle,
        parallel_worker=parallel_worker,
        attempt_finalizer=None,
    )

    assert told == [expected]
