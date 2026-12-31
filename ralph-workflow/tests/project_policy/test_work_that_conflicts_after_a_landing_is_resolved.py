from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.git.merge import unmerged_paths
from ralph.policy.loader import load_policy
from ralph.project_policy.cli_integration import LoadResult
from ralph.project_policy.round_landing import agent_round_landing
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.config.models import AgentConfig

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_DEFAULTS = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "--quiet", "-m", f"change {name}")


@pytest.fixture
def at_work(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    _git(root, "branch", "-M", "main")
    _commit(root, "app.txt", "base\n")
    _git(root, "checkout", "--quiet", "-b", "feature")
    _commit(root, "policy.txt", "round\n")
    _git(root, "checkout", "--quiet", "main")
    _commit(root, "app.txt", "from another run\n")
    _git(root, "checkout", "--quiet", "feature")
    (root / "app.txt").write_text("development\n", encoding="utf-8")
    return root


def test_the_policy_phase_resolves_work_that_conflicts_with_what_landed(at_work: Path) -> None:
    prompts: list[str] = []

    def _agent(_config: AgentConfig, prompt_file: str, **_options: object) -> Iterator[str]:
        prompts.append(Path(prompt_file).read_text(encoding="utf-8"))
        (at_work / "app.txt").write_text("from another run\ndevelopment\n", encoding="utf-8")
        return iter(("resolved",))

    config = UnifiedConfig.model_validate({"general": {}})
    bundle = load_policy(_DEFAULTS)
    context = make_display_context()
    deps = replace(make_test_pipeline_deps(context, policy_bundle=bundle), invoke_agent=_agent)
    scope = WorkspaceScope(root=str(at_work), allowed_roots=[str(at_work)])
    landing = agent_round_landing(
        load_result=LoadResult(config, scope, None, bundle, "run"),
        display=ParallelDisplay(context),
        display_context=context,
        pipeline_deps=deps,
    )

    landing(scope, config, frozenset({"app.txt"}))

    assert len(prompts) == 1
    assert "No rebase or merge is in progress" in prompts[0]
    assert unmerged_paths(at_work) == []
    assert (at_work / "app.txt").read_text(encoding="utf-8") == "from another run\ndevelopment\n"
    assert _git(at_work, "stash", "list") == ""
