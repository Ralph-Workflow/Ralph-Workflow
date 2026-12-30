from __future__ import annotations

from pathlib import Path

import pytest

import tests.conftest as conftest_module

RALPH_TEST_CHANGE_REASONS = {
    "test_a_provider_test_that_starts_real_processes_stays_opt_in": (
        "test files now declare their lane themselves, so the hook adds no marker; the declared "
        "marker alone keeps the test out of the default gate"
    ),
}


class _CollectedTest:
    def __init__(self, name: str, *markers: str) -> None:
        self.path = Path.cwd() / "tests" / name
        self.nodeid = f"tests/{name}::test_behaviour"
        self.markers = list(markers)

    def add_marker(self, marker: str) -> None:
        self.markers.append(marker)

    def get_closest_marker(self, name: str) -> str | None:
        return name if name in self.markers else None


def _markers_after_collection(*markers: str) -> list[str]:
    collected = _CollectedTest("test_agy_some_behaviour.py", *markers)
    conftest_module.pytest_collection_modifyitems([collected])
    return collected.markers


def test_a_fast_test_is_not_hidden_for_its_name() -> None:
    assert "smoke" not in _markers_after_collection()


@pytest.mark.parametrize("marker", ["subprocess_e2e", "live_agy"])
def test_a_provider_test_that_starts_real_processes_stays_opt_in(marker: str) -> None:
    assert _markers_after_collection(marker) == [marker]
