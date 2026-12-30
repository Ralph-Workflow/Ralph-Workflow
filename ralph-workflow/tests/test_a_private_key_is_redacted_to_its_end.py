from __future__ import annotations

import random
import string
import time

import pytest

from ralph.git.secret_content import redact_secrets

_DASHES = "-" * 5
_BASE64 = string.ascii_letters + string.digits + "+/"


def _begin(kind: str = "RSA ", tail: str = "") -> str:
    return f"{_DASHES}BEGIN {kind}PRIVATE KEY{tail}{_DASHES}"


def _end(kind: str = "RSA ", tail: str = "") -> str:
    return f"{_DASHES}END {kind}PRIVATE KEY{tail}{_DASHES}"


def _body(lines: int = 6) -> list[str]:
    source = random.Random(7)
    return ["MIIEpAIBAAKCAQEA" + "".join(source.choices(_BASE64, k=48)) for _ in range(lines)]


def _leaks(text: str, body: list[str]) -> list[str]:
    return [line for line in body if line[:20] in text or line[-20:] in text]


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "    ",
        "E       ",
        "+",
        "> ",
        "web-1  | ",
        "2026-12-30T10:00:0{n}.12Z INFO ",
        "[{n}/12] ",
        "config/key.pem:{n}: ",
    ],
)
@pytest.mark.parametrize("ends", [True, False])
@pytest.mark.parametrize(
    "headers", [[], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0123456789ABCDEF", ""]]
)
def test_no_line_of_a_private_key_is_shown(prefix: str, headers: list[str], *, ends: bool) -> None:
    body = _body()
    lines = [_begin(), *headers, *body, *([_end(), "2 failed"] if ends else [])]
    text = "\n".join(
        ["step one", *(prefix.replace("{n}", str(n + 7)) + line for n, line in enumerate(lines))]
    )

    shown = redact_secrets(text)

    assert _leaks(shown, body) == []
    assert "DEK-Info" not in shown
    assert shown.startswith("step one\n")
    assert "[redacted: private key]" in shown
    assert shown.endswith("2 failed") is ends


@pytest.mark.parametrize(
    ("kind", "tail"),
    [("", ""), ("ENCRYPTED ", ""), ("OPENSSH ", ""), ("EC ", ""), ("PGP ", " BLOCK")],
)
def test_every_kind_of_private_key_is_redacted(kind: str, tail: str) -> None:
    body = _body()
    text = "\n".join([_begin(kind, tail), *body, _end(kind, tail), "after"])

    assert redact_secrets(text) == "[redacted: private key]\nafter"


@pytest.mark.parametrize("ends", [True, False])
def test_a_key_written_on_one_line_is_redacted(*, ends: bool) -> None:
    body = _body()
    closing = f"\\n{_end()}\\n" if ends else ""
    text = f'{{"private_key": "{_begin()}\\n' + "\\n".join(body) + f'{closing}", "id": 1}}'

    assert _leaks(redact_secrets(text), body) == []


def test_a_key_after_an_assignment_is_redacted() -> None:
    body = _body()
    text = "\n".join([f'E   key = "{_begin()}', *(f"E   {line}" for line in body), "2 failed"])

    assert _leaks(redact_secrets(text), body) == []


def test_a_key_in_a_table_is_redacted() -> None:
    body = _body()
    text = "\n".join(f"| {line} |" for line in [_begin(), *body])

    assert _leaks(redact_secrets(text), body) == []


def test_two_keys_leave_the_text_between_them() -> None:
    body = _body()
    key = "\n".join([_begin(), *body, _end()])

    shown = redact_secrets(f"{key}\nbetween\n{key}\nafter")

    assert shown == "[redacted: private key]\nbetween\n[redacted: private key]\nafter"


@pytest.mark.parametrize(
    "text",
    [
        f"assert '{_begin()}' in text\nsrc/ProjectNames/KeyLoader.py:12: AssertionError\n1 failed",
        f"the file must start with {_begin()}\nFAILED tests/test-key.py\nand end with {_end()}",
        f"{_begin()}\nFAILED tests/test_key.py::test_reads_a_key - ValueError\n1 failed",
    ],
)
def test_text_that_only_names_the_marker_stays_readable(text: str) -> None:
    shown = redact_secrets(text)

    assert shown == text.replace(_begin(), "[redacted: private key]")


@pytest.mark.parametrize(
    "text",
    ["the private key is missing", "BEGIN PRIVATE KEY", "-- BEGIN RSA PRIVATE KEY --", _end()],
)
def test_ordinary_text_about_private_keys_is_unchanged(text: str) -> None:
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "following",
    [
        "E   UnsupportedAlgorithmException",
        "TestPrivateKeyLoader",
        "src/ProjectNames/KeyLoader",
        "src/ProjectNames/KeyLoader/tests/integration/TestsForTheKeyLoader/Helpers/Loader",
    ],
)
def test_a_failure_after_a_named_marker_stays_readable(following: str) -> None:
    text = f"E   ValueError: bad header {_begin()}\n{following}\nFAILED tests/a.py"

    shown = redact_secrets(text)

    assert shown.splitlines()[1:] == [following, "FAILED tests/a.py"]


def test_many_markers_on_one_line_are_read_once() -> None:
    marker = _begin()
    text = f"{marker} " * (200_000 // len(marker))
    started = time.process_time()

    shown = redact_secrets(text)

    assert time.process_time() - started < 0.8
    assert "BEGIN" not in shown
