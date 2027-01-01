from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from tests.doc_roots import PACKAGE_DOCS_SPHINX_DIR, PACKAGE_ROOT, REPO_ROOT_DOCS_DIR

if TYPE_CHECKING:
    from pathlib import Path

_REGISTER: Final = REPO_ROOT_DOCS_DIR / "status" / "open-bugs.md"
_KNOWN_ISSUES: Final = PACKAGE_DOCS_SPHINX_DIR / "known-issues.md"
_FIELDS: Final = (
    "Priority",
    "Area",
    "Evidence",
    "State",
    "User page",
    "What happens",
    "Where",
    "Done when",
)
_ALLOWED: Final = {
    "Priority": {"high", "medium", "low"},
    "Evidence": {"seen in runs", "reproduced", "found in code"},
    "State": {"open", "fix in progress"},
}
_USER_PAGE: Final = re.compile(
    r"none|\[known issues\]\(\.\./\.\./ralph-workflow/docs/sphinx/known-issues\.md#([a-z0-9-]+)\)"
)
_STATUS_LINK: Final = re.compile(r"/blob/main/docs/status/open-bugs\.md#([a-z0-9-]+)\)")
_PLACE: Final = re.compile(r"`([^`]+)`(?: \(((?:`[^`]+`(?:, )?)+)\))?")


def _bugs() -> list[tuple[str, dict[str, str]]]:
    sections = _REGISTER.read_text(encoding="utf-8").split("\n### ")[1:]
    bugs: list[tuple[str, dict[str, str]]] = []
    for section in sections:
        lines = section.split("\n## ")[0].splitlines()
        fields = [line[4:].split(":** ", 1) for line in lines if line.startswith("- **")]
        assert tuple(name for name, _ in fields) == _FIELDS, lines[0]
        bugs.append((lines[0], {name: value.strip() for name, value in fields}))
    return bugs


def _sections_linking_to_bugs() -> dict[str, set[str]]:
    linked: dict[str, set[str]] = {}
    slug = ""
    for line in _KNOWN_ISSUES.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            title = line.lstrip("# ").lower()
            slug = re.sub(r"[^a-z0-9 -]", "", title).replace(" ", "-")
            linked[slug] = set()
        linked.setdefault(slug, set()).update(_STATUS_LINK.findall(line))
    return linked


def _missing_places(where: str) -> list[str]:
    missing: list[str] = []
    for file, names in _PLACE.findall(where):
        path: Path = PACKAGE_ROOT / file
        if not path.is_file():
            missing.append(file)
            continue
        source = path.read_text(encoding="utf-8")
        missing += [
            f"{file}: {name}"
            for name in re.findall(r"`([^`]+)`", names)
            if re.search(rf"\b{re.escape(name)}\b", source) is None
        ]
    return missing


def test_every_bug_has_a_unique_id_and_allowed_values() -> None:
    bugs = _bugs()
    ids = [bug_id for bug_id, _ in bugs]
    assert ids
    assert len(ids) == len(set(ids))
    for bug_id, fields in bugs:
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", bug_id), bug_id
        assert all(fields.values()), bug_id
        assert _USER_PAGE.fullmatch(fields["User page"]), bug_id
        for name, allowed in _ALLOWED.items():
            assert fields[name] in allowed, f"{bug_id}: {name}"


def test_bugs_are_ordered_by_priority() -> None:
    order = ("high", "medium", "low")
    priorities = [order.index(fields["Priority"]) for _, fields in _bugs()]
    assert priorities == sorted(priorities)


def test_every_named_place_exists_in_the_source() -> None:
    missing = {bug_id: _missing_places(fields["Where"]) for bug_id, fields in _bugs()}
    assert {bug_id: places for bug_id, places in missing.items() if places} == {}


def test_known_issues_and_the_register_link_to_each_other() -> None:
    from_register = {
        (match[1], bug_id)
        for bug_id, fields in _bugs()
        if (match := _USER_PAGE.fullmatch(fields["User page"])) and match[1]
    }
    from_known_issues = {
        (slug, bug_id) for slug, ids in _sections_linking_to_bugs().items() for bug_id in ids
    }
    assert from_register == from_known_issues
