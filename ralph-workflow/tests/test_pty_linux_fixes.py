from __future__ import annotations

import fcntl
import os
import select

import pytest

from ralph.process._pty_process import PtyProcess
from ralph.process.pty import read_master_chunk, spawn_pty_process


def test_read_master_chunk_raises_blocking_io_error_on_eagain() -> None:
    read_fd, write_fd = os.pipe()
    try:
        fcntl.fcntl(read_fd, fcntl.F_SETFL, os.O_NONBLOCK)
        with pytest.raises(BlockingIOError):
            read_master_chunk(read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_pty_process_close_with_sentinel_slave_fd() -> None:
    proc = PtyProcess(pid=1, master_fd=-1, slave_fd=-1)
    proc.close()
    proc.close()


def test_the_terminal_of_an_agent_does_not_echo_what_ralph_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_side: list[int] = []
    open_terminal = os.openpty

    def open_and_keep_the_agent_side() -> tuple[int, int]:
        master_fd, slave_fd = open_terminal()
        agent_side.append(os.dup(slave_fd))
        return master_fd, slave_fd

    monkeypatch.setattr(os, "openpty", open_and_keep_the_agent_side)
    monkeypatch.setattr(os, "fork", lambda: 999_998)
    proc = spawn_pty_process(["agy"], cwd=None, env=None)
    try:
        os.write(proc.master_fd, b"/exit\r\n")

        assert os.read(agent_side[0], 64) == b"/exit\n"
        with pytest.raises(BlockingIOError):
            read_master_chunk(proc.master_fd)
        os.write(agent_side[0], b"Submitted")
        assert read_master_chunk(proc.master_fd) == b"Submitted"
    finally:
        os.close(proc.master_fd)
        os.close(agent_side[0])


def test_read_master_chunk_returns_empty_on_pty_slave_close() -> None:
    master_fd, slave_fd = os.openpty()
    try:
        os.close(slave_fd)
        readable, _, _ = select.select([master_fd], [], [], 0.1)
        assert readable, "master fd must be readable (POLLHUP) after slave closes"
        result = read_master_chunk(master_fd)
        assert result == b""
    finally:
        os.close(master_fd)
