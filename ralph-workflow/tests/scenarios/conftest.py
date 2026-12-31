from __future__ import annotations

import pytest

from tests._scenario_git import SCENARIO_GIT_IDENTITY_ENV


@pytest.fixture(autouse=True)
def _scenario_git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in SCENARIO_GIT_IDENTITY_ENV.items():
        monkeypatch.setenv(key, value)
