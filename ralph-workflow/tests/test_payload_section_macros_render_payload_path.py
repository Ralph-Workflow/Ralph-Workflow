from __future__ import annotations

from pathlib import Path

import pytest

from ralph.prompts.template_engine import render_template
from ralph.prompts.template_rendering_error import TemplateRenderingError

_PARTIAL_NAME = "shared/_payload_section"
_IMPORT_MACROS = (
    "{% from 'shared/_payload_section.j2' import render_payload_section, render_payload_path %}"
)


def _payload_section_partial() -> dict[str, str]:
    jinja_path = (
        Path(__file__).parent.parent
        / "ralph"
        / "prompts"
        / "templates"
        / "shared"
        / "_payload_section.jinja"
    )
    return {_PARTIAL_NAME: jinja_path.read_text(encoding="utf-8")}


def _render(macro_call: str, variables: dict[str, str]) -> str:
    template = _IMPORT_MACROS + macro_call
    return render_template(template, variables, _payload_section_partial())


class TestRenderPayloadPath:
    def test_emits_file_path_reference(self) -> None:
        result = _render(
            "{{ render_payload_path('PLAN', PLAN_PATH) }}",
            {"PLAN_PATH": ".agent/PLAN.md"},
        )
        assert "`.agent/PLAN.md`" in result
        assert "PLAN:" in result

    def test_path_reference_includes_read_instruction(self) -> None:
        result = _render(
            "{{ render_payload_path('PROMPT', PRODUCT_CRITERIA_PATH) }}",
            {"PRODUCT_CRITERIA_PATH": ".agent/PRODUCT_CRITERIA.md"},
        )
        assert "Read the complete prompt" in result

    def test_path_reference_says_how_to_read_a_file_that_comes_back_cut(self) -> None:
        result = _render(
            "{{ render_payload_section('ANALYSIS FEEDBACK', '', FEEDBACK_PATH) }}",
            {"FEEDBACK_PATH": ".agent/PLANNING_ANALYSIS_DECISION.md"},
        )
        assert "comes back cut" in result
        assert "`offset`" in result
        assert "`limit` 3000" in result
        assert "`truncated` is false" in result

    def test_cut_file_guidance_names_the_reader_as_the_client_does(self) -> None:
        template = _IMPORT_MACROS.replace(" %}", " with context %}")
        result = render_template(
            template + "{{ render_payload_path('PLAN', PLAN_PATH) }}",
            {"PLAN_PATH": ".agent/PLAN.md", "READ_FILE_TOOL_NAME": "mcp__ralph__read_file"},
            _payload_section_partial(),
        )
        assert "in parts with `mcp__ralph__read_file`" in result

    def test_raises_when_path_is_empty_string(self) -> None:
        with pytest.raises(TemplateRenderingError, match="path must not be empty"):
            _render(
                "{{ render_payload_path('PLAN', PLAN_PATH) }}",
                {"PLAN_PATH": ""},
            )

    def test_never_inlines_content(self) -> None:
        result = _render(
            "{{ render_payload_path('PLAN', PLAN_PATH) }}",
            {"PLAN_PATH": ".agent/PLAN.md"},
        )
        assert "x" * 200_000 not in result
        assert "`.agent/PLAN.md`" in result
