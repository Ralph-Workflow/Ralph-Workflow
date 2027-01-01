from __future__ import annotations

import tempfile
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.exec import ExecRunDeps, handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult


class _Finished:
    stdout = b""
    stderr = b""
    returncode = 0
    truncated = False


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git update-ref refs/heads/main HEAD~1",
        "git symbolic-ref HEAD refs/heads/x",
        "git symbolic-ref -d HEAD",
        "git read-tree -u --reset HEAD~1",
        "git read-tree -mu HEAD",
        "git revert HEAD",
        "git checkout-index -f -a",
        "git update-index --force-remove x",
        "git submodule update --force",
        "git submodule update --init --force",
        "git submodule update -f --init",
        "git update-index --force-r x",
        "git update-index --rem x",
        "git submodule deinit x",
        "git gc --prune=now",
        "git notes add -m x",
        "git worktree prune",
        "find x -exec git reflog {} +",
        "find .. -name x -exec git worktree remove --force {} ';'",
        "git worktree move a b",
        "git some-alias",
        "git some-alias -h",
        "git commit -m --help",
        "git update-ref -m --help refs/heads/x HEAD~1",
        "bash <<'EOF'\ncd sub && git some-alias\nEOF",
        "(git some-alias)",
        "git -C sub filter-branch",
        "timeout 5 git replace a b",
        "bash -c 'cd sub && git replace a b'",
        "bash -c 'git \"replace\" a b'",
        "echo $(git replace a b)",
        "git config user.name x",
        "git config --unset user.name",
        "git config --get x --unset",
        "git stash",
        "git stash list --output=f",
        "git apply x.patch",
        "git apply --3way x.patch",
        "git apply x.patch --apply --stat",
        "git apply --stat --apply x.patch",
        "git apply --check x.patch --apply",
        "git apply --check --reject x.patch",
        "git apply --check x.patch && git apply x.patch",
        "bash -c 'git apply --stat \"--apply\" x.patch'",
        "echo --apply x.patch | xargs git apply --check",
        "find . -name x.patch -exec git apply --check --apply {} +",
        "xargs git apply --stat < x.patch",
        "x=--apply; git apply --check $x x.patch",
        "git apply --check $(echo --apply) x.patch",
        "bash -c 'git apply --check \"$@\"' _ --apply x.patch",
        "export g='git apply --check'; $g --apply x.patch",
        "alias g='git apply --check'\ng --apply x.patch",
        "git apply --check *",
        "git apply --check {--apply,x.patch}",
        "git tag v1",
        "git tag --sort=refname v1",
        "git tag --list -d v1",
        "git remote -v update",
        "git remote add x y",
        'bash -c \'git config "--get" x "--unset"\'',
        "git --config-env a.b=HOME replace a b",
        "echo newtag | xargs git tag",
        "echo newtag | xargs -n 9 git --no-pager tag",
        "xargs -a a.txt env git tag",
        "xargs /usr/bin/git tag < a.txt",
        "echo add o u | xargs git remote",
        "echo --output=out1 | xargs git stash list",
        "echo a.b c | xargs git config --get",
        "bash -c 'echo newtag | xargs git tag'",
        "echo newtag | xargs bash -c 'git tag \"$0\"'",
        "xargs git tag <<EOF\nnewtag\nEOF",
        "echo newtag | parallel git tag",
        "find . -name x -exec git tag {} +",
        "echo newtag | xargs git branch",
        "echo replace a b | xargs git",
        "echo replace | xargs -I {} git {} a b",
        "echo prune | xargs git worktree",
        "echo --force-remove x | xargs git update-index",
        "git update-index $OPTION x",
        "export g='git tag'; $g newtag",
        "export g='git remote'; $g add o u",
        "alias g='git tag'\ng newtag",
        "alias g='git branch'\ng newbranch",
        "g='git tag'; $g newtag",
        "g='git tag'; ${g} newtag",
        'g=(git tag); "${g[@]}" newtag',
        "g=git; $g replace a b",
        "g='git tag'; bash -c \"$g newtag\"",
        "eval git tag '$x'",
        'x=newtag; eval "git tag $x"',
        "git tag $(echo newtag)",
        "git tag `echo newtag`",
        "git stash list $x",
        'git stash list "$x"',
        't() { git tag "$@"; }; t newtag',
        "t() { git tag $*; }; t newtag",
        "t() { git tag $1; }; t newtag",
        "bash -c 'git tag \"$@\"' _ newtag",
        "echo newtag | while read x; do git tag $x; done",
        "echo add o u | while read x; do git remote $x; done",
        "git --attr-source HEAD replace a b",
        "git --config-env a.b=HOME commit -m x",
        'echo "$(git replace a b)" | cat',
        'echo "$(echo "$(git replace a b)")" | cat',
        'x="$(git replace a b)"',
        "x=`git some-alias`",
        "timeout -s KILL 5 git replace a b",
        "xargs -I {} git replace {} b",
        "flock /tmp/l git replace a b",
        "env -u X git replace a b",
        "find . -execdir git replace {} b ';'",
        "bash -c \"bash -c 'git replace a b'\"",
        "cat <<EOF\n$(git replace a b)\nEOF",
    ],
)
def test_a_git_command_that_may_change_something_is_refused(
    tmp_path: Path, tool: str, command: str
) -> None:
    with pytest.raises(CapabilityDeniedError):
        _run(tmp_path, tool, command)


@pytest.mark.parametrize(
    "command",
    [
        "git config --get core.hooksPath",
        "git config --global --get-regexp '^remote' && git status",
        "git config --list --show-origin | head",
        "bash -c 'git config --get \"user.name\"'",
        "git stash list",
        "git apply --check x.patch",
        "git apply --3way --stat ../x.patch | cat",
        "git apply -p1 --numstat x.patch 2>&1",
        "cat x.patch | git apply --check -",
        "git stash show -p stash@{0}",
        "git tag --list 'v*' --sort=-creatordate",
        "git tag",
        "git remote -v",
        "git remote get-url origin",
        "git worktree list --porcelain",
        "git worktree prune --dry-run -v",
        "python3 - <<'PY'\nprint(\"git blob sha1:\", 1)\nPY",
        "git worktree add --detach /tmp/x HEAD",
        "git worktree remove /elsewhere/x",
        "git submodule status",
        "git submodule update --init vendor/x",
        "git submodule add -q ../x vendor/x",
        "git symbolic-ref --short HEAD",
        "git read-tree HEAD",
        "git update-index --refresh",
        "git write-tree",
        "git notes show",
        "git bundle verify x.bundle",
        "git sparse-checkout list",
        "git checkout-index --help",
        "git commit --help | head",
        "git some-alias --help",
        "git --version",
        "git archive HEAD | tar -x -C /tmp/x",
        "find . -name git -type d",
        "echo install git first",
        "bin/tool -m 'git somehow broke'",
        "git log -- notes gc.md",
        "command -v git jq",
        "if git stash list | grep -q x; then git tag; fi",
        "echo `git tag`",
        'echo "$(git remote -v)" | cat',
        "LC_ALL=C git tag -l",
        "bash -c 'git tag -l; git remote -v'",
        "git log --format=%H | xargs git show --stat",
        "G='git -C sub'; $G log --oneline",
        'echo "on $(git branch --show-current)"',
        "timeout 5 git branch --show-current",
        "command -v git jq && command -V git",
        "find -name git -type d",
        "tools=(git jq); echo done",
        "rg 'svn|git' src",
        "rg 'svn|git' src | head",
        "xargs -0 grep git src",
        "cat > notes.txt <<EOF\ngit does not know this file\nEOF",
        "cat > notes.md <<'EOF'\nRun `git lgo` first.\nEOF",
        "echo 'see $(git lgo)' | cat",
        "cd ~no-such-user-here && ls",
        "cd ~- && git status",
    ],
)
def test_reading_with_git_is_allowed(tmp_path: Path, command: str) -> None:
    assert _refusal(tmp_path, command) is None


@pytest.mark.parametrize(
    ("command", "advice"),
    [
        ("git lgo", "git log"),
        ("git whatever-it-is", "git_status"),
        ("git whatever-it-is", "git has no such subcommand"),
        ("git update-ref a b", "commit phase"),
        ("git notes add", "git notes show"),
        ("git worktree prune", "After git worktree remove <path> nothing is left to do"),
        ("git worktree prune", "git worktree prune --dry-run"),
        ("git worktree move a b", "git worktree remove <path>"),
        ("git config a.b c", "called directly, not through xargs"),
        ("git worktree remove --force $(cat list)", "leave out --force"),
        ("git worktree remove --force $(cat list)", "Write out the full path"),
        ("git worktree remove --force mine", "./<name> for a folder below the current one"),
    ],
)
def test_a_refusal_names_what_works(tmp_path: Path, command: str, advice: str) -> None:
    assert advice in str(_refusal(tmp_path, command))


@pytest.mark.parametrize(
    ("command", "right_call"),
    [
        ("git git ls-files docs/design-captures", "git ls-files docs/design-captures"),
        ("git git log -n 2 -- 'a b'", "git log -n 2 -- 'a b'"),
        ("git -C sub git status", "git -C sub status"),
        ("git git git log", "git log"),
    ],
)
def test_a_repeated_program_name_is_named_with_the_right_call(
    tmp_path: Path, command: str, right_call: str
) -> None:
    refusal = str(_refusal(tmp_path, command))

    assert refusal.count("git is repeated as the first argument") == 1
    assert refusal.endswith(f"Leave it out there. The right call: {right_call}")
    assert _refusal(tmp_path, right_call) is None


def test_a_program_name_repeated_in_args_is_named_with_the_right_call(tmp_path: Path) -> None:
    with pytest.raises(CapabilityDeniedError, match="The right call: git ls-files docs$"):
        handle_exec_command(
            MockSession({"ProcessExecBounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": "git", "args": ["git", "ls-files", "docs"]},
            ExecRunDeps(runner=lambda _command, _folder, _timeout_s: _Finished()),
        )


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("git git commit -m x", "git subcommand 'commit' is a high-risk"),
        ("git git push", "git subcommand 'push' is a high-risk"),
        ("git git lgo", "What works: git log"),
        ("git git update-ref a b", "git subcommand 'update-ref' is a high-risk"),
        ("git git worktree remove --force x", "refused too: git worktree remove --force x"),
        ("git git log $(cat list)", "Leave it out there."),
        ("GIT_PAGER=cat git git log", "Leave it out there."),
        ("{ git git log; }", "Leave it out there."),
        ("git git grep FOO= src", "Leave it out there."),
        ("git git a=b --force commit", "Leave it out there."),
    ],
)
def test_a_repeated_program_name_offers_no_call_that_would_be_refused(
    tmp_path: Path, command: str, reason: str
) -> None:
    refusal = str(_refusal(tmp_path, command))

    assert reason in refusal
    assert refusal.count("git is repeated as the first argument") <= 1
    assert "The right call" not in refusal


def test_a_repeated_program_name_without_a_subcommand_is_still_refused(tmp_path: Path) -> None:
    refusal = str(_refusal(tmp_path, "git git"))

    assert "git is repeated as the first argument" in refusal
    assert "The right call" not in refusal


@pytest.fixture
def own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    (tmp_path / "main" / ".git" / "worktrees" / "own").mkdir(parents=True)
    worktree = tmp_path / "main" / "own"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {tmp_path}/main/.git/worktrees/own\n")
    return worktree


@pytest.mark.parametrize(
    "command",
    [
        "git worktree remove --force {temp}/mine",
        "git worktree remove {temp}/mine --force",
        "git worktree remove -f ./.agent/scratch/mine",
        "cd sub && git worktree remove --force ./mine",
        "cd {temp}/main && git worktree remove --force ../held",
        "git -C sub worktree remove --force ./mine",
        "git worktree remove --force '{temp}/my tree'",
        "git worktree remove --force {temp}/my\\ tree",
        'D={temp}/x; git worktree remove --force "$D"',
        "D={temp}; git worktree remove --force ${{D}}/x",
        "for d in {temp}/a {temp}/b; do git worktree remove --force $d; done",
        "git worktree remove /elsewhere/x",
        "git worktree remove $(cat list)",
        'D={temp}/x; git worktree add "$D" HEAD; git worktree remove --force "$D"',
        "D=/elsewhere/new; git worktree add $D; git worktree remove --force $D",
        "git worktree add /elsewhere/new; git worktree remove --force /elsewhere/new",
    ],
)
def test_a_test_worktree_can_be_removed_with_force(own: Path, command: str) -> None:
    (own.parent / "held" / ".agent" / "raw").mkdir(parents=True)

    assert _refusal(own, command.format(temp=own.parents[1])) is None


@pytest.mark.parametrize(
    "command",
    [
        "git worktree remove --force .",
        "git worktree remove --force ..",
        "git worktree remove --force {temp}",
        "git worktree remove --force /elsewhere/other",
        "git worktree remove --forc /elsewhere/other",
        "git worktree remove /elsewhere/other -fff",
        "cd /elsewhere && git worktree remove --force other",
        "cd $there && git worktree remove --force other",
        'git worktree remove --force "$D"',
        "git worktree remove --force $(cat list)",
        "git worktree remove --force `cat list`",
        'git worktree remove --force "$(pwd)/../other"',
        "git worktree remove --force {temp}/$(cat name)",
        "git worktree remove --force {temp}/$RANDOM",
        "git worktree remove --force {temp}/*",
        "git worktree remove --force {temp}/ru?",
        "git worktree remove --force {temp}/[r]un",
        "git worktree remove --force {temp}/{{a,run}}",
        "git worktree remove --force ~/x",
        "git worktree remove --force ~no-such-user-here/x",
        "git worktree remove --force mine",
        "git worktree remove --force -- {temp}/run",
        "git worktree remove $FORCE /elsewhere/other",
        "cat list | xargs git worktree remove --force",
        "cat list | xargs -I {{}} git worktree remove --force {{}}",
        "for d in $(cat list); do git worktree remove --force $d; done",
        "for d in {temp}/a {temp}/run; do git worktree remove --force $d; done",
        "for d in {temp}/a /elsewhere/b; do git worktree remove --force $d; done",
        "D={temp}/a; read D; git worktree remove --force $D",
        "D={temp}/a; D=/elsewhere/b; git worktree remove --force $D",
        "for i in 1 2; do git worktree remove --force $D; D=/elsewhere/b; done",
        "git worktree add $D; D=/elsewhere/b; git worktree remove --force $D",
        "git worktree add {temp}/a $D; git worktree remove --force $D",
        "git worktree remove --force $D; git worktree add $D",
        "D={temp}/run; git worktree add $D; git worktree remove --force $D",
        "git worktree add {temp}/run; git worktree remove --force {temp}/run",
        "git worktree add {temp}/no/../run; git worktree remove --force {temp}/no/../run",
        "git worktree add /elsewhere/../new; git worktree remove --force /elsewhere/../new",
        "git worktree add {temp}/link; git worktree remove --force {temp}/link",
        "git worktree add {temp}/main/link/x; git worktree remove --force {temp}/main/link/x",
        "D={temp}/dangling; git worktree add $D; git worktree remove --force $D",
        "D={temp}/new; git worktree add $D; D={temp}/run; git worktree remove --force $D",
        "D=$(cat x); git worktree add $D\ngit worktree remove --force $D",
        "git worktree add $D || git worktree remove --force $D",
        "git worktree add $D && ls; git worktree remove --force $D",
        "git worktree add $D && git worktree remove --force $D",
        "D=$(cat x); ! git worktree add $D && git worktree remove --force $D",
        "! git worktree add {temp}/run && git worktree remove --force {temp}/run",
        "D=$(cat x); git worktree add $D && cd .. && git worktree remove --force $D",
        "D=$(cat x); git worktree add $D && git -C other worktree remove --force $D",
        "D=./held; git worktree add $D && cd {temp}/main && git worktree remove --force $D",
        "D=./held; git worktree add $D && git -C .. worktree remove --force $D",
        "git worktree remove --force '{temp}/a run'",
        "git worktree remove --force {temp}/a\\ run",
        "bash -c 'git worktree remove --force \"{temp}/a run\"'",
        "(cd {temp}/main && ls); git worktree remove --force ../held",
        "cd {temp}/main | cat; git worktree remove --force ../held",
        "true || cd {temp}/main; git worktree remove --force ../held",
        "if false; then\ncd {temp}/main\nfi\ngit worktree remove --force ../held",
        "cd {temp}/main; git worktree remove --force ../held",
        "cd {temp}/main && cd own; git worktree remove --force ../../mine",
        "cd -P {temp}/main && git worktree remove --force ../mine",
        "pushd {temp}/main && git worktree remove --force ../mine",
        "cd ~no-such-user-here && git worktree remove --force ./mine",
        "while true; do cd ..; git worktree remove --force ./mine; done",
        "git -C $there worktree remove --force ./mine",
        "git worktree remove --force {temp}/run",
        "git worktree remove --force {temp}/locked",
        "git worktree remove --force {temp}/link",
    ],
)
def test_other_worktrees_are_not_removed_with_force(own: Path, command: str) -> None:
    temp = own.parents[1]
    (temp / "run" / ".agent" / "raw").mkdir(parents=True)
    (temp / "a run" / ".agent" / "raw").mkdir(parents=True)
    (temp / "main" / "held" / ".agent" / "raw").mkdir(parents=True)
    (temp / "admin").mkdir()
    (temp / "admin" / "locked").touch()
    (temp / "locked").mkdir()
    (temp / "locked" / ".git").write_text(f"gitdir: {temp}/admin\n")
    (temp / "link").symlink_to(own)
    (temp / "main" / "link").symlink_to(temp / "linked")
    (temp / "linked" / "x" / ".agent" / "raw").mkdir(parents=True)
    (temp / "dangling").symlink_to("/elsewhere/gone")

    for tool in ("exec", "unsafe_exec"):
        refusal = _refusal(own, command.format(temp=temp), tool)
        assert "git worktree" in str(refusal), tool


def _refusal(root: Path, command: str, tool: str = "unsafe_exec") -> str | None:
    try:
        _run(root, tool, command)
    except CapabilityDeniedError as refused:
        return str(refused)
    return None


def _run(root: Path, tool: str, command: str) -> ToolResult:
    handle = handle_exec_command if tool == "exec" else handle_unsafe_exec
    return handle(
        MockSession({"ProcessExecBounded", "ProcessExecUnbounded"}),
        MockWorkspaceRoot(root),
        {"command": command},
        ExecRunDeps(runner=lambda _command, _folder, _timeout_s: _Finished()),
    )
