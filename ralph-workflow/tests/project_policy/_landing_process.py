from __future__ import annotations

import errno
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from ralph.cli.commands.stopped_run import settle_a_stopped_run
from ralph.project_policy.development_set_aside import development_work_set_aside
from ralph.workspace.scope import WorkspaceScope

pytestmark = pytest.mark.subprocess_e2e


KILLED_IN_A_COPY = "killed-in-a-copy"


def _other_disk(_source: Path, _target: Path) -> Path:
    raise OSError(errno.EXDEV, "Invalid cross-device link")


def _half_a_copy(source: Path, target: Path) -> None:
    content = source.read_bytes()
    target.write_bytes(content[: len(content) // 2])
    os.kill(os.getpid(), signal.SIGKILL)


def _run(root: Path, body: str | None) -> str:
    if body == KILLED_IN_A_COPY:
        with (
            patch.object(Path, "replace", _other_disk),
            patch.object(shutil, "copy2", _half_a_copy),
        ):
            return settle_a_stopped_run(WorkspaceScope(root), None, resume=True).blocker
    if body is None:
        return settle_a_stopped_run(WorkspaceScope(root), None, resume=True).blocker
    with development_work_set_aside(root):
        subprocess.run(("sh", "-c", body), cwd=root, check=True)
    return ""


def _child(root: str, body: str | None, path: str, said: str) -> None:
    code = 1
    try:
        os.environ["PATH"] = path
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        output = os.open(said, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        os.dup2(output, 1)
        os.dup2(output, 2)
        blocker = _run(Path(root), body)
        os.write(2, blocker.encode())
        code = int(blocker != "")
    finally:
        os._exit(code)


def main() -> None:
    if sys.argv[1:]:
        root, body = sys.argv[1:]
        raise SystemExit(_run(Path(root), body))
    for line in sys.stdin:
        request: dict[str, str | None] = json.loads(line)
        pid = os.fork()
        if pid == 0:
            _child(
                str(request["root"]), request["body"], str(request["path"]), str(request["said"])
            )
        print(pid, flush=True)
        print(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), flush=True)


if __name__ == "__main__":
    main()
