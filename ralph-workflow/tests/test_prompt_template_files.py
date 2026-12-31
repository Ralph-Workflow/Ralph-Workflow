from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import ralph
from ralph.prompts.template_context import TemplateContext

_OVERWRITES_THE_WHOLE_WORKTREE = re.compile(
    r"git (?:checkout|restore)\b[^`\n]*?\s\.(?=[\s`;&|\"'\\]|$)"
    r"|git reset\b[^`\n]*--hard|git (?:stash|clean)\b|git archive\b[^`\n]*\|\s*tar\b",
    re.MULTILINE,
)
_FORBIDS = re.compile(r"\b(?:never|do not|don't|must not|forbidden)\b", re.IGNORECASE)


@lru_cache(maxsize=1)
def _default_context() -> TemplateContext:
    return TemplateContext.default()


def _source(name: str) -> str:
    return _default_context().registry.get_template(name.removesuffix(".jinja"))


def test_planning_templates_use_standard_markdown_artifact_tools() -> None:
    combined = "\n".join(
        _source(name)
        for name in (
            "planning.jinja",
            "planning_fallback.jinja",
            "planning_edit.jinja",
            "planning_edit_fallback.jinja",
            "planning_analysis.jinja",
        )
    )

    for retired in ("ralph_submit_plan_section", "ralph_finalize_plan", "ralph_edit_md_plan_step"):
        assert retired not in combined


def test_planning_partials_are_shared_by_every_authoring_variant() -> None:
    for name in (
        "planning.jinja",
        "planning_fallback.jinja",
        "planning_edit.jinja",
        "planning_edit_fallback.jinja",
    ):
        source = _source(name)
        assert "shared/_planning_thinking.j2" in source
        assert "shared/_planning_submission_mechanics.j2" in source


def test_analysis_prompt_requires_criterion_level_findings() -> None:
    source = _source("planning_analysis.jinja")

    assert "Criterion:" in source
    assert "parallel decomposition" in source


def _told_to_overwrite(text: str) -> list[str]:
    return [
        found.group()
        for line in text.splitlines()
        for found in _OVERWRITES_THE_WHOLE_WORKTREE.finditer(line)
        if _FORBIDS.search(line[: found.start()]) is None
    ]


def test_no_text_of_ralph_suggests_to_overwrite_the_whole_worktree() -> None:
    package = Path(ralph.__file__).parent
    texts = {
        path: path.read_bytes()
        for path in sorted(package.rglob("*"))
        if path.suffix in {".jinja", ".j2", ".md", ".toml", ".py"}
    }
    mentions_git = {path: raw.decode("utf-8") for path, raw in texts.items() if b"git " in raw}
    folders = {path.relative_to(package).parts[0] for path in mentions_git}
    assert {"prompts", "skills", "project_policy", "pipeline"} <= folders
    suggested = {
        str(path.relative_to(package)): commands
        for path, text in mentions_git.items()
        if (commands := _told_to_overwrite(text))
    }
    assert suggested == {}


def test_the_search_for_overwriting_commands_finds_them_and_accepts_a_warning() -> None:
    for command in (
        "git checkout {{ REF }} -- .",
        "git restore --source=<ref> .",
        "git reset -q --hard HEAD",
        "git stash",
        "git clean -fd",
        "git archive <ref> | tar -x",
    ):
        assert _told_to_overwrite(f"To inspect it: `{command}`") != []
        assert _told_to_overwrite(f"Never run `{command}`.") == []
    assert _told_to_overwrite("`git show <ref>:<path> > <path>`, `git checkout -- a.py`") == []
