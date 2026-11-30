from __future__ import annotations

import base64
import binascii
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from ralph.agents.invoke._invoke_options import _KEYCHAIN_READER_OVERRIDE
from ralph.executor import ProcessExecutionError, ProcessRunOptions, run_process

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

CURSOR_AUTH_TOKEN_KEYS: Final = frozenset(
    {"accessToken", "token", "refreshToken", "cursorAuth/accessToken", "cursorAuth/refreshToken"}
)
_KEYCHAIN_TOKEN_SERVICES: Final = (
    ("cursor-access-token", "accessToken"),
    ("cursor-refresh-token", "refreshToken"),
)
_KEYCHAIN_READ_TIMEOUT_SECONDS: Final = 5.0
_JWT_SEGMENT_COUNT: Final = 3
_IDE_TOKEN_KEYS: Final = (
    ("cursorAuth/accessToken", "accessToken"),
    ("cursorAuth/refreshToken", "refreshToken"),
)


@dataclass(frozen=True)
class CursorLogin:
    source: str
    payload: dict[str, object]

    @property
    def expires_at(self) -> float | None:
        expiries = [
            _jwt_expiry(token)
            for key in CURSOR_AUTH_TOKEN_KEYS
            if isinstance(token := self.payload.get(key), str) and token.strip()
        ]
        if not expiries or any(expiry is None for expiry in expiries):
            return None
        return max(expiry for expiry in expiries if expiry is not None)

    def expired(self, now: float) -> bool:
        expires_at = self.expires_at
        return expires_at is not None and expires_at <= now


@dataclass(frozen=True)
class CursorLoginChoice:
    chosen: CursorLogin | None
    expired: tuple[CursorLogin, ...]

    def refusal_detail(self) -> str:
        if not self.expired:
            return "no Cursor login was found"
        return "; ".join(
            f"{login.source} login expired {_local_time(login.expires_at)}"
            for login in self.expired
        )


def payload_has_token(payload: Mapping[str, object]) -> bool:
    return any(
        isinstance(token := payload.get(key), str) and token.strip()
        for key in CURSOR_AUTH_TOKEN_KEYS
    )


def usable_login_payload(payload: Mapping[str, object], now: float | None = None) -> bool:
    if not payload_has_token(payload):
        return False
    return not CursorLogin("projected", dict(payload)).expired(time.time() if now is None else now)


def choose_cursor_login(
    candidates: Iterable[CursorLogin], now: float | None = None
) -> CursorLoginChoice:
    moment = time.time() if now is None else now
    present = [login for login in candidates if payload_has_token(login.payload)]
    expired = tuple(login for login in present if login.expired(moment))
    unexpired = [login for login in present if not login.expired(moment)]
    with_known_expiry = sorted(
        (login for login in unexpired if login.expires_at is not None),
        key=_expiry_or_never,
        reverse=True,
    )
    with_unknown_expiry = [login for login in unexpired if login.expires_at is None]
    ranked = with_known_expiry + with_unknown_expiry
    return CursorLoginChoice(chosen=ranked[0] if ranked else None, expired=expired)


def _expiry_or_never(login: CursorLogin) -> float:
    expires_at = login.expires_at
    return 0.0 if expires_at is None else expires_at


def keychain_login(source_home: Path) -> CursorLogin | None:
    reader = _KEYCHAIN_READER_OVERRIDE.get() or _security_cli_reader(source_home)
    payload: dict[str, object] = {}
    for service, name in _KEYCHAIN_TOKEN_SERVICES:
        token = reader(service)
        if token is not None and token.strip():
            payload[name] = token.strip()
    return CursorLogin("macOS keychain", payload) if payload else None


def ide_login(state_db: Path) -> CursorLogin | None:
    try:
        with sqlite3.connect(
            state_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0
        ) as connection:
            payload: dict[str, object] = {}
            for key, name in _IDE_TOKEN_KEYS:
                row = cast(
                    "tuple[object, ...] | None",
                    connection.execute(
                        "SELECT value FROM ItemTable WHERE key = ?", (key,)
                    ).fetchone(),
                )
                if row is not None and isinstance(token := row[0], str) and token.strip():
                    payload[name] = token
    except (OSError, sqlite3.Error, ValueError):
        return None
    return CursorLogin("Cursor IDE", payload) if payload else None


def _security_cli_reader(source_home: Path) -> Callable[[str], str | None]:
    options = ProcessRunOptions(
        env={"HOME": str(source_home)},
        timeout=_KEYCHAIN_READ_TIMEOUT_SECONDS,
        label="cursor-login:keychain-read",
    )

    def read(service: str) -> str | None:
        try:
            result = run_process(
                "/usr/bin/security",
                ("find-generic-password", "-s", service, "-w"),
                options=options,
            )
        except ProcessExecutionError:
            return None
        return result.stdout if result.succeeded else None

    return read


def _jwt_expiry(token: str) -> float | None:
    parts = token.split(".")
    if len(parts) != _JWT_SEGMENT_COUNT:
        return None
    encoded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims: object = json.loads(base64.urlsafe_b64decode(encoded))
    except (binascii.Error, ValueError):
        return None
    if not isinstance(claims, dict):
        return None
    expiry = cast("dict[str, object]", claims).get("exp")
    return float(expiry) if isinstance(expiry, int | float) else None


def _local_time(epoch_seconds: float | None) -> str:
    if epoch_seconds is None:
        return "at an unknown time"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch_seconds))


__all__ = [
    "CURSOR_AUTH_TOKEN_KEYS",
    "CursorLogin",
    "CursorLoginChoice",
    "choose_cursor_login",
    "ide_login",
    "keychain_login",
    "payload_has_token",
    "usable_login_payload",
]
