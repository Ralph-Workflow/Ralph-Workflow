from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_ROOT = Path(__file__).resolve().parents[1]
_ENGINE = "ralph.pipeline.effect_executor"
_WATCHER = f"""
import os
import sys
from pathlib import Path


def _note(process):
    state = "loaded" if {_ENGINE!r} in sys.modules else "absent"
    (Path(os.environ["ENGINE_NOTES"]) / process).write_text(state)


def pytest_sessionstart(session):
    _note("controller" if session.config.getoption("numprocesses", None) else "test-process")
"""


def _engine_after_a_run(tmp_path: Path, *options: str, **more_env: str) -> dict[str, str]:
    (tmp_path / "engine_watcher.py").write_text(_WATCHER, encoding="utf-8")
    notes = tmp_path / "notes"
    notes.mkdir()

    completed = subprocess.run(
        (
            *(sys.executable, "-m", "pytest", "tests/test_visual_smoke.py", "-q", *options),
            *("-m", "smoke", "-p", "engine_watcher", "-p", "no:cacheprovider"),
            *("--basetemp", str(tmp_path / "base")),
        ),
        cwd=_ROOT,
        env={
            **{name: value for name, value in os.environ.items() if "PYTEST" not in name},
            "PYTHONPATH": f"{_ROOT}:{tmp_path}",
            "ENGINE_NOTES": str(notes),
            **more_env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=25,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    return {note.name: note.read_text(encoding="utf-8") for note in notes.iterdir()}


def test_the_controller_skips_the_engine_and_a_worker_has_it_before_its_first_test(
    tmp_path: Path,
) -> None:
    notes = _engine_after_a_run(tmp_path, "-n", "1")

    assert notes["controller"] == "absent"
    assert notes["test-process"] == "loaded"


@pytest.mark.parametrize(
    ("options", "more_env"),
    [((), {"PYTEST_XDIST_WORKER": "gw0"}), (("--dist", "worksteal"), {})],
    ids=["inside_a_worker", "distribution_without_workers"],
)
def test_a_run_without_workers_has_the_engine_before_its_first_test(
    tmp_path: Path, options: tuple[str, ...], more_env: dict[str, str]
) -> None:
    assert _engine_after_a_run(tmp_path, *options, **more_env) == {"test-process": "loaded"}
