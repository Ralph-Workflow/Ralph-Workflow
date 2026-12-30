from __future__ import annotations

from contextlib import nullcontext
from importlib import import_module
from pathlib import Path

import pytest

import ralph
from ralph import install as install_module

_build_meta = import_module("ralph._build_meta")


def _write_snapshot(root: Path, *, version: str, commit: str, source_path: str) -> Path:
    package = root / "ralph"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (package / "_build_meta.py").write_text(
        'BUILD_FLAVOR: str = "-dev"\n'
        f'BUILD_SOURCE_COMMIT: str = "{commit}"\n'
        f'BUILD_SOURCE_PATH: str = "{source_path}"\n'
        'BUILD_INSTALLED_AT: str = "2026-08-02T12:00:00+00:00"\n',
        encoding="utf-8",
    )
    return root


def test_read_snapshot_identity_reports_the_checkout_a_snapshot_came_from(
    tmp_path: Path,
) -> None:
    snapshot = _write_snapshot(
        tmp_path / "current",
        version="0.9.19",
        commit="205114bfc38f4069723a3bfa8c7926c610aef8ce",
        source_path="/checkouts/wt-063-kimi-support/ralph-workflow",
    )

    identity = install_module.read_snapshot_identity(snapshot)

    assert identity == install_module.SnapshotIdentity(
        source_path="/checkouts/wt-063-kimi-support/ralph-workflow",
        source_commit="205114bfc38f4069723a3bfa8c7926c610aef8ce",
        version="0.9.19",
    )


@pytest.mark.parametrize(
    "source_path",
    [
        "/Volumes/Crucial X9/other-checkout/ralph-workflow",
        "/home/o'brien/checkouts/ralph-workflow",
        'C:\\Users\\dev\\"quoted"\\ralph-workflow',
    ],
)
def test_snapshot_identity_round_trips_through_the_real_build_meta_writer(
    tmp_path: Path, source_path: str
) -> None:
    package = tmp_path / "snapshot" / "ralph"
    package.mkdir(parents=True)
    repo_package = Path(install_module.__file__).parent
    for name in ("_build_meta.py", "__init__.py"):
        (package / name).write_text((repo_package / name).read_text(encoding="utf-8"))
    commit = "e4f9f9ca8abcdef0e4f9f9ca8abcdef0e4f9f9ca"

    install_module.write_build_flavor(
        package.parent,
        "-dev",
        source_commit=commit,
        source_path=source_path,
        installed_at="2026-10-30T12:00:00+00:00",
    )
    identity = install_module.read_snapshot_identity(package.parent)

    assert identity is not None
    assert (identity.source_path, identity.source_commit) == (source_path, commit)
    assert identity.version == ralph.__version__


def test_read_snapshot_identity_returns_none_when_no_snapshot_is_installed(
    tmp_path: Path,
) -> None:
    assert install_module.read_snapshot_identity(tmp_path / "missing") is None


def test_install_summary_flags_a_snapshot_taken_over_by_another_checkout() -> None:
    summary = install_module.render_install_summary(
        source=Path("/checkouts/main/ralph-workflow"),
        commit="483cd5cc9d3977dc8d2a499414a76c5a814384ed",
        version="0.9.20-dev",
        snapshot=Path("/home/u/.local/share/ralph-workflow-dev/current"),
        launcher=Path("/home/u/.local/bin/rdev"),
        replaced=install_module.SnapshotIdentity(
            source_path="/checkouts/wt-063-kimi-support/ralph-workflow",
            source_commit="205114bfc38f4069723a3bfa8c7926c610aef8ce",
            version="0.9.19",
        ),
    )

    assert "/checkouts/main/ralph-workflow" in summary
    assert "483cd5cc" in summary
    assert "0.9.20-dev" in summary
    assert "/home/u/.local/share/ralph-workflow-dev/current" in summary
    assert "/home/u/.local/bin/rdev" in summary
    assert "/checkouts/wt-063-kimi-support/ralph-workflow" in summary
    assert "0.9.19" in summary
    assert "different checkout" in summary


def test_install_summary_does_not_cry_takeover_for_a_reinstall_of_the_same_checkout() -> None:
    summary = install_module.render_install_summary(
        source=Path("/checkouts/main/ralph-workflow"),
        commit="483cd5cc9d3977dc8d2a499414a76c5a814384ed",
        version="0.9.20-dev",
        snapshot=Path("/snapshot/current"),
        launcher=Path("/bin/rdev"),
        replaced=install_module.SnapshotIdentity(
            source_path="/checkouts/main/ralph-workflow",
            source_commit="205114bfc38f4069723a3bfa8c7926c610aef8ce",
            version="0.9.19",
        ),
    )

    assert "different checkout" not in summary


def test_install_summary_omits_the_replaced_line_on_a_first_install() -> None:
    summary = install_module.render_install_summary(
        source=Path("/checkouts/main/ralph-workflow"),
        commit="",
        version="0.9.20-dev",
        snapshot=Path("/snapshot/current"),
        launcher=Path("/bin/rdev"),
        replaced=None,
    )

    assert "replaced" not in summary
    assert "0.9.20-dev" in summary


def test_install_dev_checkout_reports_what_it_installed_and_what_it_replaced() -> None:
    emitted: list[str] = []
    previous = install_module.SnapshotIdentity(
        source_path="/checkouts/wt-063-kimi-support/ralph-workflow",
        source_commit="205114bfc38f4069723a3bfa8c7926c610aef8ce",
        version="0.9.19",
    )

    install_module.install_dev_checkout(
        run=lambda _command, *, cwd: None,
        uv_executable="uv",
        cwd=Path("/checkouts/main/ralph-workflow"),
        launcher_dir=Path("/home/u/.local/bin"),
        install_root=Path("/install"),
        copy_tree=lambda _source, destination: destination,
        write_flavor=lambda *_args, **_kwargs: None,
        resolve_commit=lambda _source: "483cd5cc9d3977dc8d2a499414a76c5a814384ed",
        installed_at=lambda: "2026-08-02T12:00:00+00:00",
        write_launcher=lambda _path, _content: None,
        preflight=lambda _uv: None,
        run_version=lambda _uv, _snapshot: "0.9.27-dev",
        lock=lambda _path: nullcontext(),
        candidate_factory=lambda staging: staging / "candidate",
        publish=lambda candidate, _generations, *, publish_launcher: (
            publish_launcher(candidate),
            candidate,
        )[1],
        update_current=lambda _current, _generation: None,
        prune=lambda _generations, *, keep: (),
        read_identity=lambda _snapshot: previous,
        emit=emitted.append,
    )

    report = "\n".join(emitted)
    assert "/checkouts/main/ralph-workflow" in report
    assert "/checkouts/wt-063-kimi-support/ralph-workflow" in report
    assert "0.9.19" in report
    assert "different checkout" in report


def test_install_dev_checkout_reads_the_previous_identity_before_overwriting_it() -> None:
    order: list[str] = []

    def fake_copy(_source: Path, destination: Path) -> Path:
        order.append("copy")
        return destination

    def fake_read_identity(_snapshot: Path) -> install_module.SnapshotIdentity | None:
        order.append("read")
        return None

    install_module.install_dev_checkout(
        run=lambda _command, *, cwd: None,
        uv_executable="uv",
        cwd=Path("/checkouts/main/ralph-workflow"),
        launcher_dir=Path("/bin"),
        install_root=Path("/install"),
        copy_tree=fake_copy,
        write_flavor=lambda *_args, **_kwargs: None,
        resolve_commit=lambda _source: "",
        installed_at=lambda: "",
        write_launcher=lambda _path, _content: None,
        preflight=lambda _uv: None,
        run_version=lambda _uv, _snapshot: "0.9.27-dev",
        lock=lambda _path: nullcontext(),
        candidate_factory=lambda staging: staging / "candidate",
        publish=lambda candidate, _generations, *, publish_launcher: (
            publish_launcher(candidate),
            candidate,
        )[1],
        update_current=lambda _current, _generation: None,
        prune=lambda _generations, *, keep: (),
        read_identity=fake_read_identity,
        emit=lambda _line: None,
    )

    assert order == ["read", "copy"]


def test_install_dev_checkout_stamps_the_source_checkout_path() -> None:
    stamped: dict[str, str] = {}

    def fake_writer(
        _path: Path,
        _flavor: str,
        *,
        source_commit: str = "",
        source_path: str = "",
        installed_at: str = "",
    ) -> None:
        del source_commit, installed_at
        stamped["source_path"] = source_path

    install_module.install_dev_checkout(
        run=lambda _command, *, cwd: None,
        uv_executable="uv",
        cwd=Path("/checkouts/main/ralph-workflow"),
        launcher_dir=Path("/bin"),
        install_root=Path("/install"),
        copy_tree=lambda _source, destination: destination,
        write_flavor=fake_writer,
        resolve_commit=lambda _source: "",
        installed_at=lambda: "",
        write_launcher=lambda _path, _content: None,
        preflight=lambda _uv: None,
        run_version=lambda _uv, _snapshot: "0.9.27-dev",
        lock=lambda _path: nullcontext(),
        candidate_factory=lambda staging: staging / "candidate",
        publish=lambda candidate, _generations, *, publish_launcher: (
            publish_launcher(candidate),
            candidate,
        )[1],
        update_current=lambda _current, _generation: None,
        prune=lambda _generations, *, keep: (),
        read_identity=lambda _snapshot: None,
        emit=lambda _line: None,
    )

    assert stamped == {"source_path": str(Path("/checkouts/main/ralph-workflow"))}


def test_build_provenance_line_names_the_source_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_build_meta, "BUILD_SOURCE_PATH", "/checkouts/main/ralph-workflow")
    monkeypatch.setattr(
        _build_meta, "BUILD_SOURCE_COMMIT", "483cd5cc9d3977dc8d2a499414a76c5a814384ed"
    )

    line = _build_meta.build_provenance_line()

    assert "/checkouts/main/ralph-workflow" in line
    assert "483cd5cc" in line


def test_build_provenance_line_is_empty_for_a_published_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_build_meta, "BUILD_SOURCE_PATH", "")
    monkeypatch.setattr(_build_meta, "BUILD_SOURCE_COMMIT", "")

    assert _build_meta.build_provenance_line() == ""


def test_install_names_the_build_that_rdev_ran_when_an_old_current_folder_is_left_over(
    tmp_path: Path,
) -> None:
    root = tmp_path / "it's here"
    _write_snapshot(
        root / "current", version="0.9.27", commit="95c28cad", source_path="/checkouts/gone"
    )
    ran = _write_snapshot(
        root / "generations" / "generation-ran",
        version="0.9.34",
        commit="02d063d3",
        source_path="/checkouts/main",
    )
    launcher = tmp_path / "bin" / "rdev"
    launcher.parent.mkdir()
    launcher.write_text(install_module.render_dev_launcher(ran, "/opt/uv"), encoding="utf-8")
    emitted: list[str] = []

    install_module.install_dev_checkout(
        run=lambda _command, *, cwd: None,
        uv_executable="uv",
        cwd=Path("/checkouts/main"),
        launcher_dir=launcher.parent,
        install_root=root,
        copy_tree=lambda _source, destination: destination,
        write_flavor=lambda *_args, **_kwargs: None,
        resolve_commit=lambda _source: "2f3d875c",
        installed_at=lambda: "",
        write_launcher=lambda _path, _content: None,
        preflight=lambda _uv: None,
        run_version=lambda _uv, _snapshot: "0.9.34-dev",
        lock=lambda _path: nullcontext(),
        candidate_factory=lambda staging: staging / "candidate",
        publish=lambda candidate, _generations, *, publish_launcher: (
            publish_launcher(candidate),
            candidate,
        )[1],
        prune=lambda _generations, *, keep: (),
        emit=emitted.append,
    )

    assert "  replaced: 0.9.34 from /checkouts/main @ 02d063d3" in emitted[0].splitlines()


@pytest.mark.parametrize("content", [None, "", "exec 'broken", "exec /opt/uv run --project"])
def test_a_launcher_that_names_no_build_is_not_an_error(
    tmp_path: Path, content: str | None
) -> None:
    launcher = tmp_path / "rdev"
    if content is not None:
        launcher.write_text(content, encoding="utf-8")

    assert install_module.launched_snapshot(launcher) is None


def test_a_build_folder_that_cannot_exist_has_no_identity(tmp_path: Path) -> None:
    assert install_module.read_snapshot_identity(tmp_path / "broken\0name") is None
