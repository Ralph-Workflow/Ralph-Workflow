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
    "ls-files": ReadOptions(
        "cdostuvz",
        "x",
        _long(
            "abbrev cached deleted error-unmatch exclude exclude-standard full-name ignored "
            "others stage unmerged"
        ),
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
}

__all__ = ["GIT_OPTIONS", "PROGRAM_OPTIONS", "UNIQ_OPTIONS", "ReadOptions"]
