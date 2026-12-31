from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Sequence


class ReadOptions(NamedTuple):
    flags: str = ""
    with_value: str = ""
    names: frozenset[str] = frozenset()

    def allow(self, arguments: Sequence[str]) -> bool:
        return all(self._allows(argument) for argument in arguments)

    def _allows(self, argument: str) -> bool:
        if argument[:1] != "-" or argument in {"-", "--"} or _COUNT.fullmatch(argument):
            return True
        if argument.startswith("--"):
            return argument.partition("=")[0] in self.names
        letters = argument[1:].lstrip(self.flags)
        return not letters or letters[0] in self.with_value


_COUNT: Final[re.Pattern[str]] = re.compile(r"-\d+")


def _long(names: str) -> frozenset[str]:
    return frozenset(f"--{name}" for name in names.split())


_COUNTED: Final[ReadOptions] = ReadOptions("qvz", "cn", _long("bytes lines quiet"))

PROGRAM_OPTIONS: Final[dict[str, ReadOptions]] = {
    "basename": ReadOptions("az", "s", _long("multiple suffix")),
    "cat": ReadOptions("AbeEnstTuv", "", _long("number show-all show-ends show-tabs")),
    "cut": ReadOptions(
        "ns", "bcdf", _long("bytes characters complement delimiter fields output-delimiter")
    ),
    "dirname": ReadOptions("z"),
    "grep": ReadOptions(
        "acEFGhHiIlLnoPqrRsTvwxzZ",
        "ABCem",
        _long(
            "after-context before-context color context count exclude exclude-dir extended-regexp "
            "files-with-matches fixed-strings ignore-case include invert-match line-number "
            "max-count no-filename only-matching recursive regexp text with-filename word-regexp"
        ),
    ),
    "head": _COUNTED,
    "ls": ReadOptions(
        "aAbBcCdfFgGhHiklLmnNopqQrRsStuUvxXZ",
        "ITw",
        _long(
            "all almost-all color directory full-time group-directories-first human-readable "
            "recursive reverse sort time time-style"
        ),
    ),
    "nl": ReadOptions("p", "bdfhilnsvw", _long("body-numbering starting-line-number")),
    "readlink": ReadOptions("efmnz", "", _long("canonicalize")),
    "realpath": ReadOptions("eLmPqsz", "", _long("relative-base relative-to")),
    "rg": ReadOptions(
        "0acFHiIlLnNopPqsSuUvwx",
        "ABCegmMrtT",
        _long(
            "after-context before-context color column context count count-matches files "
            "files-with-matches files-without-match fixed-strings glob heading hidden iglob "
            "ignore-case line-number max-columns max-count max-depth multiline no-config "
            "no-filename no-heading no-ignore no-line-number no-messages only-matching pcre2 "
            "regexp smart-case sort sortr stats trim type type-not with-filename word-regexp"
        ),
    ),
    "sort": ReadOptions(
        "bcCdfghiMnrRsuVz",
        "kt",
        _long(
            "field-separator general-numeric-sort human-numeric-sort ignore-case key "
            "numeric-sort reverse stable unique version-sort"
        ),
    ),
    "stat": ReadOptions("fLt", "c", _long("dereference format printf terse")),
    "tail": _COUNTED,
    "tr": ReadOptions("cCdst", "", _long("complement delete squeeze-repeats truncate-set1")),
    "wc": ReadOptions("clLmw", "", _long("bytes chars lines max-line-length words")),
}

UNIQ_OPTIONS: Final[ReadOptions] = ReadOptions(
    "cdDiuz", "fsw", _long("count ignore-case repeated unique")
)

DATE_OPTIONS: Final[ReadOptions] = ReadOptions(
    "uR", "dI", _long("date iso-8601 rfc-3339 rfc-email universal utc")
)

_DIFF_NAMES: Final[str] = (
    "abbrev binary check color color-words diff-algorithm diff-filter dirstat exit-code "
    "find-copies find-renames full-index function-context histogram ignore-all-space "
    "ignore-blank-lines ignore-cr-at-eol ignore-space-at-eol ignore-space-change "
    "inter-hunk-context minimal name-only name-status no-color no-ext-diff no-patch no-prefix "
    "no-renames no-textconv numstat patch patch-with-stat patience pickaxe-all pickaxe-regex "
    "quiet raw relative shortstat stat summary text unified word-diff word-diff-regex "
)
_LOG: Final[ReadOptions] = ReadOptions(
    "abcEFgimpqRstuwWz",
    "BCGLMnSU",
    _long(
        _DIFF_NAMES + "abbrev-commit after all all-match ancestry-path author before boundary "
        "branches cc cherry cherry-mark cherry-pick committer date date-order decorate "
        "extended-regexp first-parent fixed-strings follow format graph grep invert-grep "
        "left-only left-right max-count merges no-decorate no-merges no-notes no-walk oneline "
        "perl-regexp pretty regexp-ignore-case remotes reverse right-only since skip source "
        "tags topo-order until walk-reflogs"
    ),
)

GIT_OPTIONS: Final[dict[str, ReadOptions]] = {
    "cat-file": ReadOptions("epst"),
    "grep": ReadOptions(
        "acEFGhHiIlLnopPqrvwWz",
        "ABCem",
        _long(
            "after-context all-match and before-context break cached color column context count "
            "extended-regexp files-with-matches fixed-strings full-name function-context heading "
            "ignore-case invert-match line-number max-count max-depth no-color no-textconv not "
            "only-matching or perl-regexp show-function text untracked word-regexp"
        ),
    ),
    "diff": ReadOptions("abpRsuwWz", "BCGMSU", _long(_DIFF_NAMES + "cached merge-base staged")),
    "log": _LOG,
    "ls-files": ReadOptions(
        "cdostuvz",
        "x",
        _long(
            "abbrev cached deleted error-unmatch exclude exclude-standard full-name ignored "
            "others stage unmerged"
        ),
    ),
    "ls-tree": ReadOptions(
        "dlrtz",
        "",
        _long("abbrev format full-name full-tree long name-only name-status object-only"),
    ),
    "merge-base": ReadOptions("a", "", _long("all independent is-ancestor octopus")),
    "rev-list": ReadOptions(
        "",
        "n",
        _long(
            "after all before branches count first-parent left-right max-count merges no-merges "
            "reverse since skip until"
        ),
    ),
    "rev-parse": ReadOptions(
        "q",
        "",
        _long(
            "abbrev-ref absolute-git-dir git-common-dir git-dir git-path is-inside-work-tree "
            "path-format quiet short show-prefix show-toplevel symbolic-full-name verify"
        ),
    ),
    "show": _LOG,
    "status": ReadOptions(
        "bsz",
        "u",
        _long(
            "ahead-behind branch column find-renames ignore-submodules ignored long "
            "no-ahead-behind no-column no-renames porcelain renames short show-stash "
            "untracked-files"
        ),
    ),
}

__all__ = ["DATE_OPTIONS", "GIT_OPTIONS", "PROGRAM_OPTIONS", "UNIQ_OPTIONS", "ReadOptions"]
