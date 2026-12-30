from __future__ import annotations

import pytest

from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.text_edits import (
    AppliedTextEdits,
    RejectedTextEdits,
    TextEdit,
    TextEditAnchor,
    apply_text_edits,
    parse_text_edits,
)


def _edited(text: str, *edits: dict[str, object]) -> str:
    outcome = apply_text_edits(text, parse_text_edits({"edits": list(edits)}), label="a")
    assert isinstance(outcome, AppliedTextEdits)
    return outcome.content


@pytest.mark.parametrize(
    ("value", "content"), [(True, "b b"), ("true", "b b"), (False, "b a"), ("false", "b a")]
)
def test_every_match_is_replaced_on_request(value: object, content: str) -> None:
    assert _edited("a a", {"oldText": "a", "newText": "b", "replaceAll": value}) == content


def test_a_replacement_that_holds_the_old_text_is_not_replaced_again() -> None:
    assert _edited("a a", {"oldText": "a", "newText": "aa", "replaceAll": True}) == "aa aa"


def test_a_value_that_is_neither_is_refused() -> None:
    with pytest.raises(InvalidParamsError, match="'replaceAll' must be true or false"):
        parse_text_edits({"edits": [{"oldText": "a", "newText": "b", "replaceAll": "all"}]})


@pytest.mark.parametrize(
    ("strategy", "last_line", "applies"),
    [("within_target", 1, False), ("all_in_target", 1, False), ("all_in_target", 2, True)],
)
def test_an_anchored_edit_does_not_leave_its_target(
    strategy: str, last_line: int, applies: bool
) -> None:
    anchor = TextEditAnchor(start_line=1, end_line=last_line, match_strategy=strategy)
    edit = TextEdit(old_text="a", new_text="b", replace_all=True)
    outcome = apply_text_edits("a\na\n", [edit], label="a", anchor=anchor)
    assert isinstance(outcome, RejectedTextEdits) is not applies
