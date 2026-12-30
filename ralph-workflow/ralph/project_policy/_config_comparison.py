from __future__ import annotations

import configparser
import json
import math
import posixpath
import re
import tomllib
from collections.abc import Callable, Mapping
from typing import Final

import yaml

type Read = Callable[[str], str | None]
type Path = tuple[str, ...]
type Exempt = Callable[[str], bool]

_LOOSE_WHEN_FALSE: Final = re.compile(
    r"strict\w*|disallow_\w+|check_untyped_defs|warn_return_any|no_?implicit\w+|alwaysstrict"
    r"|useunknownincatchvariables|nouncheckedindexedaccess|exactoptionalpropertytypes|checkjs"
)
_LOOSE_WHEN_TRUE: Final = frozenset({"ignore_missing_imports", "ignore_errors"})
_IGNORE_KEYS: Final = frozenset({"ignore", "extend_ignore", "disable", "disable_error_code"})
_GEM_THAT_DISABLES_BY_DEFAULT: Final = "rubocop-rails-omakase"
_BARE_KEY: Final = re.compile(r"[\w-]+")
_FLAGS: Final = {"true": True, "yes": True, "on": True, "false": False, "no": False, "off": False}


def _key(name: str) -> str:
    return name.lower().replace("-", "_")


def _table(value: object) -> dict[str, object]:
    raw: Mapping[object, object] = value if isinstance(value, dict) else {}
    return {str(key): item for key, item in raw.items()}


def _items(value: object) -> list[object]:
    return value if isinstance(value, list) else [value]


def _root(loaded: object) -> dict[str, object]:
    if loaded is not None and not isinstance(loaded, dict):
        raise ValueError(loaded)
    return _table(loaded)


def _parsed(name: str, text: str) -> dict[str, object]:
    loaded: object = None
    if name.endswith((".yml", ".yaml")):
        try:
            loaded = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(str(exc)) from exc
        return _root(loaded if "<%" not in text else text)
    if name.endswith(".toml"):
        document: object = tomllib.loads(text)
        return _root(document)
    if name.endswith(".json"):
        loaded = json.loads(text or "{}")
        return _root(loaded)
    parser = configparser.RawConfigParser(strict=False, allow_no_value=True)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ValueError(str(exc)) from exc
    sections: dict[str, object] = {name: dict(parser.items(name)) for name in parser.sections()}
    return {"": parser.defaults(), **sections}


def _flat(value: object, path: Path = ()) -> dict[Path, object]:
    if isinstance(value, list) and any(_table(item) for item in _items(value)):
        named = [
            (str(_table(item).get("module", at)), item) for at, item in enumerate(_items(value))
        ]
        value = dict(named)
        if len(_table(value)) < len(named):
            raise ValueError(path)
    if not isinstance(value, dict):
        return {path: value}
    flat: dict[Path, object] = {path: {}}
    for name, item in _table(value).items():
        flat.update(_flat(item, (*path, name)))
    return flat


def _entries(value: object, *, per_file: bool) -> list[str]:
    if not isinstance(value, str):
        return [str(item) for item in _items(value)]
    entries: list[str] = []
    glob = ""
    for token in value.replace(":", ": ").replace(",", " ").split():
        if per_file and token.endswith(":"):
            glob = f"{token} "
        elif token:
            entries.append(f"{glob}{token}")
    return entries


def _is_ignore_list(path: Path) -> bool:
    key = _key(path[-1])
    return (
        key in _IGNORE_KEYS
        or "per_file_ignores" in key
        or any("ignore" in name for name in path[:-1])
        or (path[0] == "tool" and not _BARE_KEY.fullmatch(path[-1]))
    )


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else _FLAGS.get(str(value).strip().lower())


def _number(value: object) -> float | None:
    try:
        number = None if isinstance(value, bool) else float(str(value))
    except ValueError:
        return None
    return None if number is None or math.isnan(number) else number


def _change(path: Path, before: object, after: object) -> list[str]:
    key, name = _key(path[-1]), ".".join(filter(None, path))
    loose = True if key in _LOOSE_WHEN_TRUE else None
    if _LOOSE_WHEN_FALSE.fullmatch(key):
        loose = False
    if loose is not None:
        flag = _flag(after)
        if flag is None:
            raise ValueError(name)
        return [f"{name} = {str(after).lower()}"] if flag is loose is not _flag(before) else []
    if key == "follow_imports":
        if not isinstance(after, str):
            raise ValueError(name)
        return [f"{name} = {after}"] if after in {"silent", "skip"} else []
    if _is_ignore_list(path):
        if not isinstance(after, list | str):
            if key in _IGNORE_KEYS or not isinstance(after, dict | bool):
                raise ValueError(name)
            return []
        per_file = "per_file_ignores" in key
        known = _entries(before, per_file=per_file)
        return [f"{name} {e}" for e in _entries(after, per_file=per_file) if e not in known]
    if key.startswith(("max", "line_length")) and before is not None:
        limit, new_limit = _number(before), _number(after)
        if limit is None or new_limit is None:
            raise ValueError(name)
        return [f"{name} raised from {before} to {after}"] if new_limit > limit else []
    return []


def _compared(old: dict[Path, object], new: dict[Path, object], exempt: Exempt) -> list[str]:
    found = [
        finding
        for path, after in new.items()
        if path and after != old.get(path) and not any(exempt(name) for name in path)
        for finding in _change(path, old.get(path), after)
    ]
    found.extend(
        f"{'.'.join(filter(None, path))} = true removed"
        for path, before in old.items()
        if path
        and _LOOSE_WHEN_FALSE.fullmatch(_key(path[-1]))
        and _flag(before) is True
        and path not in new
        and path[:-1] in new
        and _flag(new.get((*path[:-1], "strict"))) is not True
        and ("extends",) not in new
    )
    return found


def _cops(path: str, read: Read, chain: Path = ()) -> dict[str, dict[str, object]] | None:
    text = read(path)
    if text is None or path in chain:
        return None
    own = _parsed(path, text)
    gems = own.get("inherit_gem")
    if gems is not None and [*_table(gems)] != [_GEM_THAT_DISABLES_BY_DEFAULT]:
        raise ValueError(path)
    merged: dict[str, dict[str, object]] = {}
    layers: list[Mapping[str, object]] = []
    for source in _items(own.get("inherit_from") or []):
        parent = posixpath.normpath(posixpath.join(posixpath.dirname(path), str(source)))
        inherited = _cops(parent, read, (*chain, path))
        if inherited is None:
            raise ValueError(parent)
        layers.append(inherited)
    for layer in (*layers, own):
        for cop, settings in layer.items():
            merged[cop] = {**merged.get(cop, {}), **_table(settings)}
    return merged


def _cops_before(path: str, read: Read) -> dict[str, dict[str, object]]:
    found = _cops(path, read)
    directory = posixpath.dirname(path)
    while found is None:
        found = _cops(posixpath.join(directory, ".rubocop.yml"), read)
        if not directory:
            break
        directory = posixpath.dirname(directory)
    return found or {}


def _cops_loosened(path: str, read_old: Read, read_new: Read) -> list[str]:
    old, new = _cops_before(path, read_old), _cops(path, read_new)
    if new is None:
        raise ValueError(path)
    default_off = "inherit_gem" in old or (
        _flag(old.get("AllCops", {}).get("DisabledByDefault")) is True
    )
    found: list[str] = []
    for cop, settings in new.items():
        before = old.get(cop, {})
        was, now = _flag(before.get("Enabled")), _flag(settings.get("Enabled"))
        if now is False:
            found.extend([f"{cop} Enabled: false"] if was is not False else [])
            continue
        limit, previous = settings.get("Max"), before.get("Max")
        switched_on = was is False or (default_off and was is None and now is True)
        if limit == previous or limit is None or (switched_on and previous is None):
            continue
        old_limit, new_limit = _number(previous), _number(limit)
        if was is not False and (old_limit is None or new_limit is None or new_limit > old_limit):
            found.append(f"{cop} Max: {limit} (was {'not set' if previous is None else previous})")
    return found


def config_loosened(
    path: str, old_path: str, read_old: Read, read_new: Read, exempt: Exempt
) -> list[str]:
    name = path.rsplit("/", 1)[-1]
    if name.startswith(".rubocop"):
        return _cops_loosened(path, read_old, read_new)
    new = read_new(path)
    if new is None or name.startswith(("eslint.config", ".eslintrc")):
        raise ValueError(path)
    return _compared(
        _flat(_parsed(name, read_old(old_path) or "")), _flat(_parsed(name, new)), exempt
    )


__all__ = ["config_loosened"]
