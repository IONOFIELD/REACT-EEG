# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""neuPrint credential lookup. Read-only: this module never writes a token."""

from __future__ import annotations

import os
from pathlib import Path

# One lookup for every tool in this project, in the same order as FLYCNS flycns/windows.py
# (lookup_token): NEUPRINT_TOKEN, NEUPRINT_APPLICATION_CREDENTIALS, the OS keychain, then the
# token file FLYCNS setup saved before it moved to the keychain. A token stored once by any of
# them is found by all of them. This module only reads; it never writes a token anywhere.
ENV_VARS = ("NEUPRINT_TOKEN", "NEUPRINT_APPLICATION_CREDENTIALS")
KEYCHAIN_SERVICE = "neuprint.janelia.org"
KEYCHAIN_USERNAME = "token"
TOKEN_FILE = Path.home() / ".neuprint_token"

TOKEN_HELP = (
    "No neuPrint token. Run FLYCNS setup.cmd once (it stores the token in the OS keychain), "
    "or set NEUPRINT_TOKEN. Also checked: NEUPRINT_APPLICATION_CREDENTIALS, the keychain entry "
    f"{KEYCHAIN_SERVICE!r} / {KEYCHAIN_USERNAME!r}, and {TOKEN_FILE.name} in your home folder."
)


class TokenError(RuntimeError):
    """Raised when a neuPrint call was requested and no credential is available."""


def _keychain_token() -> str | None:
    try:
        import keyring
    except ImportError:
        return None
    try:
        value = keyring.get_password(KEYCHAIN_SERVICE, KEYCHAIN_USERNAME)
    except Exception:
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _file_token(path: Path | None = None) -> str | None:
    """The token file FLYCNS setup wrote. Decoded as FLYCNS does: UTF-8, UTF-8 with BOM, or the
    UTF-16 that PowerShell 5 `echo token > file` writes. Read only; a missing file is None."""
    path = Path(path or TOKEN_FILE)
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    order = ("utf-16", "utf-8-sig") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "utf-16")
    for enc in order:
        try:
            text = "".join(raw.decode(enc).split())
        except UnicodeDecodeError:
            continue
        return text or None
    return None


def resolve_token() -> tuple[str | None, str | None]:
    """Return ``(token, source)``. ``source`` names where it came from; never the secret.
    Order matches FLYCNS: environment, keychain, then the token file."""
    for name in ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    cached = _keychain_token()
    if cached:
        return cached, f"keyring:{KEYCHAIN_SERVICE}"
    filed = _file_token()
    if filed:
        return filed, f"file:~/{TOKEN_FILE.name}"
    return None, None


def require_token() -> tuple[str, str]:
    token, source = resolve_token()
    if not token or not source:
        raise TokenError(TOKEN_HELP)
    return token, source


def scrub(message: str, token: str | None) -> str:
    """Drop the credential if a library echoed it into an error string."""
    if token and message and token in message:
        return message.replace(token, "[redacted]")
    return message
