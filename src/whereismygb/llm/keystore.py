r"""API keys in the Windows Credential Manager (DESIGN §9.1, ADR-0014).

One generic credential per provider, target name ``WhereIsMyGB/<provider>`` (e.g.
``WhereIsMyGB/anthropic``), persisted for the local machine profile of the current
user, through pywin32's ``win32cred`` (already a dependency). Keys are never written to
files, logs, the databases or exception messages: errors here name the provider only.

``cred_api`` is a module attribute so tests replace it with a fake; they never touch the
real Credential Manager.
"""

from __future__ import annotations

import re
import sys
from typing import Any

__all__ = [
    "PROVIDERS",
    "KeyStoreError",
    "delete_key",
    "get_key",
    "has_key",
    "set_key",
    "target_name",
]

#: Providers that may store a key (``openai_compat`` covers OpenAI, Gemini, LM Studio...).
PROVIDERS = ("anthropic", "openai_compat")
_TARGET_PREFIX = "WhereIsMyGB/"
_USER_NAME = "whereismygb"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_KEY_CHARS = 1024
_PRINTABLE = re.compile(r"^[\x21-\x7e]+$")

#: The ``win32cred`` module (None until first use; tests set a fake).
cred_api: Any = None


class KeyStoreError(Exception):
    """The Credential Manager could not be used (never carries the key)."""


def _api() -> Any:
    global cred_api
    if cred_api is None:
        if sys.platform != "win32":
            raise KeyStoreError("the Windows Credential Manager is not available here")
        try:
            import win32cred
        except ImportError as exc:  # pragma: no cover - pywin32 is a Windows dependency
            raise KeyStoreError("pywin32 is not installed") from exc
        cred_api = win32cred
    return cred_api


def target_name(provider: str) -> str:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}")
    return _TARGET_PREFIX + provider


def _winerror(exc: BaseException) -> int | None:
    value = getattr(exc, "winerror", None)
    if value is None and exc.args and isinstance(exc.args[0], int):
        value = exc.args[0]
    return value if isinstance(value, int) else None


def get_key(provider: str) -> str | None:
    """The stored key, or None when there is none."""
    api = _api()
    try:
        cred = api.CredRead(target_name(provider), _CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        if _winerror(exc) == _ERROR_NOT_FOUND:
            return None
        raise KeyStoreError(f"cannot read the {provider} key") from None
    blob = cred.get("CredentialBlob") if isinstance(cred, dict) else None
    if isinstance(blob, bytes | bytearray):
        text = bytes(blob).decode("utf-16-le", "replace")
    elif isinstance(blob, str):
        text = blob
    else:
        return None
    return text.strip() or None


def has_key(provider: str) -> bool:
    return get_key(provider) is not None


def set_key(provider: str, key: str) -> None:
    """Store ``key`` for ``provider`` (replacing an older one).

    Raises:
        ValueError: the key is empty, too long or holds spaces / control characters.
        KeyStoreError: the Credential Manager refused it.
    """
    key = key.strip()
    if not key or len(key) > _MAX_KEY_CHARS or not _PRINTABLE.match(key):
        raise ValueError("that does not look like an API key")
    api = _api()
    credential: dict[str, Any] = {
        "Type": _CRED_TYPE_GENERIC,
        "TargetName": target_name(provider),
        "UserName": _USER_NAME,
        "CredentialBlob": key,
        "Comment": "WhereIsMyGB AI labelling",
        "Persist": _CRED_PERSIST_LOCAL_MACHINE,
    }
    try:
        api.CredWrite(credential, 0)
    except Exception:
        raise KeyStoreError(f"cannot store the {provider} key") from None


def delete_key(provider: str) -> bool:
    """Remove the stored key; False when there was none."""
    api = _api()
    try:
        api.CredDelete(target_name(provider), _CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        if _winerror(exc) == _ERROR_NOT_FOUND:
            return False
        raise KeyStoreError(f"cannot delete the {provider} key") from None
    return True
