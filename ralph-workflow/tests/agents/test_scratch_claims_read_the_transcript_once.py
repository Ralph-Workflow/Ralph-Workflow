from __future__ import annotations

import random
import re
import sys
from types import BuiltinMethodType
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.agent_scratch import TempRootCensus

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path
    from types import FrameType

_TEXT_SCANS = frozenset({"count", "find", "index", "partition", "split"})
_PATTERN_SCANS = frozenset({"search", "finditer", "findall", "split", "sub", "subn"})


class _CountingTranscript(str):
    scans = 0

    def __contains__(self, key: object) -> bool:
        self.scans += 1
        return isinstance(key, str) and super().find(key) >= 0


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    temp_root = (tmp_path / "tmp").resolve()
    workspace = (tmp_path / "workspace").resolve()
    temp_root.mkdir()
    workspace.mkdir()
    return temp_root, workspace


def _claimed_names(
    temp_root: Path, workspace: Path, names: Iterable[str], transcript: str
) -> set[str]:
    census = TempRootCensus.take(roots=(temp_root,))
    for name in names:
        (temp_root / name).touch()
    return {entry.name for entry in census.claimed_by(transcript, workspace)}


def _scans_for(tmp_path: Path, name_count: int) -> int:
    tmp_path.mkdir()
    temp_root, workspace = _roots(tmp_path)
    transcript = _CountingTranscript(f"ls {temp_root}/entry-1 {temp_root}/elsewhere\n" * 3)
    census = TempRootCensus.take(roots=(temp_root,))
    for number in range(name_count):
        (temp_root / f"entry-{number}").touch()
    scans = 0

    def observe(frame: FrameType, event: str, arg: object) -> None:
        nonlocal scans
        if event != "c_call" or not isinstance(arg, BuiltinMethodType):
            return
        on_text = arg.__name__ in _TEXT_SCANS and arg.__self__ is transcript
        on_pattern = arg.__name__ in _PATTERN_SCANS and "re.Pattern" in repr(arg)
        if on_text or on_pattern:
            scans += 1

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        claimed = census.claimed_by(transcript, workspace)
    finally:
        sys.setprofile(previous)
    assert claimed == (temp_root / "entry-1",)
    return scans + transcript.scans


def test_more_new_names_do_not_mean_more_reads_of_the_transcript(tmp_path: Path) -> None:
    few = _scans_for(tmp_path / "few", 2)
    many = _scans_for(tmp_path / "many", 300)

    assert few > 0
    assert many == few


@pytest.mark.parametrize(
    ("names", "mention", "expected"),
    [
        (("probe", "probe2", "probe.d", "probe-x"), "{root}/probe/a.py", {"probe"}),
        (("probe", "probe2"), "{root}/probe2", {"probe2"}),
        (("foo", "foo bar", "foo barn"), "'{root}/foo bar'", {"foo", "foo bar"}),
        (("+cache", "a+b", "a"), "{root}/+cache {root}/a+b", {"+cache", "a+b", "a"}),
        (("two\nlines", "two"), "{root}/two\nlines", {"two", "two\nlines"}),
        (("größe", "gr"), "{root}/größe", {"größe"}),
        (("probe",), "{root}/pro\nbe", set()),
        (("probe",), "{root}/probe\ufffd", {"probe"}),
        (("probe",), "{root}{root}/probe", {"probe"}),
        (("probe",), "{root}probe {root}/x/probe", set()),
        (("a.b",), "{root}/axb", set()),
    ],
)
def test_a_name_is_claimed_only_where_the_path_ends_after_it(
    tmp_path: Path, names: tuple[str, ...], mention: str, expected: set[str]
) -> None:
    temp_root, workspace = _roots(tmp_path)

    transcript = mention.replace("{root}", str(temp_root))

    assert _claimed_names(temp_root, workspace, names, transcript) == expected


def test_every_random_transcript_claims_exactly_the_names_a_search_per_name_finds(
    tmp_path: Path,
) -> None:
    temp_root, workspace = _roots(tmp_path)
    source = random.Random(20261230)
    letters = "ab.- +é\n"
    names = sorted(
        {
            source.choice("ab+é") + "".join(source.choices(letters, k=source.randrange(4)))
            for _ in range(80)
        }
    )
    census = TempRootCensus.take(roots=(temp_root,))
    for name in names:
        (temp_root / name).touch()

    pieces: list[str] = [f"{temp_root}/", f"{temp_root}", "/", *letters, "\ufffd"]
    for _ in range(200):
        transcript = "".join(source.choices(pieces, weights=[8, *[1] * 11], k=40))
        expected = {
            name
            for name in names
            if re.search(re.escape(f"{temp_root}/{name}") + r"(?![\w.-])", transcript)
        }

        assert {entry.name for entry in census.claimed_by(transcript, workspace)} == expected
