from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import Actor, Repo
from loguru import logger

from ralph.config.bootstrap import auto_seed_default_git_exclude, auto_seed_default_gitignore
from ralph.config.models import UnifiedConfig
from ralph.git.operations import list_changed_paths
from ralph.git.proposal_seal import (
    ProposalPreflightError,
    Seal,
    diff_tree,
    is_the_approved_change,
    preflight,
    rollback,
    seal_pending,
)
from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.mcp.tools.git_read import (
    GIT_DIFF_READ_CAPABILITY,
    GIT_STATUS_READ_CAPABILITY,
    handle_git_diff,
    handle_git_show,
    handle_git_status,
)
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewLoopback,
    CommitReviewRejected,
    TripwireThresholds,
    evaluate_tripwires,
)
from ralph.phases.required_artifacts import read_validation_retry_hint, retry_hint_path
from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_FAST_FORWARDED,
    attempt_catchup_fast_forward,
)
from ralph.pipeline.commit_executor import execute_commit_effect, get_last_commit_error
from ralph.pipeline.effect_router import determine_effect_from_policy, is_empty_commit_phase
from ralph.pipeline.effects import CommitEffect, CommitReviewRejectEffect, InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.rebase_state import RebaseOutcomeKind, RebaseState
from ralph.pipeline.reducer import reduce
from ralph.pipeline.run_loop import resolve_initial_state
from ralph.pipeline.runner import execute_effect_with_optional_display, execute_pending_rollback
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.prompts.commit_review import commit_review_diff, render_commit_review_prompt
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.types import SessionCapabilities
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from ralph.mcp.tools.coordination import ToolResult
    from ralph.policy.models import PipelinePolicy, PolicyBundle

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_rejection_reason_and_proposal_ref_reach_the_next_developer_prompt": (
        "the prompt no longer suggests `git checkout <ref> -- .`, which overwrites the whole "
        "worktree and which the exec tool refuses; it names the reading command instead"
    ),
    "test_an_approved_review_reaches_the_commit_while_the_publication_gate_holds_the_run_commits": (
        "user requirement: the publication gate never blocks or delays a landing, so it never "
        "holds the run's commits and the held-review case no longer exists"
    ),
    "rollback_pending at the rejection ceiling and after the cycle timebox": (
        "PRODUCT_CRITERIA outcome 6 requires terminal rejection to retain the saved "
        "proposal without another reset, so rollback_pending must be false while "
        "rollback_ref remains the saved proposal ref; normal under-limit rejections "
        "still request rollback"
    ),
}

pytestmark = [pytest.mark.timeout_seconds(10), pytest.mark.required_auto_integrate_e2e]

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"


def _bundle() -> PolicyBundle:
    return load_policy(_DEFAULTS_DIR)


def _policy() -> PipelinePolicy:
    return _bundle().pipeline


def _init_repo(tmp_path: Path) -> Repo:
    repo = Repo.init(tmp_path)
    repo.config_writer().set_value("user", "name", "Gate Test").release()
    repo.config_writer().set_value("user", "email", "gate@example.com").release()
    actor = Actor("Gate Test", "gate@example.com")
    tracked_file = tmp_path / "app.py"
    tracked_file.write_text("print('hello')", encoding="utf-8")
    auto_seed_default_git_exclude(tmp_path)
    repo.index.add(["app.py"])
    repo.index.commit("initial commit", author=actor, committer=actor)
    return repo


@pytest.fixture(scope="module")
def _repo_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    template_root = tmp_path_factory.mktemp("commit-review-gate-template")
    _init_repo(template_root)
    return template_root


@pytest.fixture
def init_repo(_repo_template: Path) -> Callable[[Path], Repo]:

    def _materialize(path: Path) -> Repo:
        shutil.copytree(_repo_template, path, dirs_exist_ok=True)
        return Repo(path)

    return _materialize


def _create_commit_message_artifact(repo_root: Path, message: str = "feat: good change") -> Path:
    artifact = repo_root / ".agent" / "artifacts" / "commit_message.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(
        f"---\ntype: commit\nsubject: {message}\n---\n",
        encoding="utf-8",
    )
    return artifact


def _bundle_with_retention(retention: int) -> PolicyBundle:
    bundle = _bundle()
    commit_review = bundle.pipeline.commit_review.model_copy(
        update={"proposal_retention": retention}
    )
    pipeline = bundle.pipeline.model_copy(update={"commit_review": commit_review})
    return bundle.model_copy(update={"pipeline": pipeline})


def test_commit_review_gate_approve_creates_sha_bound_commit_and_retains_the_proposal(
    tmp_path: Path,
    init_repo: Callable[[Path], Repo],
) -> None:
    policy = _policy()
    repo = init_repo(tmp_path)

    code_file = tmp_path / "app.py"
    code_file.write_text("print('hello, approved world!')", encoding="utf-8")

    seal = seal_pending(tmp_path, run_id="run-100", iteration="0")
    assert seal.tree_sha is not None
    preflight(tmp_path, seal.ref)

    state = PipelineState(
        phase="development_commit_review",
        commit_review_rejections=0,
    )
    event = CommitReviewApproved(tree_sha=seal.tree_sha)
    next_state, _ = reduce(state, event, policy)

    assert next_state.phase == "development_commit"
    assert next_state.approved_tree_sha == seal.tree_sha

    msg_path = _create_commit_message_artifact(tmp_path, "feat: approved work")
    commit_effect = CommitEffect(
        message_file=str(msg_path),
        expected_tree_sha=next_state.approved_tree_sha,
    )
    commit_event = execute_commit_effect(
        commit_effect,
        tmp_path,
        branch=repo.active_branch.name,
    )
    assert commit_event == PipelineEvent.COMMIT_SUCCESS

    repo = Repo(tmp_path)
    assert repo.head.commit.message.splitlines()[0] == "feat: approved work"

    preflight(tmp_path, seal.ref)


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _checkout_beside_main(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> tuple[Path, Path, Repo]:
    main_root = tmp_path / "main"
    main_root.mkdir()
    main = init_repo(main_root)
    auto_seed_default_gitignore(main_root)
    checkout = tmp_path / "wt-feature"
    main.git.worktree("add", "-q", "-b", "feature", str(checkout))
    return checkout, main_root, main


def _land(main_root: Path, main: Repo, files: dict[str, str]) -> None:
    _write(main_root, files)
    main.git.add("-A")
    main.git.commit("-q", "-m", "feat: another run lands")


def _catch_up(checkout: Path, main: Repo) -> None:
    config = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": False,
                "auto_integrate_target": main.active_branch.name,
            }
        }
    )
    assert attempt_catchup_fast_forward(config, checkout) == CATCHUP_FAST_FORWARDED


def _approve_then_land(
    tmp_path: Path,
    init_repo: Callable[[Path], Repo],
    *,
    reviewed: dict[str, str],
    landed: dict[str, str],
) -> tuple[Path, CommitEffect, Repo]:
    checkout, main_root, main = _checkout_beside_main(tmp_path, init_repo)
    _write(checkout, reviewed)
    seal = seal_pending(checkout, run_id="run-300", iteration="0")
    state, _ = reduce(
        PipelineState(phase="development_commit_review"),
        CommitReviewApproved(tree_sha=seal.tree_sha, base_sha=seal.base_sha),
        _policy(),
    )
    _create_commit_message_artifact(checkout, "feat: reviewed work")
    effect = determine_effect_from_policy(
        state.copy_with(commit=state.commit.model_copy(update={"agent_invoked": True})),
        _bundle(),
        WorkspaceScope(checkout),
    )
    assert isinstance(effect, CommitEffect)

    _land(main_root, main, landed)
    return checkout, effect, main


def _approve_then_catch_up(
    tmp_path: Path, init_repo: Callable[[Path], Repo], *, reviewed: dict[str, str]
) -> tuple[Path, CommitEffect, str]:
    checkout, effect, main = _approve_then_land(
        tmp_path, init_repo, reviewed=reviewed, landed={"landed.py": "landed = True\n"}
    )
    _catch_up(checkout, main)
    return checkout, effect, main.head.commit.hexsha


def test_an_approved_change_is_committed_after_a_catchup_moved_its_base(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    checkout, effect, landed = _approve_then_catch_up(
        tmp_path, init_repo, reviewed={"app.py": "print('reviewed')", "new.py": "new = True\n"}
    )

    assert execute_commit_effect(effect, checkout) == PipelineEvent.COMMIT_SUCCESS

    head = Repo(checkout).head.commit
    assert [parent.hexsha for parent in head.parents] == [landed]
    changed = head.repo.git.diff("--name-only", landed, head.hexsha).splitlines()
    assert changed == ["app.py", "new.py"]


def _review_prompt(root: Path) -> str:
    return render_commit_review_prompt(
        workspace_root=root,
        phase="development_commit_review",
        worker_namespace=None,
        prompt_content=None,
        product_criteria_path=str(root / ".agent" / "PRODUCT_CRITERIA.md"),
        template_name="commit_review.jinja",
        tmpl_ctx=TemplateContext.default(root),
        session_caps=SessionCapabilities.defaults_for_drain(
            SessionDrain.COMMIT, tool_name_prefix="ralph"
        ),
        pipeline_policy=_policy(),
    )


def _start_a_review(checkout: Path) -> InvokeAgentEffect:
    effect = determine_effect_from_policy(
        PipelineState(phase="development_commit_review"), _bundle(), WorkspaceScope(checkout)
    )
    assert isinstance(effect, InvokeAgentEffect)
    return effect


def test_the_reviewer_is_shown_only_the_proposal_after_a_catchup_moved_the_base(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    checkout, main_root, main = _checkout_beside_main(tmp_path, init_repo)
    _write(checkout, {"app.py": "print('reviewed')", "new.py": "new = True\n"})
    _start_a_review(checkout)
    _land(main_root, main, {"landed.py": "landed = True\n"})
    _catch_up(checkout, main)

    prompt = _review_prompt(checkout)

    shown = {
        line.split(" b/")[-1] for line in prompt.splitlines() if line.startswith("diff --git a/")
    }
    assert shown - {".gitignore"} == {"app.py", "new.py"}
    assert "landed.py" not in prompt
    named = re.search(r"`git diff (\S+) (\S+)`", prompt)
    assert named is not None
    session = MockSession({GIT_DIFF_READ_CAPABILITY})
    by_hand = handle_git_diff(
        session, MockWorkspaceRoot(checkout), {"args": [named.group(1), named.group(2)]}
    )
    text = "".join(str(block) for block in by_hand.content)
    assert "new.py" in text
    assert "landed.py" not in text


def test_the_gate_judges_only_the_proposal_when_a_commit_lands_right_after_the_seal(
    tmp_path: Path, init_repo: Callable[[Path], Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, main_root, main = _checkout_beside_main(tmp_path, init_repo)
    _write(checkout, {"app.py": "print('reviewed')"})

    def _seal_then_land(root: Path, run_id: str, iteration: str) -> Seal:
        seal = seal_pending(root, run_id, iteration)
        _land(main_root, main, {"landed.py": "landed = True\n"})
        _catch_up(checkout, main)
        return seal

    monkeypatch.setattr("ralph.phases.commit_review.seal_pending", _seal_then_land)
    _start_a_review(checkout)

    context = json.loads(
        (checkout / ".agent" / "tmp" / "commit_review_context.json").read_text(encoding="utf-8")
    )
    judged = [entry["path"] for entry in context["diff_entries"]]
    assert "app.py" in judged
    assert "landed.py" not in judged


@pytest.mark.parametrize(
    "unreviewed",
    [{"extra.py": "extra = True\n"}, {"app.py": "print('changed')"}, {"landed.py": "undone\n"}],
    ids=["a new file", "a reviewed file", "a landed file"],
)
def test_an_unreviewed_change_is_refused_after_a_catchup_moved_the_base(
    tmp_path: Path, init_repo: Callable[[Path], Repo], unreviewed: dict[str, str]
) -> None:
    checkout, effect, landed = _approve_then_catch_up(
        tmp_path, init_repo, reviewed={"app.py": "print('reviewed')"}
    )
    _write(checkout, unreviewed)

    assert execute_commit_effect(effect, checkout) == PipelineEvent.COMMIT_FAILURE
    assert "COMMIT_TREE_SHA_MISMATCH" in (get_last_commit_error() or "")
    assert Repo(checkout).head.commit.hexsha == landed


def test_an_approval_is_refused_when_the_incoming_commit_changes_a_reviewed_file(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    landed = {"app.py": "print('landed')", "landed.py": "landed = True\n"}
    checkout, effect, main = _approve_then_land(
        tmp_path, init_repo, reviewed={"app.py": "print('reviewed')"}, landed=landed
    )
    moved = main.head.commit.hexsha
    Repo(checkout).git.reset("--soft", moved)
    _write(checkout, {"landed.py": landed["landed.py"]})

    assert execute_commit_effect(effect, checkout) == PipelineEvent.COMMIT_FAILURE
    assert "COMMIT_TREE_SHA_MISMATCH" in (get_last_commit_error() or "")
    assert Repo(checkout).head.commit.hexsha == moved


def test_an_approval_is_refused_when_its_commit_would_undo_the_incoming_commit(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    checkout, effect, main = _approve_then_land(
        tmp_path,
        init_repo,
        reviewed={"app.py": "print('reviewed')"},
        landed={"landed.py": "landed = True\n"},
    )
    moved = main.head.commit.hexsha
    Repo(checkout).git.reset("--soft", moved)

    assert execute_commit_effect(effect, checkout) == PipelineEvent.COMMIT_FAILURE
    assert "COMMIT_TREE_SHA_MISMATCH" in (get_last_commit_error() or "")
    assert Repo(checkout).head.commit.hexsha == moved


def _repo_with_a_submodule(
    root: Path, init_repo: Callable[[Path], Repo], *, hidden_by: str
) -> Repo:
    repo = init_repo(root)
    (root / "vendor").mkdir()
    ignored = "\tignore = all\n" if hidden_by == ".gitmodules" else ""
    _write(
        root,
        {".gitmodules": f'[submodule "vendor"]\n\tpath = vendor\n\turl = ./v\n{ignored}'},
    )
    repo.git.add(".gitmodules")
    repo.git.update_index("--add", "--cacheinfo", f"160000,{'1' * 40},vendor")
    repo.git.commit("-q", "-m", "chore: vendor a submodule")
    if hidden_by == "config":
        repo.git.config("submodule.vendor.ignore", "all")
        repo.git.config("diff.ignoreSubmodules", "all")
    return repo


@pytest.mark.parametrize("base_moves", [False, True], ids=["same base", "moved base"])
def test_an_unreviewed_submodule_bump_is_refused_whatever_the_git_config_ignores(
    tmp_path: Path, init_repo: Callable[[Path], Repo], base_moves: bool
) -> None:
    repo = _repo_with_a_submodule(tmp_path, init_repo, hidden_by="config")
    _write(tmp_path, {"app.py": "print('reviewed')"})
    seal = seal_pending(tmp_path, run_id="run-400", iteration="0")
    if base_moves:
        repo.git.commit("-q", "--allow-empty", "-m", "feat: another run lands")
    base = repo.head.commit.hexsha
    repo.git.update_index("--cacheinfo", f"160000,{'2' * 40},vendor")

    event = execute_commit_effect(
        CommitEffect(
            message_file=str(_create_commit_message_artifact(tmp_path)),
            expected_tree_sha=seal.tree_sha,
            approved_base_sha=seal.base_sha,
        ),
        tmp_path,
    )

    assert event == PipelineEvent.COMMIT_FAILURE
    assert repo.head.commit.hexsha == base


@pytest.mark.parametrize("hidden_by", [".gitmodules", "config"])
def test_the_review_sees_a_submodule_bump_whatever_the_git_config_ignores(
    tmp_path: Path, init_repo: Callable[[Path], Repo], hidden_by: str
) -> None:
    repo = _repo_with_a_submodule(tmp_path, init_repo, hidden_by=hidden_by)
    _write(tmp_path, {"app.py": "print('reviewed')"})
    repo.git.update_index("--cacheinfo", f"160000,{'2' * 40},vendor")
    seal = seal_pending(tmp_path, run_id="run-500", iteration="0")
    session = MockSession({GIT_DIFF_READ_CAPABILITY, GIT_STATUS_READ_CAPABILITY})
    workspace = MockWorkspaceRoot(tmp_path)

    def _text(result: ToolResult) -> str:
        return "".join(str(block) for block in result.content)

    assert "vendor" in [entry.path for entry in diff_tree(tmp_path, seal.ref)]
    assert "vendor" in list_changed_paths(tmp_path)
    shown = {
        "review prompt": commit_review_diff(tmp_path, seal.ref),
        "pending work": commit_review_diff(tmp_path),
        "git_diff": _text(handle_git_diff(session, workspace, {"args": ["HEAD", seal.ref]})),
        "git_diff summary": _text(
            handle_git_diff(session, workspace, {"args": ["HEAD", seal.ref], "format": "summary"})
        ),
        "git_status": _text(handle_git_status(session, workspace, {})),
        "git_status compact": _text(handle_git_status(session, workspace, {"format": "compact"})),
        "git_show": _text(handle_git_show(session, workspace, {"ref": seal.ref})),
    }
    assert [place for place, text in shown.items() if "vendor" not in text] == []


def _shown_to_agents(root: Path) -> str:
    session = MockSession({GIT_DIFF_READ_CAPABILITY, GIT_STATUS_READ_CAPABILITY})
    workspace = MockWorkspaceRoot(root)
    results = (
        handle_git_status(session, workspace, {}),
        handle_git_status(session, workspace, {"format": "compact"}),
        handle_git_diff(session, workspace, {"args": ["HEAD"]}),
        handle_git_diff(session, workspace, {"args": ["HEAD"], "format": "summary"}),
    )
    return "".join(str(block) for result in results for block in result.content)


@pytest.mark.parametrize("ignore", [None, "none", "untracked", "all"])
@pytest.mark.parametrize("hidden_by", [".gitmodules", "config"])
def test_only_a_moved_submodule_is_a_change_to_commit(
    tmp_path: Path, init_repo: Callable[[Path], Repo], hidden_by: str, ignore: str | None
) -> None:
    repo = init_repo(tmp_path)
    libcore = init_repo(tmp_path / "libcore")
    setting = f"\tignore = {ignore}\n" if ignore and hidden_by == ".gitmodules" else ""
    _write(
        tmp_path,
        {".gitmodules": f'[submodule "libcore"]\n\tpath = libcore\n\turl = ./v\n{setting}'},
    )
    repo.git.add(".gitmodules")
    repo.git.update_index("--add", "--cacheinfo", f"160000,{libcore.head.commit.hexsha},libcore")
    repo.git.commit("-q", "-m", "chore: vendor a submodule")
    if ignore and hidden_by == "config":
        repo.git.config("submodule.libcore.ignore", ignore)
        repo.git.config("diff.ignoreSubmodules", ignore)

    _write(tmp_path / "libcore", {"new.py": "print('untracked')"})
    assert is_empty_commit_phase(tmp_path) is True
    assert "libcore" in _shown_to_agents(tmp_path)

    libcore.git.add("new.py")
    assert is_empty_commit_phase(tmp_path) is True
    assert _shown_to_agents(tmp_path).count("libcore") >= 4
    assert "libcore" not in commit_review_diff(tmp_path)

    libcore.git.commit("-q", "-m", "feat: move the submodule")
    assert list_changed_paths(tmp_path) == ["libcore"]
    assert is_empty_commit_phase(tmp_path) is False
    assert _shown_to_agents(tmp_path).count("libcore") >= 4
    assert "libcore" in commit_review_diff(tmp_path)


def test_a_secret_is_found_in_a_file_whose_text_an_attribute_hides(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path)
    key = "AKIA" + "Q7RZ2MNBV4KLXW9T"
    _write(tmp_path, {".gitattributes": "deploy.py -diff\n", "deploy.py": f'KEY = "{key}"\n'})
    seal = seal_pending(tmp_path, run_id="run-601", iteration="0")

    report = evaluate_tripwires(diff_tree(tmp_path, seal.ref), 10, TripwireThresholds())

    assert "deploy.py" in [f.path for f in report.soft if f.category == "secret"]


def test_a_name_that_differs_only_in_a_byte_that_is_not_utf8_is_not_the_approved_change(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = init_repo(tmp_path)
    base = repo.head.commit.hexsha
    blob = repo.head.commit.tree["app.py"].hexsha
    listing = tmp_path / "listing"

    def _tree(name: bytes) -> str:
        listing.write_bytes(b"100644 blob " + blob.encode() + b"\t" + name + b"\0")
        with listing.open("rb") as stream:
            return str(repo.git.mktree("-z", istream=stream))

    approved, renamed = _tree(b"\xe8.txt"), _tree(b"\xe9.txt")

    def _is_approved(tree: str) -> bool:
        return is_the_approved_change(
            tmp_path, approved_base=base, approved_tree=approved, base=base, tree=tree
        )

    assert _is_approved(approved) is True
    assert _is_approved(renamed) is False


def test_a_held_review_transition_names_both_phases_and_the_integration_reason() -> None:
    unlanded = RebaseState(
        last_outcome=RebaseOutcomeKind.REBASED,
        fast_forwarded=False,
        last_reason="fast-forward of main refused",
    )
    held_lines: list[str] = []
    sink = logger.add(
        lambda line: held_lines.append(str(line)), level="WARNING", format="{message}"
    )
    try:
        next_state, _ = reduce(
            PipelineState(phase="development_commit_review", rebase=unlanded),
            CommitReviewApproved(tree_sha="b" * 40),
            _policy(),
        )
    finally:
        logger.remove(sink)

    assert next_state.phase == "development_commit_review"
    held = [line for line in held_lines if "held" in line]
    assert len(held) == 1
    assert "development_commit_review -> development_commit" in held[0]
    assert "fast-forward of main refused" in held[0]


def test_commit_review_gate_prunes_the_proposals_outside_the_retention_bound(
    tmp_path: Path,
    init_repo: Callable[[Path], Repo],
) -> None:
    repo = init_repo(tmp_path)
    initial_sha = repo.head.commit.hexsha

    code_file = tmp_path / "app.py"
    code_file.write_text("print('hello, retained world!')", encoding="utf-8")
    seal = seal_pending(tmp_path, run_id="run-200", iteration="1")
    assert seal.tree_sha is not None

    older_ref = "refs/ralph/proposals/run-200/0"
    repo.git.update_ref(older_ref, initial_sha)

    msg_path = _create_commit_message_artifact(tmp_path, "feat: bounded sweep")
    commit_effect = CommitEffect(
        message_file=str(msg_path),
        expected_tree_sha=seal.tree_sha,
    )
    commit_event = execute_commit_effect(
        commit_effect,
        tmp_path,
        branch=repo.active_branch.name,
        policy_bundle=_bundle_with_retention(1),
    )
    assert commit_event == PipelineEvent.COMMIT_SUCCESS

    preflight(tmp_path, seal.ref)
    with pytest.raises(ProposalPreflightError):
        preflight(tmp_path, older_ref)


def test_commit_review_gate_sha_mismatch_fails_commit(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path)

    code_file = tmp_path / "app.py"
    code_file.write_text("print('hello, tampered world!')", encoding="utf-8")

    msg_path = _create_commit_message_artifact(tmp_path, "feat: tampered work")
    commit_effect = CommitEffect(
        message_file=str(msg_path),
        expected_tree_sha="0123456789abcdef0123456789abcdef01234567",
    )
    commit_event = execute_commit_effect(commit_effect, tmp_path)
    assert commit_event == PipelineEvent.COMMIT_FAILURE


def test_commit_review_gate_reject_executes_rollback_and_preserves_context(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    policy = _policy()
    repo = init_repo(tmp_path)
    head_sha = repo.head.commit.hexsha

    bad_file = tmp_path / "corrupt_data.bin"
    bad_file.write_bytes(b"\x00\xff" * 100)
    code_file = tmp_path / "app.py"
    code_file.write_text("print('modified')", encoding="utf-8")

    seal = seal_pending(tmp_path, run_id="run-101", iteration="0")
    preflight(tmp_path, seal.ref)

    state = PipelineState(
        phase="development_commit_review",
        commit_review_rejections=0,
    )
    reject_event = CommitReviewRejected(
        reason="corrupt_data.bin contains binary payload",
        ref=seal.ref,
        hard=True,
    )
    next_state, _ = reduce(state, reject_event, policy)

    assert next_state.phase == "development"
    assert next_state.commit_review_rejections == 1
    assert next_state.rollback_pending is True
    assert next_state.rollback_ref == seal.ref

    assert next_state.rollback_ref is not None
    rollback(tmp_path, next_state.rollback_ref)

    assert not bad_file.exists()
    assert code_file.read_text(encoding="utf-8") == "print('hello')"
    repo = Repo(tmp_path)
    assert repo.head.commit.hexsha == head_sha

    preflight(tmp_path, seal.ref)

    hint_file = tmp_path / retry_hint_path("development", pipeline_policy=policy)
    hint_file.parent.mkdir(parents=True, exist_ok=True)
    hint_file.write_text(
        f"Commit review rejected: {next_state.last_review_rejection_reason}\nRef: {next_state.rollback_ref}",
        encoding="utf-8",
    )

    hint_content = read_validation_retry_hint(tmp_path, "development")
    assert "corrupt_data.bin contains binary payload" in hint_content
    assert seal.ref in hint_content


def test_the_rejection_reason_and_proposal_ref_reach_the_next_developer_prompt(
    tmp_path: Path,
    init_repo: Callable[[Path], Repo],
) -> None:
    policy = _policy()
    init_repo(tmp_path)

    (tmp_path / "app.py").write_text("print('modified')", encoding="utf-8")
    (tmp_path / "corrupt_data.bin").write_bytes(b"\x00\xff" * 100)

    seal = seal_pending(tmp_path, run_id="run-104", iteration="0")
    rejected_state, _ = reduce(
        PipelineState(phase="development_commit_review", commit_review_rejections=0),
        CommitReviewRejected(
            reason="corrupt_data.bin contains binary payload",
            ref=seal.ref,
            hard=True,
        ),
        policy,
    )
    assert rejected_state.rollback_pending is True
    assert rejected_state.rollback_ref == seal.ref

    rolled_back = execute_pending_rollback(rejected_state, tmp_path, policy)

    assert rolled_back.rollback_pending is False
    assert not (tmp_path / "corrupt_data.bin").exists()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "print('hello')"
    preflight(tmp_path, seal.ref)

    workspace = FsWorkspace(tmp_path)
    workspace.write("PROMPT.md", "Implement the feature")
    workspace.write(".agent/PLAN.md", "# Plan\n1. Do the work\n")
    prompt_path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="development",
            workspace=workspace,
            pipeline_policy=policy,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=tmp_path,
        ),
        PromptPhaseOptions(artifacts_policy=_bundle().artifacts),
    )
    rendered = workspace.read(prompt_path)
    assert "PREVIOUS COMMIT REVIEW REJECTION" in rendered
    assert "corrupt_data.bin contains binary payload" in rendered
    assert seal.ref in rendered
    assert f"git diff {seal.ref}^ {seal.ref}" in rendered
    assert f"git checkout {seal.ref}" not in rendered


def test_commit_review_gate_counter_threshold_requests_complete_rollback(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    policy = _policy()
    init_repo(tmp_path)

    bad_file = tmp_path / "bad.txt"
    bad_file.write_text("bad", encoding="utf-8")
    seal = seal_pending(tmp_path, run_id="run-102", iteration="1")

    state = PipelineState(
        phase="development_commit_review",
        commit_review_rejections=2,
    )
    reject_event = CommitReviewRejected(
        reason="Repeated damage after retry",
        ref=seal.ref,
    )
    next_state, _ = reduce(state, reject_event, policy)

    assert next_state.phase == "development"
    assert next_state.commit_review_rejections == 3
    assert next_state.rollback_pending is True
    assert next_state.rollback_ref == seal.ref
    assert next_state.last_error is None

    preflight(tmp_path, seal.ref)


def test_stale_review_loopback_preserves_work_and_rejection_budget(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    policy = _policy()
    repo = init_repo(tmp_path)
    head_sha = repo.head.commit.hexsha
    pending = tmp_path / "app.py"
    pending.write_text("print('pending')", encoding="utf-8")
    seal = seal_pending(tmp_path, run_id="run-stale", iteration="0")
    artifact_sha = "0" * 40
    hint = (
        f"Stale commit review: artifact tree SHA {artifact_sha!r} does not match "
        f"current sealed proposal tree SHA {seal.tree_sha!r}; re-review the current tree."
    )

    next_state, _ = reduce(
        PipelineState(
            phase="development_commit_review",
            commit_review_rejections=1,
        ),
        CommitReviewLoopback(hint=hint),
        policy,
    )

    assert next_state.phase == "development_commit_review"
    assert next_state.last_error == hint
    assert artifact_sha in (next_state.last_error or "")
    assert seal.tree_sha in (next_state.last_error or "")
    assert next_state.commit_review_rejections == 1
    assert next_state.rollback_pending is False
    assert next_state.rollback_ref is None
    assert next_state.get_loop_iteration("commit_review_iteration") == 1
    assert repo.head.commit.hexsha == head_sha
    assert pending.read_text(encoding="utf-8") == "print('pending')"


def test_commit_review_resume_handles_pending_rollback(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    _ = init_repo(tmp_path)

    stray_file = tmp_path / "unwanted.tmp"
    stray_file.write_text("should be rolled back", encoding="utf-8")

    seal = seal_pending(tmp_path, run_id="run-103", iteration="0")
    preflight(tmp_path, seal.ref)

    crashed_state = PipelineState(
        phase="development",
        rollback_pending=True,
        rollback_ref=seal.ref,
        commit_review_rejections=1,
    )

    config = UnifiedConfig()
    bundle = _bundle()

    resumed = resolve_initial_state(
        config=config,
        policy_bundle=bundle,
        initial_state=crashed_state,
        counter_overrides=None,
        pipeline_deps=None,
        pro_hooks=None,
        state_factory=None,
        workspace_root=tmp_path,
    )

    assert not stray_file.exists()
    assert resumed.rollback_pending is False
    assert resumed.rollback_ref is None


def _seed_git_repo(repo_path: Path, file_count: int = 60) -> list[str]:
    repo = Repo.init(repo_path)
    auto_seed_default_gitignore(repo_path)
    auto_seed_default_git_exclude(repo_path)
    tracked: list[str] = []
    for i in range(file_count):
        name = f"mod_{i:03d}.py"
        (repo_path / name).write_text(f"X = {i}\n", encoding="utf-8")
        tracked.append(name)
    repo.git.add(A=True)
    repo.index.commit("initial commit")
    return tracked


def test_whole_repo_deletion_pipeline_preflight_rejects_without_agent(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    tracked = _seed_git_repo(repo_root, 60)

    for name in tracked:
        (repo_root / name).unlink()

    policy_bundle = load_policy(_DEFAULTS_DIR)
    state = PipelineState(phase="development_commit_review")
    scope = WorkspaceScope(root=repo_root, allowed_roots=(repo_root,))

    effect = determine_effect_from_policy(state, policy_bundle, workspace_scope=scope)

    assert isinstance(effect, CommitReviewRejectEffect)
    assert effect.hard is True
    assert "Mass deletion" in effect.reason
    assert effect.ref.startswith("refs/ralph/proposals/")

    config = UnifiedConfig()
    event = execute_effect_with_optional_display(effect, config, scope)
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert event.ref == effect.ref
    assert event.note.startswith("Mass deletion: 60 deleted file(s) exceeds limit of 50")

    next_state, _ = reduce(state, event, policy_bundle.pipeline)
    assert next_state.rollback_pending is True
    assert next_state.rollback_ref == effect.ref
    assert next_state.phase == "development"
    assert next_state.commit_review_rejections == 1


def test_prompt_materialization_first_pass_carries_stage1_evidence(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_git_repo(repo_root, 5)

    (repo_root / "mod_000.py").write_text("X = 999\n", encoding="utf-8")

    policy_bundle = load_policy(_DEFAULTS_DIR)
    state = PipelineState(phase="development_commit_review")
    scope = WorkspaceScope(root=repo_root, allowed_roots=(repo_root,))

    effect = determine_effect_from_policy(state, policy_bundle, workspace_scope=scope)
    assert isinstance(effect, InvokeAgentEffect)

    context_file = repo_root / ".agent" / "tmp" / "commit_review_context.json"
    assert context_file.is_file()

    raw_data: object = json.loads(context_file.read_text(encoding="utf-8"))
    assert isinstance(raw_data, dict)
    assert "proposal_ref" in raw_data
    proposal_ref = raw_data["proposal_ref"]
    assert isinstance(proposal_ref, str)
    assert proposal_ref.startswith("refs/ralph/proposals/")
    assert "tree_sha" in raw_data
    tree_sha = raw_data["tree_sha"]
    assert isinstance(tree_sha, str)
    assert len(tree_sha) == 40

    prompt = _review_prompt(repo_root)

    assert proposal_ref in prompt
    assert tree_sha in prompt
