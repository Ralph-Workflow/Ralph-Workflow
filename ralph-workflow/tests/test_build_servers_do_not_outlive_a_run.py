from __future__ import annotations

from pathlib import Path

from ralph.agents.invoke.agent_temp_dir import contained_run_env
from ralph.mcp.tools.exec import run_command
from ralph.pipeline.publication_gate import check_publication_gate

# 2026-11-28 21:40: 121 idle MSBuild worker nodes (`/nodeReuse:true`) from agent builds,
# re-parented to launchd and waiting to be reused, held 7.7 GB and pushed the host 5.6 GB
# into swap. A process started for a run must not leave build servers behind it.
_PRINT_NODE_REUSE = 'printf "%s" "$MSBUILDDISABLENODEREUSE"'


def test_a_contained_run_turns_off_msbuild_node_reuse(tmp_path: Path) -> None:
    env = contained_run_env(tmp_path)

    assert env["MSBUILDDISABLENODEREUSE"] == "1"
    assert env["TMPDIR"] == env["TMP"] == env["TEMP"] == str(tmp_path)


def test_an_exec_command_cannot_leave_reusable_msbuild_nodes(tmp_path: Path) -> None:
    result = run_command("sh", ["-c", _PRINT_NODE_REUSE], tmp_path, 5000)

    assert result.stdout.decode() == "1"


def test_the_publication_gate_cannot_leave_reusable_msbuild_nodes(tmp_path: Path) -> None:
    command = f"{_PRINT_NODE_REUSE} > seen_node_reuse.txt"
    policy = tmp_path / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        f"# Verification policy\n\nRALPH-FACT: authoritative_verify_command: `{command}`\n",
        encoding="utf-8",
    )

    check_publication_gate(tmp_path, "HEAD", tree_of=lambda _root, _sha: "a" * 40)

    assert (tmp_path / "seen_node_reuse.txt").read_text(encoding="utf-8") == "1"
