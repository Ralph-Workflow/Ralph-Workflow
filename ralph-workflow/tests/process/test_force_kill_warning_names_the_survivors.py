from __future__ import annotations

from ralph.process.manager import describe_termination_survivors


def test_a_root_that_outlived_its_terminate_is_named_as_the_survivor() -> None:
    message = describe_termination_survivors(98038, (98038, 98041))

    assert message.startswith("Process 98038 survived graceful terminate")
    assert "escalating to force kill" in message


def test_a_root_that_exited_on_terminate_is_not_reported_as_surviving() -> None:
    message = describe_termination_survivors(98038, (98041, 98044))

    assert "98038 survived" not in message
    assert "98038 exited on graceful terminate" in message
    assert "2 descendant(s) (98041, 98044) survived" in message
    assert "escalating to force kill" in message
