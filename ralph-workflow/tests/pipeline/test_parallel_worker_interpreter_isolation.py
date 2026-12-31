from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline import fan_out
from ralph.process.manager import ProcessTerminationIssuer, SpawnOptions, get_process_manager

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_parallel_worker_interpreter_ignores_broken_ralph_in_its_working_directory": (
        "the worker ignores PYTHONPATH on purpose and loads the installed Ralph Workflow, so in "
        "a git worktree that borrows another environment the exact path differed although the "
        "worker was isolated; the test now asks what it is about: Ralph Workflow is not loaded "
        "from the folder the worker runs in"
    ),
}


def test_parallel_worker_interpreter_ignores_broken_ralph_in_its_working_directory(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    broken_pkg = workspace / "ralph"
    broken_pkg.mkdir(parents=True)
    (broken_pkg / "__init__.py").write_text(
        "<<<<<<< HEAD\n=======\n>>>>>>> 42d31a5dd (conflicted checkout)\n",
        encoding="utf-8",
    )
    command = fan_out.parallel_worker_command()
    interpreter = command[: command.index("-m")]
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "import ralph\n"
        "loaded = Path(ralph.__file__).resolve()\n"
        "sys.exit(3 if loaded.is_relative_to(Path.cwd().resolve()) else 0)\n"
    )
    proc = get_process_manager().spawn(
        [*interpreter, "-c", probe],
        SpawnOptions(cwd=str(workspace), label="parallel-worker-isolation-test-child"),
    )
    try:
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill(issuer=ProcessTerminationIssuer.OPERATOR)
            proc.wait(timeout=2)

    assert command[command.index("-m") + 1] == "ralph"
    assert rc == 0
