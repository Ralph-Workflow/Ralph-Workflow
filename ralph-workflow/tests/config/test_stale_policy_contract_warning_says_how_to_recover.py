from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.policy.loader import default_dir, load_policy

if TYPE_CHECKING:
    from pathlib import Path

_STALE_COMMIT_CONTRACT = """
[artifacts.development_superseded_commit_artifact]
drain = "commit"
artifact_type = "superseded_commit"
decision_vocabulary = []
prompt_template = "superseded_commit.jinja"
"""


def _warnings_while_loading(policy_dir: Path) -> list[str]:
    records: list[str] = []
    sink_id = logger.add(lambda message: records.append(str(message)), level="WARNING")
    try:
        load_policy(policy_dir)
    finally:
        logger.remove(sink_id)
    return [record for record in records if "using built-in default" in record]


def test_a_policy_file_with_a_stale_contract_names_a_fix_that_does_not_loop(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts.toml"
    defaults = (default_dir() / "artifacts.toml").read_text(encoding="utf-8")
    artifacts.write_text(defaults + _STALE_COMMIT_CONTRACT, encoding="utf-8")

    warnings = _warnings_while_loading(tmp_path)

    assert len(warnings) == 1
    assert f"Fix: correct {artifacts} or delete it to use the current defaults" in warnings[0]
