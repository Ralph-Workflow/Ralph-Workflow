from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.workspace import (
    WORKSPACE_METADATA_READ_CAPABILITY,
    WORKSPACE_READ_CAPABILITY,
    handle_directory_tree,
    handle_list_directory,
)
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    root = tmp_path / "ws"
    outside = tmp_path / "outside"
    (root / "docs").mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("secret\n")
    (root / "docs" / "guide.md").write_text("guide\n")
    (root / "secret-link").symlink_to(outside / "secret.txt")
    (root / "outside-link").symlink_to(outside)
    (root / "guide-link").symlink_to("docs/guide.md")
    (root / "docs-link").symlink_to(root / "docs")
    return FsWorkspace(root)


@pytest.mark.parametrize(
    "use",
    [
        pytest.param(lambda ws: ws.read("secret-link"), id="read"),
        pytest.param(lambda ws: ws.read("outside-link/secret.txt"), id="read-below"),
        pytest.param(lambda ws: ws.read_lines("secret-link"), id="read_lines"),
        pytest.param(lambda ws: ws.read_bytes("secret-link"), id="read_bytes"),
        pytest.param(lambda ws: ws.snapshot("secret-link"), id="snapshot"),
        pytest.param(lambda ws: ws.absolute_path("secret-link"), id="absolute_path"),
        pytest.param(lambda ws: ws.stat("secret-link"), id="stat"),
        pytest.param(lambda ws: ws.list_dir("outside-link"), id="list_dir"),
        pytest.param(lambda ws: ws.iter_files("outside-link"), id="iter_files"),
        pytest.param(lambda ws: ws.write("secret-link", "x"), id="write"),
        pytest.param(lambda ws: ws.append("outside-link/new.txt", "x"), id="append"),
        pytest.param(lambda ws: ws.copy("secret-link", "copy.txt"), id="copy"),
        pytest.param(lambda ws: ws.move("docs/guide.md", "outside-link/g.md"), id="move"),
        pytest.param(lambda ws: ws.delete("outside-link/secret.txt"), id="delete-below"),
    ],
)
def test_a_link_that_leads_outside_is_refused(
    workspace: FsWorkspace, use: Callable[[FsWorkspace], object]
) -> None:
    with pytest.raises(ValueError, match="resolves outside workspace root"):
        use(workspace)

    outside = workspace.root.parent / "outside"
    assert [path.name for path in outside.iterdir()] == ["secret.txt"]
    assert (outside / "secret.txt").read_text() == "secret\n"


def test_a_link_inside_the_workspace_still_works(workspace: FsWorkspace) -> None:
    assert workspace.read("guide-link") == "guide\n"
    assert workspace.read("docs-link/guide.md") == "guide\n"


def test_a_link_into_another_allowed_root_still_works(workspace: FsWorkspace) -> None:
    root = workspace.root
    shared = FsWorkspace(root, allowed_roots=[root, root.parent / "outside"])

    assert shared.read("secret-link") == "secret\n"


@pytest.mark.parametrize("name", ["secret-link", "outside-link"])
def test_the_link_itself_can_be_renamed_and_removed(workspace: FsWorkspace, name: str) -> None:
    workspace.move(name, "renamed")
    workspace.delete("renamed")

    assert not (workspace.root / "renamed").is_symlink()
    assert (workspace.root.parent / "outside" / "secret.txt").exists()


def test_a_file_walk_leaves_out_links_that_lead_outside(workspace: FsWorkspace) -> None:
    assert sorted(workspace.iter_files("")) == ["docs/guide.md", "guide-link"]


def test_a_listing_leaves_out_links_that_lead_outside(workspace: FsWorkspace) -> None:
    session = MockSession(WORKSPACE_READ_CAPABILITY, WORKSPACE_METADATA_READ_CAPABILITY)

    listing = handle_list_directory(session, workspace, {"path": "."})
    tree = handle_directory_tree(session, workspace, {"path": "."})

    assert sorted(workspace.list_dir("")) == ["docs", "docs-link", "guide-link"]
    for result in (listing, tree):
        assert "guide-link" in result.content[0].text
        assert "secret-link" not in result.content[0].text
        assert "outside-link" not in result.content[0].text
