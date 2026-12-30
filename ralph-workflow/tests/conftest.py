from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import AgentsPolicy, ArtifactsPolicy, PipelinePolicy
    from ralph.workspace.memory import MemoryWorkspace
    from tests.integration._mock_agent_invoker import MockAgentInvoker

import pytest
from _pytest.unraisableexception import gc_collect_iterations_key

from tests._real_config_guard_support import (
    _REAL_HOME,
    _REAL_XDG_CONFIG_HOME,
    _begin_repo_tree_guard,
    _clear_recorded_read_violations,
    _clear_recorded_write_violations,
    _compute_file_sha256,
    _ConfigPathSnapshot,
    _diff_config_snapshots,
    _diff_project_local_configs,
    _end_repo_tree_guard,
    _get_test_read_violations,
    _install_config_guard_audit_hook,
    _read_violations_count,
    _resolve_guarded_config_dirs,
    _scan_guarded_config_files,
    _scan_project_local_configs,
    _set_current_test_node,
)

__all__ = [
    "_REAL_HOME",
    "_REAL_XDG_CONFIG_HOME",
    "_ConfigPathSnapshot",
    "_clear_recorded_read_violations",
    "_compute_file_sha256",
    "_diff_config_snapshots",
    "_get_test_read_violations",
    "_install_config_guard_audit_hook",
    "_read_violations_count",
    "_resolve_guarded_config_dirs",
    "_scan_guarded_config_files",
    "_set_current_test_node",
]

from ralph.git.hardening import drop_inherited_git_dir_env
from ralph.mcp.explore import recovery as _explore_recovery
from ralph.mcp.server._mcp_health_event import clear_host_contention_signals
from ralph.pipeline._runner_session import set_last_captured_session_id
from ralph.pipeline.agent_retry_intent import (
    cleared_agent_retry_intent,
    set_last_captured_retry_intent,
)
from ralph.pipeline.effect_executor import clear_agent_effect_dependencies
from ralph.pipeline.integration_actions import clear_executors
from ralph.process import reset_process_manager
from ralph.test_suite_registry import REQUIRED_AUTO_INTEGRATE_E2E_FILES

pytest_plugins = (
    "ralph.testing.pytest_timeout_plugin",
    "tests._per_test_budget",
    "tests._session_temp_containment",
)
_REQUIRED_AUTO_INTEGRATE_E2E_PATHS = frozenset(REQUIRED_AUTO_INTEGRATE_E2E_FILES) | {
    "tests/test_integration_ladder_real_git.py",
}
_AGY_DEFAULT_TEST_PATHS = frozenset(
    {
        "tests/agents/execution_state/test_working_children_by_transport.py",
        "tests/agents/test_agy_auth_vault.py",
        "tests/agents/test_agy_live_model_listing.py",
        "tests/agents/test_agy_model_resolution.py",
        "tests/agents/test_idle_watchdog.py",
        "tests/agents/test_dynamic_alias_help_lookup.py",
        "tests/agents/invoke/test_tool_call_extraction.py",
        "tests/recovery/test_preflight_validation.py",
        "tests/test_agent_registry_agy_model_alias.py",
        "tests/test_agy_parser.py",
        "tests/test_agy_parser_to_harness_pipeline.py",
        "tests/test_agy_pty_invocation.py",
        "tests/test_agy_registry_alias_resolution.py",
        "tests/test_agy_runtime_home_auth.py",
        "tests/test_private_agent_home_rust_toolchain.py",
    }
)

_OUTER_SESSION_CONFIG_HOLDER: list[pytest.Config | None] = [None]


def _is_nested_session(config: pytest.Config) -> bool:
    outer_config = _OUTER_SESSION_CONFIG_HOLDER[0]
    return outer_config is not None and config is not outer_config


@pytest.fixture(autouse=True)
def _isolate_test_environment_and_globals(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[None, None, None]:
    _apply_placeholder_hosted_provider_credentials(monkeypatch)
    _apply_disable_universal_skill_updates(monkeypatch)
    _apply_disable_explore_recovery_drain_thread(monkeypatch)
    with _isolate_explore_recovery_globals():
        _apply_fake_claude_cli_mcp_probe(monkeypatch)
        _apply_isolate_process_home(request, monkeypatch, tmp_path_factory)
        _set_current_test_node(request.node.nodeid)
        _apply_isolate_pipeline_thread_locals()
        _apply_clear_host_contention_signals()
        _apply_reset_default_process_manager()
        try:
            yield
        finally:
            _set_current_test_node(None)
            _apply_reset_default_process_manager()
            _apply_clear_host_contention_signals()
            _apply_isolate_pipeline_thread_locals()
            _reset_rich_style_color_caches()


def _apply_placeholder_hosted_provider_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "RALPH_MCP_ENDPOINT",
        "RALPH_MCP_RUN_ID",
        "RALPH_MCP_INHERITED_FD",
        "RALPH_MCP_RESPAWN",
    ):
        if var in os.environ:
            del os.environ[var]


def _apply_disable_universal_skill_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RALPH_DISABLE_SKILL_UPDATES", "1")


def _apply_disable_explore_recovery_drain_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_explore_recovery, "_ensure_drain_thread", lambda: None)


@contextmanager
def _isolate_explore_recovery_globals() -> Iterator[None]:
    with _explore_recovery._PENDING_LOCK:
        pending_snapshot = _explore_recovery._PENDING_RECOVERY.copy()
        wakeup_was_set = _explore_recovery._DRAIN_WAKEUP.is_set()
        _explore_recovery._PENDING_RECOVERY.clear()
    _explore_recovery._DRAIN_WAKEUP.clear()
    try:
        yield
    finally:
        with _explore_recovery._PENDING_LOCK:
            _explore_recovery._PENDING_RECOVERY.clear()
            if pending_snapshot:
                _explore_recovery._PENDING_RECOVERY.update(pending_snapshot)
        if wakeup_was_set:
            _explore_recovery._DRAIN_WAKEUP.set()
        else:
            _explore_recovery._DRAIN_WAKEUP.clear()


def _apply_clear_host_contention_signals() -> None:
    clear_host_contention_signals()


_FAKE_AGY_MODELS_STDOUT = "\n".join(
    (
        "gemini-4-argon-low\tgemini-4-argon-low",
        "gemini-4-argon-medium\tgemini-4-argon-medium",
        "gemini-3.8-flash-high\tgemini-3.8-flash-high",
        "gemini-3.8-flash-medium\tgemini-3.8-flash-medium",
        "gemini-3.8-flash-low\tgemini-3.8-flash-low",
        "gemini-3.7-flash-high\tgemini-3.7-flash-high",
        "gemini-3.7-flash-medium\tgemini-3.7-flash-medium",
        "gemini-3.7-flash-low\tgemini-3.7-flash-low",
        "gemini-3.6-flash-high\tgemini-3.6-flash-high",
        "gemini-3.6-flash-medium\tgemini-3.6-flash-medium",
        "gemini-3.6-flash-low\tgemini-3.6-flash-low",
        "gemini-3.1-pro-high\tgemini-3.1-pro-high",
        "gemini-3.1-pro-low\tgemini-3.1-pro-low",
        "claude-opus-5-5-low\tclaude-opus-5-5-low",
        "claude-opus-5-5-medium\tclaude-opus-5-5-medium",
        "claude-opus-5-5-high\tclaude-opus-5-5-high",
        "claude-sonnet-5-5-low\tclaude-sonnet-5-5-low",
        "claude-sonnet-5-5-medium\tclaude-sonnet-5-5-medium",
        "claude-sonnet-5-5-high\tclaude-sonnet-5-5-high",
        "gpt-oss-120b-medium\tgpt-oss-120b-medium",
    )
)


@pytest.fixture(scope="session", autouse=True)
def _fake_agy_models_probe() -> Generator[None, None, None]:
    from ralph.agents import registry

    original_probe = registry._default_agy_models_probe
    registry._default_agy_models_probe = lambda: _FAKE_AGY_MODELS_STDOUT
    try:
        yield
    finally:
        registry._default_agy_models_probe = original_probe


_EXTRA_GUARDED_PROJECT_LOCAL_NAMES: tuple[str, ...] = (
    "agents.toml",
    "ralph-workflow-agents.toml",
    "portfolio.toml",
    "policy-portfolio.toml",
)


def _scan_extra_project_local_configs() -> dict[Path, str | None]:
    repo_dir = Path(__file__).resolve().parents[1]
    root_dir = repo_dir.parent
    return {
        path: _compute_file_sha256(path) if path.is_file() else None
        for base_dir in (
            root_dir / ".agent",
            repo_dir / ".agent",
            root_dir / "docs" / "ralph-workflow-policy",
            repo_dir / "docs" / "ralph-workflow-policy",
        )
        for path in (base_dir / name for name in _EXTRA_GUARDED_PROJECT_LOCAL_NAMES)
    }


def _redirect_session_guard_constants(
    session_config: Path,
) -> tuple[object, Path | None, Path | None, object, Path | None, object]:
    try:
        import ralph.config.loader as loader_mod
    except ImportError:
        loader_mod = sys.modules.get("ralph.config.loader")
    orig_global_config: Path | None = None
    orig_global_agents: Path | None = None
    if loader_mod is not None:
        orig_global_config = loader_mod.GLOBAL_CONFIG_PATH
        orig_global_agents = loader_mod.GLOBAL_AGENTS_CONFIG_PATH
        loader_mod.GLOBAL_CONFIG_PATH = session_config / "ralph-workflow.toml"
        loader_mod.GLOBAL_AGENTS_CONFIG_PATH = session_config / "ralph-workflow-agents.toml"

    try:
        state_store_mod = import_module("ralph.skills._state_store")
    except ImportError:
        state_store_mod = sys.modules.get("ralph.skills._state_store")
    orig_default_state: Path | None = None
    orig_default_state_fn = None
    if state_store_mod is not None:
        orig_default_state = getattr(state_store_mod, "DEFAULT_STATE_PATH", None)
        orig_default_state_fn = getattr(state_store_mod, "default_state_path", None)
        session_capabilities = session_config / "ralph-workflow-capabilities.json"
        state_store_mod.DEFAULT_STATE_PATH = session_capabilities
        state_store_mod.default_state_path = lambda: session_capabilities
    return (
        loader_mod,
        orig_global_config,
        orig_global_agents,
        state_store_mod,
        orig_default_state,
        orig_default_state_fn,
    )


def _restore_session_guard_constants(
    saved: tuple[object, Path | None, Path | None, object, Path | None, object],
) -> None:
    (
        loader_mod,
        orig_global_config,
        orig_global_agents,
        state_store_mod,
        orig_default_state,
        orig_default_state_fn,
    ) = saved
    if loader_mod is not None:
        if orig_global_config is not None:
            loader_mod.GLOBAL_CONFIG_PATH = orig_global_config
        if orig_global_agents is not None:
            loader_mod.GLOBAL_AGENTS_CONFIG_PATH = orig_global_agents
    if state_store_mod is not None:
        if orig_default_state is not None:
            state_store_mod.DEFAULT_STATE_PATH = orig_default_state
        if orig_default_state_fn is not None:
            state_store_mod.default_state_path = orig_default_state_fn


def _collect_session_guard_violations(
    guarded_dirs: list[Path],
    before: dict[Path, _ConfigPathSnapshot],
    project_local_before: dict[Path, str | None],
    extra_local_before: dict[Path, str | None],
    repo_tree_before: dict[str, tuple[int, int]] | None,
) -> list[str]:
    after = _scan_guarded_config_files(guarded_dirs)
    violations = _diff_config_snapshots(before, after)
    if repo_tree_before is not None:
        violations.extend(_end_repo_tree_guard(repo_tree_before))
    violations.extend(
        _diff_project_local_configs(project_local_before, _scan_project_local_configs())
    )
    extra_local_after = _scan_extra_project_local_configs()
    for p, b_hash in extra_local_before.items():
        a_hash = extra_local_after.get(p)
        if a_hash != b_hash and a_hash is not None:
            violations.append(
                f"PROJECT-LOCAL CONFIG {'CREATED' if b_hash is None else 'CHANGED'}: {p}"
            )
    for node, p in _clear_recorded_read_violations():
        violations.append(f"READ: {p} (by {node})" if node else f"READ: {p}")
    for node, p in _clear_recorded_write_violations():
        violations.append(
            f"TRANSIENT MUTATION: {p} (by {node})" if node else f"TRANSIENT MUTATION: {p}"
        )
    return violations


@pytest.fixture(scope="session", autouse=True)
def _guard_real_config_files(
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
) -> Generator[None, None, None]:
    _install_config_guard_audit_hook()
    _clear_recorded_read_violations()
    _clear_recorded_write_violations()
    guarded_dirs = _resolve_guarded_config_dirs()
    before = _scan_guarded_config_files(guarded_dirs)
    project_local_before = _scan_project_local_configs()
    extra_local_before = _scan_extra_project_local_configs()
    repo_tree_before = None if _is_nested_session(request.config) else _begin_repo_tree_guard()
    session_home = tmp_path_factory.mktemp("session-home")
    session_config = session_home / ".config"
    session_config.mkdir(parents=True)
    orig_home = os.environ.get("HOME")
    orig_xdg = os.environ.get("XDG_CONFIG_HOME")
    os.environ["HOME"] = str(session_home)
    os.environ["XDG_CONFIG_HOME"] = str(session_config)
    saved_constants = _redirect_session_guard_constants(session_config)
    try:
        yield
    finally:
        _restore_session_guard_constants(saved_constants)
        if orig_home is not None:
            os.environ["HOME"] = orig_home
        else:
            os.environ.pop("HOME", None)
        if orig_xdg is not None:
            os.environ["XDG_CONFIG_HOME"] = orig_xdg
        else:
            os.environ.pop("XDG_CONFIG_HOME", None)
        violations = _collect_session_guard_violations(
            guarded_dirs, before, project_local_before, extra_local_before, repo_tree_before
        )
        if violations:
            msg = (
                "Test suite touched real user configuration files in violation of isolation rules:\n"
                + "\n".join(f"  - {v}" for v in violations)
                + "\nAll tests must use isolated environments (e.g. tmp_path, isolated HOME/XDG_CONFIG_HOME)."
            )
            pytest.fail(msg, pytrace=False)


def pytest_unconfigure(config: pytest.Config) -> None:
    del config
    from ralph.mcp.runtime_executors import shutdown_runtime_executors
    from ralph.process import reset_process_manager

    reset_process_manager()
    shutdown_runtime_executors()


def _apply_reset_default_process_manager() -> None:
    reset_process_manager()


def _apply_fake_claude_cli_mcp_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    from ralph.mcp.transport import claude as claude_transport

    claude_transport.reset_claude_mcp_proxy_report()
    monkeypatch.setattr(claude_transport, "claude_cli_mcp_server_lister", lambda: None)


def _is_xdist_session(config: pytest.Config) -> bool:
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return True
    if (config.getoption("dist", "no") or "no") != "no":
        return True
    return bool(config.getoption("numprocesses", 0))


def pytest_configure(config: pytest.Config) -> None:
    drop_inherited_git_dir_env(os.environ)
    nested_session = _is_nested_session(config)
    _OUTER_SESSION_CONFIG_HOLDER[0] = config
    if nested_session or not _is_xdist_session(config):
        os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    config.stash[gc_collect_iterations_key] = 0
    _bypass_macos_git_shim()
    from pygments.lexers import get_lexer_by_name

    get_lexer_by_name("python")
    from ralph.pipeline.effect_executor import clear_agent_effect_dependencies
    from ralph.pipeline.integration_actions import clear_executors

    clear_agent_effect_dependencies()
    clear_executors()


_MACOS_GIT_SHIM = "/usr/bin/git"
_XCODE_SELECT_LINK = Path("/var/db/xcode_select_link")


def _bypass_macos_git_shim() -> None:
    if sys.platform != "darwin" or shutil.which("git") != _MACOS_GIT_SHIM:
        return
    developer_dir = os.environ.get("DEVELOPER_DIR")
    if not developer_dir and _XCODE_SELECT_LINK.is_symlink():
        developer_dir = os.path.realpath(_XCODE_SELECT_LINK)
    if not developer_dir:
        return
    real_git = Path(developer_dir) / "usr" / "bin" / "git"
    if not real_git.is_file():
        return
    bypass_dir = Path(tempfile.gettempdir()) / f"ralph-pytest-git-{os.getuid()}"
    bypass_dir.mkdir(mode=0o700, exist_ok=True)
    link = bypass_dir / "git"
    if not (link.is_symlink() and link.resolve() == real_git.resolve()):
        staging = bypass_dir / f"git.{os.getpid()}"
        staging.unlink(missing_ok=True)
        staging.symlink_to(real_git)
        staging.replace(link)
    os.environ["PATH"] = f"{bypass_dir}{os.pathsep}{os.environ.get('PATH', '')}"


@pytest.hookimpl(tryfirst=True)
class CollectedItem(Protocol):
    @property
    def path(self) -> Path: ...

    @property
    def nodeid(self) -> str: ...

    def add_marker(self, marker: str, /) -> None: ...

    def get_closest_marker(self, name: str, /) -> object | None: ...


def pytest_collection_modifyitems(items: Sequence[CollectedItem]) -> None:
    cwd = Path.cwd()
    relative_dirs: dict[Path, str] = {}
    for item in items:
        parent = item.path.parent
        relative_dir = relative_dirs.get(parent)
        if relative_dir is None:
            relative_dir = parent.relative_to(cwd).as_posix()
            relative_dirs[parent] = relative_dir
        relative_path = (
            item.path.name if relative_dir == "." else f"{relative_dir}/{item.path.name}"
        )
        if relative_path in _REQUIRED_AUTO_INTEGRATE_E2E_PATHS:
            item.add_marker("required_auto_integrate_e2e")
        if (
            "agy" in item.nodeid.casefold()
            and relative_path not in _AGY_DEFAULT_TEST_PATHS
            and relative_path != "tests/recovery/test_dead_agent_pipeline_matrix.py"
            and any(item.get_closest_marker(name) for name in ("subprocess_e2e", "live_agy"))
        ):
            item.add_marker("smoke")


if TYPE_CHECKING:
    from collections.abc import Generator

    from git import Repo


def _reset_rich_style_color_caches() -> None:
    if "rich.style" in sys.modules:
        rich_style = sys.modules["rich.style"]
        rich_style.Style.parse.cache_clear()
        rich_style.Style._add.cache_clear()


def _path_safe_node_name(nodeid: str) -> str:
    readable = re.sub(r"[^A-Za-z0-9._-]+", "_", nodeid).strip("_")[-80:]
    digest = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()[:10]
    return f"{readable}-{digest}"


def _apply_isolate_process_home(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:

    worker_root: str = _autouse_home_base(tmp_path_factory)
    unique_suffix: str = _path_safe_node_name(request.node.nodeid)
    fake_home: str = worker_root + "/" + unique_suffix + "/home"
    os.environ["HOME"] = fake_home
    os.environ["XDG_CONFIG_HOME"] = fake_home + "/.config"
    for var in (
        "RALPH_UPSTREAM_MCP_CONFIG",
        "RALPH_CYCLE_WARN_EPOCH",
        "RALPH_CYCLE_DEADLINE_EPOCH",
        "RALPH_DEV_WARN_EPOCH",
        "RALPH_DEV_DEADLINE_EPOCH",
    ):
        if var in os.environ:
            del os.environ[var]
    if os.environ.get("ANTHROPIC_API_KEY") != "test-dummy-key":
        os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
    if os.environ.get("OPENAI_API_KEY") != "test-dummy-key":
        os.environ["OPENAI_API_KEY"] = "test-dummy-key"
    if os.environ.get("CURSOR_API_KEY") != "test-dummy-key":
        os.environ["CURSOR_API_KEY"] = "test-dummy-key"
    config_dir = fake_home + "/.config"
    try:
        import ralph.config.loader as loader_mod
    except ImportError:
        loader_mod = sys.modules.get("ralph.config.loader")
    if loader_mod is not None:
        loader_mod.GLOBAL_CONFIG_PATH = Path(config_dir + "/ralph-workflow.toml")
        loader_mod.GLOBAL_AGENTS_CONFIG_PATH = Path(config_dir + "/ralph-workflow-agents.toml")
    try:
        state_store_mod = import_module("ralph.skills._state_store")
    except ImportError:
        state_store_mod = sys.modules.get("ralph.skills._state_store")
    if state_store_mod is not None:
        capabilities_path = Path(config_dir + "/ralph-workflow-capabilities.json")
        state_store_mod.DEFAULT_STATE_PATH = capabilities_path
        state_store_mod.default_state_path = lambda: capabilities_path
    agy_log_path = Path(fake_home + "/.gemini/antigravity-cli/cli.log")
    agy_diagnostic_mod = sys.modules.get("ralph.agents._agy_upstream_diagnostic")
    if agy_diagnostic_mod is not None:
        agy_diagnostic_mod._AGY_CLI_LOG_PATH = agy_log_path
    smoke_plumbing_mod = sys.modules.get("ralph.pipeline.plumbing.smoke_plumbing")
    if smoke_plumbing_mod is not None:
        smoke_plumbing_mod._AGY_CLI_LOG_PATH = agy_log_path


_autouse_home_base_cache: dict[int, tuple[pytest.TempPathFactory, str]] = {}


def _autouse_home_base(tmp_path_factory: pytest.TempPathFactory) -> str:
    cached = _autouse_home_base_cache.get(id(tmp_path_factory))
    if cached is not None:
        return cached[1]
    base = str(tmp_path_factory.getbasetemp() / "autouse-home")
    _autouse_home_base_cache[id(tmp_path_factory)] = (tmp_path_factory, base)
    return base


def _apply_isolate_pipeline_thread_locals() -> None:
    set_last_captured_session_id(None)
    set_last_captured_retry_intent(cleared_agent_retry_intent())
    clear_agent_effect_dependencies()
    clear_executors()


def _configure_repo_identity(repo: Repo) -> None:
    writer = repo.config_writer()
    try:
        writer.set_value("user", "name", "Test User")
        writer.set_value("user", "email", "test@example.com")
        writer.set_value("commit", "gpgSign", "false")
        writer.set_value("core", "logAllRefUpdates", "false")
        writer.set_value("core", "fsync", "none")
        writer.set_value("gc", "auto", "0")
    finally:
        writer.release()
    exclude_path = Path(repo.git_dir) / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    with exclude_path.open("a", encoding="utf-8") as f:
        f.write(".agent/\n")


@pytest.fixture(scope="session")
def _git_repo_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    template_root = tmp_path_factory.mktemp("git-template")
    fake_home = template_root / "home"
    fake_config = fake_home / ".config"
    fake_config.mkdir(parents=True)
    orig_home = os.environ.get("HOME")
    orig_xdg = os.environ.get("XDG_CONFIG_HOME")
    os.environ["HOME"] = str(fake_home)
    os.environ["XDG_CONFIG_HOME"] = str(fake_config)
    try:
        from git import Repo

        repo = Repo.init(template_root, initial_branch="main")
        try:
            _configure_repo_identity(repo)

            readme = template_root / "README.md"
            readme.write_text("test")
            repo.index.add(["README.md"])
            repo.index.commit("initial commit")
        finally:
            repo.close()
    finally:
        if orig_home is not None:
            os.environ["HOME"] = orig_home
        else:
            os.environ.pop("HOME", None)
        if orig_xdg is not None:
            os.environ["XDG_CONFIG_HOME"] = orig_xdg
        else:
            os.environ.pop("XDG_CONFIG_HOME", None)

    return template_root


_GIT_OBJECTS_PATH_SEGMENT = os.sep + ".git" + os.sep + "objects" + os.sep
_GIT_OBJECTS_INFO_SEGMENT = os.sep + ".git" + os.sep + "objects" + os.sep + "info" + os.sep


def _link_git_objects_or_copy(src: str, dst: str) -> None:
    if (
        _GIT_OBJECTS_PATH_SEGMENT in src
        and _GIT_OBJECTS_INFO_SEGMENT not in src
        and not Path(src).is_symlink()
    ):
        try:
            os.link(src, dst)
        except OSError:
            pass
        else:
            return
    shutil.copy2(src, dst)


@pytest.fixture
def tmp_git_repo(tmp_path: Path, _git_repo_template: Path) -> Path:
    repo_path = tmp_path / "repo"
    shutil.copytree(_git_repo_template, repo_path, copy_function=_link_git_objects_or_copy)
    return repo_path


@pytest.fixture
def sample_config_dict() -> dict[str, object]:
    return {
        "general": {
            "verbosity": 2,
            "developer_context": 1,
            "checkpoint_enabled": True,
        },
        "agents": {
            "claude": {
                "cmd": "claude",
                "output_flag": "--output-format=stream-json",
                "yolo_flag": "--permission-mode auto",
                "json_parser": "claude",
            },
            "opencode": {
                "cmd": "opencode",
                "output_flag": "--json-stream",
                "json_parser": "opencode",
            },
        },
        "agent_chains": {
            "development": ["claude", "opencode"],
            "review": ["claude"],
        },
    }


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    return workspace_dir


@pytest.fixture
def minimal_agents_policy() -> AgentsPolicy:
    from ralph.policy.models import AgentChainConfig, AgentDrainConfig, AgentsPolicy

    return AgentsPolicy(
        agent_chains={
            "planning": AgentChainConfig(agents=["claude"], max_retries=2),
            "development": AgentChainConfig(agents=["claude", "opencode"], max_retries=3),
            "development_analysis": AgentChainConfig(agents=["claude"], max_retries=2),
            "development_commit": AgentChainConfig(agents=["claude"], max_retries=2),
            "review": AgentChainConfig(agents=["claude"], max_retries=3),
            "review_analysis": AgentChainConfig(agents=["claude"], max_retries=2),
            "fix": AgentChainConfig(agents=["claude"], max_retries=3),
            "review_commit": AgentChainConfig(agents=["claude"], max_retries=2),
        },
        agent_drains={
            "planning": AgentDrainConfig(chain="planning"),
            "development": AgentDrainConfig(chain="development"),
            "development_analysis": AgentDrainConfig(chain="development_analysis"),
            "development_commit": AgentDrainConfig(chain="development_commit"),
            "review": AgentDrainConfig(chain="review"),
            "review_analysis": AgentDrainConfig(chain="review_analysis"),
            "fix": AgentDrainConfig(chain="fix"),
            "review_commit": AgentDrainConfig(chain="review_commit"),
        },
    )


@pytest.fixture
def minimal_pipeline_policy() -> PipelinePolicy:
    from ralph.policy.models import (
        PhaseDefinition,
        PhaseTransition,
        PipelinePolicy,
        RecoveryPolicy,
    )

    return PipelinePolicy(
        phases={
            "planning": PhaseDefinition(
                drain="planning",
                transitions=PhaseTransition(on_success="development"),
            ),
            "development": PhaseDefinition(
                drain="development",
                role="analysis",
                transitions=PhaseTransition(
                    on_success="development_commit",
                    on_loopback="development",
                ),
            ),
            "development_commit": PhaseDefinition(
                drain="development_commit",
                role="commit",
                transitions=PhaseTransition(
                    on_success="review",
                    on_failure="failed_terminal",
                ),
            ),
            "review": PhaseDefinition(
                drain="review",
                role="analysis",
                transitions=PhaseTransition(
                    on_success="review_commit",
                    on_loopback="fix",
                ),
            ),
            "fix": PhaseDefinition(
                drain="fix",
                transitions=PhaseTransition(on_success="review"),
            ),
            "review_commit": PhaseDefinition(
                drain="review_commit",
                role="commit",
                transitions=PhaseTransition(
                    on_success="complete",
                    on_failure="failed_terminal",
                ),
            ),
            "complete": PhaseDefinition(
                drain="development",
                transitions=PhaseTransition(
                    on_success="complete",
                    on_loopback="complete",
                ),
            ),
            "failed_terminal": PhaseDefinition(
                drain="development",
                role="terminal",
                terminal_outcome="failure",
                transitions=PhaseTransition(on_success="failed_terminal"),
            ),
        },
        entry_phase="planning",
        terminal_phase="complete",
        recovery=RecoveryPolicy(failed_route="failed_terminal"),
    )


@pytest.fixture
def memory_workspace() -> MemoryWorkspace:
    from ralph.workspace.memory import MemoryWorkspace

    ws = MemoryWorkspace()
    ws.write("PROMPT.md", "# Test Prompt\n\nThis is a test prompt.")
    return ws


@pytest.fixture
def mock_agent_invoker(
    memory_workspace: MemoryWorkspace,
) -> MockAgentInvoker:
    from tests.integration._mock_agent_invoker import MockAgentInvoker

    return MockAgentInvoker(memory_workspace)


@pytest.fixture
def temp_workspace(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def initial_state() -> PipelineState:
    from ralph.pipeline.state import PipelineState

    return PipelineState(
        phase="planning",
        policy_entry_phase="planning",
        budget_caps={"iteration": 5},
    )


@pytest.fixture
def default_policy() -> tuple[AgentsPolicy, PipelinePolicy, ArtifactsPolicy]:
    from ralph.policy.models import (
        AgentChainConfig,
        AgentDrainConfig,
        AgentsPolicy,
        ArtifactsPolicy,
        PhaseDefinition,
        PhaseTransition,
        PipelinePolicy,
        RecoveryPolicy,
    )

    agents_policy = AgentsPolicy(
        agent_chains={
            "planning": AgentChainConfig(agents=["claude"], max_retries=2),
            "development": AgentChainConfig(agents=["claude"], max_retries=3),
            "development_analysis": AgentChainConfig(agents=["claude"], max_retries=2),
            "development_commit": AgentChainConfig(agents=["claude"], max_retries=2),
            "planning_analysis": AgentChainConfig(agents=["claude"], max_retries=2),
        },
        agent_drains={
            "planning": AgentDrainConfig(chain="planning"),
            "development": AgentDrainConfig(chain="development"),
            "development_analysis": AgentDrainConfig(chain="development_analysis"),
            "development_commit": AgentDrainConfig(chain="development_commit"),
            "planning_analysis": AgentDrainConfig(chain="planning_analysis"),
        },
    )
    pipeline_policy = PipelinePolicy(
        phases={
            "planning": PhaseDefinition(
                drain="planning",
                transitions=PhaseTransition(on_success="development"),
            ),
            "planning_analysis": PhaseDefinition(
                drain="planning_analysis",
                role="analysis",
                transitions=PhaseTransition(on_success="development", on_loopback="planning"),
            ),
            "development": PhaseDefinition(
                drain="development",
                role="analysis",
                transitions=PhaseTransition(
                    on_success="development_commit",
                    on_loopback="development",
                ),
            ),
            "development_commit": PhaseDefinition(
                drain="development_commit",
                role="commit",
                transitions=PhaseTransition(
                    on_success="complete",
                    on_failure="failed_terminal",
                ),
            ),
            "complete": PhaseDefinition(
                drain="development",
                transitions=PhaseTransition(on_success="complete"),
            ),
            "failed_terminal": PhaseDefinition(
                drain="development",
                role="terminal",
                terminal_outcome="failure",
                transitions=PhaseTransition(on_success="failed_terminal"),
            ),
        },
        entry_phase="planning",
        terminal_phase="complete",
        recovery=RecoveryPolicy(failed_route="failed_terminal"),
    )
    return (agents_policy, pipeline_policy, ArtifactsPolicy())


@pytest.fixture
def cli_runner() -> object:
    from typer.testing import CliRunner

    return CliRunner()


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def config_with_test_agent() -> UnifiedConfig:
    from ralph.config.enums import AgentTransport
    from ralph.config.models import AgentConfig, UnifiedConfig

    return UnifiedConfig(
        agents={
            "test-agent": AgentConfig(
                cmd="claude",
                transport=AgentTransport.CLAUDE_INTERACTIVE,
            )
        },
    )


class _InstantBackoffClock:
    def __init__(self) -> None:
        self.current = 1000.0

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.current += seconds


@pytest.fixture
def instant_push_retries() -> Iterator[None]:
    from ralph.pipeline.integration_actions import install_executors, reset_executors

    token = install_executors(clock=_InstantBackoffClock())
    try:
        yield
    finally:
        reset_executors(token)
