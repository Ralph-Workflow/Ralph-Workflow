from __future__ import annotations

import ast
import json
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from ralph import test_suites
from ralph.checked_accessors import as_mapping, loads_json
from ralph.process._spawn_env import sanitize_process_environment
from ralph.test_suites import partition_selected_files, run_test_suites
from ralph.verify_budget import contended_step_timeout, host_load_share
from ralph.verify_timeout import DEFAULT_SUITE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence

    from ralph.test_suites import ShardProcess

FILE_TIMES_OPTION: Final = "--ralph-file-times"
_TABLE_NAME: Final = "_DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES"
_TABLE_PATTERN: Final = re.compile(
    rf"^{_TABLE_NAME}: Mapping\[str, int\] = \{{\n(?:    .*\n)*\}}\n", re.MULTILINE
)
_TOLERATED_WEIGHT_ERROR: Final = 4
_USAGE: Final = (
    "usage: python -m ralph.testing.shard_weights measure TIMES.json\n"
    "       python -m ralph.testing.shard_weights apply TIMES.json [TIMES.json ...]"
)


class FileTimes:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.perf_counter) -> None:
        self._path = path
        self._clock = clock
        self._seconds: dict[str, float] = {}

    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, object, object]:
        started_at = self._clock()
        result = yield
        path = item.nodeid.split("::", 1)[0]
        self._seconds[path] = self._seconds.get(path, 0.0) + self._clock() - started_at
        return result

    pytest.hookimpl(pytest_runtest_protocol, wrapper=True, tryfirst=True)

    def pytest_sessionfinish(self) -> None:
        self._path.write_text(json.dumps(self._seconds), encoding="utf-8")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(FILE_TIMES_OPTION, action="store", default=None)


def pytest_configure(config: pytest.Config) -> None:
    option: object = config.getoption(FILE_TIMES_OPTION)
    if isinstance(option, str):
        config.pluginmanager.register(FileTimes(Path(option)), "ralph-file-times")


def timed_command(command: Sequence[str], times_path: Path) -> tuple[str, ...]:
    return (
        *command,
        "-p",
        "ralph.testing.shard_weights",
        FILE_TIMES_OPTION,
        str(times_path),
    )


def _read_times(path: Path) -> dict[str, float]:
    loaded = as_mapping(loads_json(path.read_text(encoding="utf-8")), field=str(path))
    return {name: float(str(seconds)) for name, seconds in loaded.items()}


def median_times(measurements: Iterable[Mapping[str, float]]) -> dict[str, float]:
    collected: dict[str, list[float]] = {}
    for measurement in measurements:
        for path, seconds in measurement.items():
            collected.setdefault(path, []).append(seconds)
    return {path: statistics.median(seconds) for path, seconds in collected.items()}


def _weight(seconds: float) -> int:
    return max(1, round(seconds / test_suites._WEIGHT_SECONDS_PER_UNIT))


def _default_weight(cwd: Path, path: str) -> int:
    source = (cwd / path).read_text(encoding="utf-8")
    return test_suites._weight_from_test_count(test_suites._fast_test_count(source))


def measured_table(
    current: Mapping[str, int], times: Mapping[str, float], defaults: Mapping[str, int]
) -> dict[str, int]:
    table = {path: weight for path, weight in current.items() if path not in times}
    for path, seconds in times.items():
        weight = _weight(seconds)
        if abs(weight - defaults[path]) > _TOLERATED_WEIGHT_ERROR:
            table[path] = weight
    return dict(sorted(table.items()))


def rewrite_table(source: str, table: Mapping[str, int]) -> str:
    entries = "".join(f'    "{path}": {table[path]},\n' for path in sorted(table))
    block = f"{_TABLE_NAME}: Mapping[str, int] = {{\n{entries}}}\n"
    matches = tuple(_TABLE_PATTERN.finditer(source))
    if len(matches) != 1:
        raise ValueError(f"{_TABLE_NAME} was found {len(matches)} times")
    rewritten = source[: matches[0].start()] + block + source[matches[0].end() :]
    ast.parse(rewritten)
    return rewritten


def longest_shards(
    lanes: Iterable[tuple[tuple[str, ...], int]],
    weights: Mapping[str, int],
    times: Mapping[str, float],
) -> tuple[float, ...]:
    return tuple(
        max(
            sum(times.get(path, 0.0) for path in shard)
            for shard in partition_selected_files(
                files,
                worker_count=shard_count,
                file_weights={path: weights[path] for path in files},
            )
        )
        for files, shard_count in lanes
    )


def _measure(cwd: Path, output: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="ralph-file-times-") as directory:
        shard_times: list[Path] = []

        def spawn(command: Sequence[str], *, cwd: Path, env: Mapping[str, str]) -> ShardProcess:
            shard_times.append(Path(directory) / f"{len(shard_times)}.json")
            return test_suites._default_spawner(
                timed_command(command, shard_times[-1]), cwd=cwd, env=env
            )

        result = run_test_suites(
            cwd=cwd,
            suite_timeout_seconds=contended_step_timeout(
                DEFAULT_SUITE_TIMEOUT_SECONDS, host_load_share()
            ),
            spawner=spawn,
        )
        if result != 0:
            print("the measuring run failed, so no times were written", file=sys.stderr)
            return result
        times = {
            path: round(seconds, 3)
            for shard in shard_times
            for path, seconds in _read_times(shard).items()
        }
    output.write_text(json.dumps(times, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(times)} test files took {sum(times.values()):.1f}s together: {output}")
    return 0


def _apply(cwd: Path, measurements: Sequence[Path]) -> int:
    times = median_times(_read_times(path) for path in measurements)
    files, _, required_files, required_shards = test_suites._select_test_files(
        cwd=cwd,
        file_discoverer=test_suites.discover_test_files,
        profile=None,
        auto_integrate_e2e_only=False,
        subprocess_e2e_only=False,
    )
    selected = (*files, *required_files)
    times = {path: seconds for path, seconds in times.items() if path in set(selected)}
    current = {
        path: weight
        for path, weight in test_suites._DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES.items()
        if (cwd / path).is_file()
    }
    defaults = {
        path: _default_weight(cwd, path)
        if path in current
        else test_suites._test_file_weight(cwd, path)
        for path in selected
    }
    table = measured_table(current, times, defaults)
    lanes = (
        (files, int(test_suites._pytest_workers())),
        (required_files, required_shards or 1),
    )
    for name, weights in (("before", current), ("after", table)):
        longest = longest_shards(lanes, {**defaults, **weights}, times)
        print(f"{name}: longest shard per lane {', '.join(f'{value:.1f}s' for value in longest)}")
    source_path = cwd / "ralph" / "test_suites.py"
    source_path.write_text(
        rewrite_table(source_path.read_text(encoding="utf-8"), table), encoding="utf-8"
    )
    print(f"{len(table)} weights written, {len(selected) - len(times)} files without a measurement")
    return 0


def main(argv: Sequence[str]) -> int:
    sanitize_process_environment()
    match tuple(argv):
        case ("measure", output):
            return _measure(Path.cwd(), Path(output))
        case ("apply", *measurements) if measurements:
            return _apply(Path.cwd(), [Path(path) for path in measurements])
        case _:
            raise SystemExit(_USAGE)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
