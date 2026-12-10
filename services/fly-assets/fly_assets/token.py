# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""neuPrint credential lookup. Read-only: this module never writes a token."""

from __future__ import annotations

import os

# FLYCNS reads NEUPRINT_TOKEN. neuprint-python reads NEUPRINT_APPLICATION_CREDENTIALS.
# Checked in that order. A token file (FLYCNS's ~/.neuprint_token) is intentionally
# not read: INTERFACES.md allows the environment or the OS keychain only.
ENV_VARS = ("NEUPRINT_TOKEN", "NEUPRINT_APPLICATION_CREDENTIALS")
KEYCHAIN_SERVICE = "neuprint.janelia.org"
KEYCHAIN_USERNAME = "token"

TOKEN_HELP = (
    "No neuPrint token. Set NEUPRINT_TOKEN or NEUPRINT_APPLICATION_CREDENTIALS, "
    f"or store it in the OS keychain as service {KEYCHAIN_SERVICE!r}, "
    f"username {KEYCHAIN_USERNAME!r} (Python keyring). "
    "fly-assets does not read or write a token file."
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


def resolve_token() -> tuple[str | None, str | None]:
    """Return ``(token, source)``. ``source`` names the env var or ``keyring``; never the secret."""
    for name in ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    cached = _keychain_token()
    if cached:
        return cached, f"keyring:{KEYCHAIN_SERVICE}"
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
