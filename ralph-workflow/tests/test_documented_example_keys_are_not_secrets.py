from __future__ import annotations

import json

import pytest

from ralph.git.secret_content import secret_labels
from ralph.phases.commit_review import (
    DiffEntry,
    TripwireThresholds,
    evaluate_tripwires,
    surviving_unsafe_reason,
)

_SEED = "script/tests/test_policy_audits.py"
_REAL = "AKIA" + "Z7XY3QWERTY12345"


def _added(content: str) -> DiffEntry:
    return DiffEntry(
        path=_SEED,
        status="A",
        old_mode="000000",
        new_mode="100644",
        size=len(content),
        is_binary=False,
        content=content,
    )


def _secrets(content: str) -> list[str]:
    report = evaluate_tripwires([_added(content)], 10, TripwireThresholds())
    return [finding.message for finding in report.soft if finding.category == "secret"]


@pytest.mark.parametrize(
    "key",
    [
        "AKIAIOSFODNN7EXAMPLE",
        "ASIAIOSFODNN7EXAMPLE",
        "AKIAI44QH8DHBEXAMPLE",
        "ASIAI44QH8DHBEXAMPLE",
    ],
)
def test_a_key_from_the_aws_documentation_is_not_a_secret(key: str) -> None:
    assert _secrets(f'seeded.write_text("AWS_KEY = {key}")\n') == []


@pytest.mark.parametrize(
    "content",
    [
        f"AKIAIOSFODNN7EXAMPLE {_REAL}\n",
        f"{_REAL}  # AKIAIOSFODNN7EXAMPLE example\n",
        "AKIA" + "IOSFODNN8EXAMPLE\n",
        "AKIA" + "7XY3QWERTEXAMPLE\n",
        "AKIAIOSFODNN7EXAMPLE " + "ghp_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789\n",
    ],
)
def test_any_other_key_is_still_a_secret(content: str) -> None:
    assert len(_secrets(content)) == 1


def test_a_blocked_file_is_answered_with_what_to_do() -> None:
    findings = evaluate_tripwires([_added(_REAL)], 10, TripwireThresholds()).soft

    reason = surviving_unsafe_reason(findings)

    assert _SEED in reason
    assert _REAL not in reason
    assert "AKIAIOSFODNN7EXAMPLE" in reason
    assert "environment" in reason
    assert "Keep a file that other files need" in reason


_EXAMPLE_SECRETS = (
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "je7MtGbClwBF/2Zp9Utk/h3yCo8nvbEXAMPLEKEY",
)
_REAL_SECRET = "q7Rk/2Vd9sXw" + "Lm4TzB1nYc+8HuEa" + "J5PgKf3WoDi6"
_SPELLINGS = (
    "AWS_SECRET_ACCESS_KEY={}",
    "export AWS_SECRET_ACCESS_KEY='{}'",
    "aws_secret_access_key = {}",
    "Aws_Secret_Access_Key: {}",
    '"aws_secret_access_key": "{}"',
    "aws_secret_access_key => '{}'",
    'os.environ["AWS_SECRET_ACCESS_KEY"] = "{}"',
    'setenv("AWS_SECRET_ACCESS_KEY", "{}")',
    "ENV AWS_SECRET_ACCESS_KEY {}",
    "aws_secret_access_key: >-\n  {}",
    "aws_secret_access_key: |\n    {}",
    "aws_secret_access_key: |2-\r\n    {}",
    "- name: AWS_SECRET_ACCESS_KEY\n  value: {}",
    '- name: "AWS_SECRET_ACCESS_KEY"\r\n  value: "{}"',
    '"name": "AWS_SECRET_ACCESS_KEY", "value": "{}"',
    '"name": "AWS_SECRET_ACCESS_KEY",\n  "value": "{}"',
    'aws_secret_access_key: str = "{}"',
    'aws_secret_access_key: str | None = "{}"',
    'aws_secret_access_key: Final[str] = "{}"',
    '"SecretAccessKey": "{}"',
    "secretAccessKey: '{}'",
    "<SecretAccessKey>{}</SecretAccessKey>",
)


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_a_real_secret_access_key_beside_an_example_id_is_found(spelling: str) -> None:
    content = "aws_access_key_id = AKIAIOSFODNN7EXAMPLE\n" + spelling.format(_REAL_SECRET) + "\n"

    assert secret_labels(content) == ("AWS secret access key",)
    (message,) = _secrets(content)
    assert "AWS secret access key" in message
    assert _REAL_SECRET not in message


@pytest.mark.parametrize("spelling", _SPELLINGS)
@pytest.mark.parametrize("secret", _EXAMPLE_SECRETS)
def test_the_secret_access_keys_from_the_aws_documentation_are_accepted(
    spelling: str, secret: str
) -> None:
    assert secret_labels(spelling.format(secret)) == ()


def test_a_secret_inside_escaped_json_is_found() -> None:
    inner = json.dumps({"aws_secret_access_key": _REAL_SECRET})

    assert secret_labels(json.dumps({"body": inner})) == ("AWS secret access key",)


@pytest.mark.parametrize(
    "content",
    [
        "commit 87b2354f6995e82c03fe7c0178e97f379f05555a",
        f"checksum = {_REAL_SECRET}",
        "SecretAccessKey: 87b2354f6995e82c03fe7c0178e97f379f05555a",
        "aws_secret_access_key = os.environ['AWS_SECRET_ACCESS_KEY']",
        "AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY}",
        "aws_secret_access_key:\n  87b2354f6995e82c03fe7c0178e97f379f05555a",
        "aws_secret_access_key: |\n  see the vault\nrevision: 87b2354f6995e82c03fe7c0178e97f379f05555a",
        "- name: AWS_SECRET_ACCESS_KEY\n  valueFrom: vault\n- name: REVISION\n"
        "  value: 87b2354f6995e82c03fe7c0178e97f379f05555a",
        "aws_secret_access_key: str\nrevision = '87b2354f6995e82c03fe7c0178e97f379f05555a'",
        "SecretAccessKey rotation landed in\n87b2354f6995e82c03fe7c0178e97f379f05555a",
        f"aws_secret_access_key = {_REAL_SECRET}{_REAL_SECRET}",
    ],
)
def test_other_long_values_are_not_secrets(content: str) -> None:
    assert secret_labels(content) == ()


def test_a_long_run_of_blanks_does_not_slow_the_scan() -> None:
    assert secret_labels(f"aws_secret_access_key{' ' * 200_000}x") == ()
