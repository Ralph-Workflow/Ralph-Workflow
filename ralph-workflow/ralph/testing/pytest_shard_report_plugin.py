from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ralph.test_suites import SHARD_REPORT_FINISHED, SHARD_REPORT_OPTION

if TYPE_CHECKING:
    import pytest


class _ShardReport:
    def __init__(self, path: Path) -> None:
        self._path = path

    def _write(self, line: str) -> None:
        with self._path.open("a", encoding="utf-8") as report:
            report.write(f"{line}\n")

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self._write(report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
            self._write(report.nodeid)

    def pytest_sessionfinish(self) -> None:
        self._write(SHARD_REPORT_FINISHED)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(SHARD_REPORT_OPTION, action="store", default=None)


def pytest_configure(config: pytest.Config) -> None:
    option: object = config.getoption(SHARD_REPORT_OPTION)
    if isinstance(option, str) and not hasattr(config, "workerinput"):
        config.pluginmanager.register(_ShardReport(Path(option)), "ralph-shard-report")
