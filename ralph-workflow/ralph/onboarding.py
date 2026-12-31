from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Final, Protocol, TypeGuard, cast

from ralph.program_name import STABLE_PROGRAM_NAME, started_command, started_program_name
from ralph.project_urls import GETTING_STARTED_URL, GITHUB_REPOSITORY_URL
from ralph.skills._agent_paths import sibling_agent_skill_roots

if TYPE_CHECKING:
    from pathlib import Path

GETTING_STARTED_DOC: Final[str] = GETTING_STARTED_URL
PROMPT_FILE: Final[str] = "PROMPT.md"
PROJECT_CANONICAL_SKILLS_PATH: Final[str] = "./.opencode/skills/"
PROJECT_SIBLING_SKILL_PATHS: Final[tuple[str, ...]] = (
    "./.claude/skills/",
    "./.codex/skills/",
    "./.gemini/antigravity-cli/skills/",
)
GITHUB_REPO: Final[str] = GITHUB_REPOSITORY_URL
ERROR_REPORTING_DISCLOSURE: Final[str] = (
    "Error reporting: Ralph Workflow sends anonymous crash data and performance metrics. "
    "No personal data is collected. See ~/.config/ralph-workflow-user.ini for details."
)
RUN_COMPLETION_STAR_CTA: Final[str] = (
    f"⭐ If Ralph Workflow saved you time, star the repo: {GITHUB_REPO}"
)
STARTER_PROMPT_SENTINEL: Final[str] = (
    "<!-- ralph:starter-prompt: edit this file before running `ralph` -->"
)


def github_star_cta() -> str:
    return (
        f"⭐ Star {GITHUB_REPO} so we know you're using it — "
        f"stars drive development priority. Run `{started_command('star')}` to star from your terminal."
    )


def getting_started_pointer_sentence() -> str:
    return f"New to Ralph Workflow? Read {GETTING_STARTED_DOC} for a step-by-step walkthrough."


def init_local_config_override_explanation() -> str:
    return "optional full local override copy of the user-global config set"


def init_help_text() -> str:
    explanation = init_local_config_override_explanation()
    return (
        "Initialize Ralph Workflow in the current directory (creates user-global config and "
        "PROMPT.md). Use `--init feature-spec`, `guardrail` (or `bug-fix`), `refactor`, "
        "`test-coverage`, or `docs` to choose a prompt shape. "
        f"Use `--init-local-config` only when you want an {explanation}. "
        "Also seeds project-scope skills and the batteries-included `.gitignore` when missing."
    )


def init_local_config_help_text() -> str:
    explanation = init_local_config_override_explanation()
    return (
        f"Create .agent/ config files as an {explanation}; auto-detects worktree scope "
        "in linked worktrees, or project scope otherwise. Use --scope {worktree,project} "
        "to select explicitly."
    )


def fresh_workspace_next_steps() -> tuple[str, ...]:
    return (
        "From a human-operated shell outside any Ralph-managed agent session, "
        f"run {started_command('--init')} to scaffold {PROMPT_FILE} and user-global config",
        f"Edit {PROMPT_FILE} with your task",
        f"From that same human-operated shell, run {started_program_name()} to start the pipeline",
    )


class _GlobalConfigDirResolver(Protocol):
    def __call__(self) -> Path: ...


def _is_global_config_dir_resolver(value: object) -> TypeGuard[_GlobalConfigDirResolver]:
    return callable(value)


def _global_main_config_path() -> Path:
    bootstrap = import_module("ralph.config.bootstrap")
    namespace = cast("dict[str, object]", bootstrap.__dict__)
    resolver = namespace.get("resolve_global_config_dir")
    if not _is_global_config_dir_resolver(resolver):
        msg = "ralph.config.bootstrap.resolve_global_config_dir must be callable"
        raise RuntimeError(msg)
    return resolver() / "ralph-workflow.toml"


def welcome_panel_next_steps() -> tuple[str, ...]:
    explanation = init_local_config_override_explanation()
    siblings = ", ".join(sibling.agent for sibling in sibling_agent_skill_roots())
    project_siblings = ", ".join(PROJECT_SIBLING_SKILL_PATHS)
    config_path = _global_main_config_path()
    return (
        f"Edit {PROMPT_FILE} with your implementation task",
        f"Run `{started_command('--diagnose')}` to check your setup",
        f"Run `{started_program_name()}` to start the pipeline",
        "Optional: install an AI agent if diagnose says none are available (for example, "
        "`claude`, `opencode`, `nanocoder`, or `agy`).",
        f"Optional: skills are in ~/.claude/skills/ and symlinked to {siblings}.",
        f"Optional: project skills are in {PROJECT_CANONICAL_SKILLS_PATH} and symlinked to "
        f"{project_siblings}; edit its SKILL.md to customize.",
        f"Optional: change which model does which job by editing section 1 (`[agent_chains]`) of {config_path}.",
        f"Optional: run {started_command('--init-local-config')} when this repo needs an {explanation}.",
    )


def fallback_next_steps() -> tuple[str, ...]:
    explanation = init_local_config_override_explanation()
    config_path = _global_main_config_path()
    return (
        f"Edit {PROMPT_FILE} with your implementation task",
        f"Run `{started_command('--diagnose')}` to check your setup",
        f"Run `{started_program_name()}` to start the pipeline",
        f"Optional: read {GETTING_STARTED_DOC} for the walkthrough.",
        "Optional: re-running init is idempotent; it does not overwrite your PROMPT.md or "
        "your skills/.gitignore customizations.",
        f"Optional: change which model does which job by editing section 1 (`[agent_chains]`) of {config_path}.",
        f"Optional: run {started_command('--init-local-config')} when this repo needs an {explanation}.",
    )


def resolve_starter_template(label: str | None) -> str:
    if not label:
        return starter_prompt_template()
    templates = {
        "feature-spec": (
            "# Goal\n\nAdd <feature> to <surface>. Keep the rest of the flow unchanged.\n\n"
            "## Acceptance criteria\n\n- <user action> now produces <expected result>\n"
            "- Existing behavior for <adjacent flow> stays unchanged\n"
            "- Tests cover the new behavior\n"
            "- Documentation or help text is updated if user-visible behavior changed\n"
        ),
        "guardrail": (
            "# Goal\n\nReject or block <invalid input / unsafe action> before <bad outcome> happens. "
            "Keep the normal success path unchanged.\n\n## Acceptance criteria\n\n"
            "- <invalid input> fails with a clear error or message\n"
            "- <bad side effect> does not happen for invalid input\n"
            "- Existing valid behavior stays unchanged\n"
            "- Tests cover the new validation or guardrail\n"
        ),
        "refactor": (
            "# Goal\n\nRefactor <module / component / command> to improve "
            "<maintainability / duplication / structure> without changing external behavior.\n\n"
            "## Acceptance criteria\n\n- Behavior stays the same for existing supported inputs\n"
            "- The targeted duplication or structural problem is reduced\n"
            "- Existing tests still pass\n"
            "- New or updated tests cover the area if needed to lock behavior in place\n"
        ),
        "test-coverage": (
            "# Goal\n\nAdd or improve automated tests for <feature / module / workflow>. "
            "Do not change production behavior unless a small testability fix is required.\n\n"
            "## Acceptance criteria\n\n- Tests cover the key success path for <feature>\n"
            "- Tests cover at least one important failure or edge case\n"
            "- Production changes stay minimal and scoped to testability if needed\n"
            "- The relevant test command passes\n"
        ),
        "docs": (
            "# Goal\n\nImprove <doc / README / onboarding page> so a new user can complete "
            "<specific outcome> without guessing.\n\n## Acceptance criteria\n\n"
            "- The doc clearly explains <specific concept or setup path>\n"
            "- Steps are ordered and runnable\n"
            "- Ambiguous wording or missing prerequisites are removed\n"
            "- The updated doc matches current behavior in the codebase\n"
        ),
    }
    selected = templates.get("guardrail" if label == "bug-fix" else label)
    if selected is None:
        raise ValueError(
            "Unknown PROMPT.md template "
            f"{label!r}. Valid templates: feature-spec, guardrail/bug-fix, refactor, "
            "test-coverage, docs."
        )
    return f"{STARTER_PROMPT_SENTINEL}\n\n{selected}"


def starter_prompt_template() -> str:
    return (
        STARTER_PROMPT_SENTINEL
        + "\n\n"
        + "PROMPT.md is the goal and acceptance-criteria document that Ralph Workflow reads "
        + "as its task input. Replace the example content below with YOUR task description, "
        + "then remove the sentinel comment at the top before running `ralph`.\n\n"
        + "# Goal\n\n"
        + "Add a /health endpoint to the example API that returns HTTP 200 with a JSON body"
        + ' `{"status": "ok"}`.\n'
        + "This endpoint should be unauthenticated and return a Content-Type of"
        + " application/json.\n"
        + "It is used by load balancers and uptime monitors to verify the service is"
        + " running.\n\n"
        + "## Context\n\n"
        + "- Main API entry point: `src/api/app.py`\n"
        + "- Existing route examples: `src/api/routes/`\n"
        + "- Dependencies and external services: see `README.md`\n\n"
        + "## Acceptance criteria\n\n"
        + "- GET /health returns HTTP 200\n"
        + "- Response body is valid JSON with `status` == `ok`\n"
        + "- A new test in `tests/` covers the new endpoint\n\n"
        + "## Notes\n\n"
        + "- Keep the prompt scoped — one user-visible outcome per run works best.\n"
        + "- Describe constraints (language, framework, test style) in Context above.\n\n"
        + "---\n\n"
        + "**Next steps**\n\n"
        + "1. Edit the sections above to describe YOUR task and remove the sentinel comment.\n"
        + f"2. Run `{STABLE_PROGRAM_NAME} --diagnose` to verify agents, MCP servers, and config "
        + "before the first real run.\n"
        + f"3. Run `{STABLE_PROGRAM_NAME}` to start the planning → development pipeline.\n"
    )


def missing_prompt_validation_hint() -> str:
    return (
        "PROMPT.md is the goal/acceptance-criteria document Ralph Workflow reads as its "
        f"task input. Run `{started_command('--init')}` to scaffold PROMPT.md and user-global config, "
        "then edit PROMPT.md with the task you want Ralph Workflow to run. "
        f"{getting_started_pointer_sentence()}"
    )


def starter_prompt_validation_hint() -> str:
    return (
        "Edit PROMPT.md to describe YOUR task and remove the `<!-- ralph:starter-prompt "
        "... -->` marker once you have replaced the example content. "
        f"{started_command('--diagnose')} is a recommended verification step after initialization. "
        f"Then re-run `{started_program_name()}`. New to Ralph Workflow? See {GETTING_STARTED_DOC} "
        "for a walkthrough."
    )
