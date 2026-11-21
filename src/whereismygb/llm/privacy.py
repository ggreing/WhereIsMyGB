r"""Masking of paths sent to a non-bundled backend (DESIGN §8.7, ADR-0006).

Endpoint classes: ``bundled`` (our own engine on 127.0.0.1) gets raw paths; ``loopback``
(a host that resolves only to 127.0.0.0/8 or ::1, e.g. Ollama) and ``remote`` (anything
else, including LAN hosts and names that do not resolve) get masked paths by default
(privacy level ``balanced``). ``off`` sends raw paths to a non-bundled endpoint; it needs
its own consent record for that exact host (see ``llm.state.ConsentStore``).

Masking a path (``balanced``), segment by segment, after the drive:

1. **Root**: a path inside ``%USERPROFILE%`` starts with ``%USERPROFILE%``.
2. **Identity**: the user name, the profile folder name, ``%USERDOMAIN%`` and the
   computer name (from the environment and ``platform.node()``; OneDrive account values
   join in a later slice) become ``<USER>`` / ``<ORG>`` / ``<PC>``; an e-mail address
   becomes ``<EMAIL>``. A segment that is more than those tokens is hashed (step 5):
   masking always wins over the keep-list.
3. **Keep-list**: known folder, development, cache and common vendor folder names are
   kept as they are (``node_modules``, ``AppData``, ``Steam``...).
4. **Shape**: ``<GUID>``, ``<HEX>``, ``<DATE>``, ``<VER>``, ``<YEAR>``, ``<NUM>``.
5. **Everything else**: ``<D:xxxxxxxx>`` (folders, 8 hex) / ``<F:xxxxxxxxxx>.ext``
   (files, 10 hex, the extension kept when it is short and alphanumeric): HMAC-SHA256
   with the per-install secret key over the folded name. Two different names that would
   share a token in one request get longer tokens. Never a plain hash.

The secret key lives in ``secret.key`` in the owned data folder (JSON with ``key_id`` and
the key; created once, only inside a folder with the ``.whereismygb-owned`` marker). Its
``key_id`` is part of the cache key, so a new key invalidates masked cache entries.

**Extensions** (:meth:`Masker.ext`) are names too: when masking, an extension is sent
only when it is 1-8 lower-case letters or digits and holds no identity value; anything
else becomes ``<EXT>``. Unmasked (the bundled engine) it is cleaned and cut to
:data:`EXT_MAX` characters.

**Unmasking** (:meth:`Masker.unmask`) keeps no reverse table: tokens in a model reason are
resolved by recomputing the HMAC of the item's own path segments and sample child names.
Tokens that resolve to nothing show as "(folder)" / "(file)". Masking lowers the risk of
re-identification; it does not remove it.
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from whereismygb.core.appdirs import is_owned
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.core.models import ext_of
from whereismygb.llm.features import display_name
from whereismygb.locales import tr
from whereismygb.rules import keys

__all__ = [
    "EXT_MAX",
    "KEEP_NAMES",
    "SECRET_FILE",
    "EndpointClass",
    "Identity",
    "Masker",
    "PrivacyLevel",
    "SecretKey",
    "gather_identity",
    "load_or_create_secret",
    "needs_masking",
]

SECRET_FILE = "secret.key"  # noqa: S105 - a file name
#: Longest extension sent unmasked (the bundled engine).
EXT_MAX = 16
#: An extension that cannot be sent as it is (masking).
EXT_TOKEN = "<EXT>"  # noqa: S105 - a placeholder, not a secret


class EndpointClass(enum.StrEnum):
    BUNDLED = "bundled"
    LOOPBACK = "loopback"
    REMOTE = "remote"


class PrivacyLevel(enum.StrEnum):
    OFF = "off"
    BALANCED = "balanced"


def needs_masking(endpoint: EndpointClass, level: PrivacyLevel) -> bool:
    """Raw paths go only to the bundled engine, or where the user chose ``off``."""
    return endpoint is not EndpointClass.BUNDLED and level is PrivacyLevel.BALANCED


#: Folded folder / file names sent as they are (step 3). Known folders, development and
#: cache folders, and common vendor and launcher folders.
KEEP_NAMES: frozenset[str] = frozenset(
    keys.fold(n)
    for n in (
        # known folders and system areas
        *("Users", "Public", "Desktop", "Documents", "Downloads", "Pictures", "Music"),
        *("Videos", "Saved Games", "Favorites", "Contacts", "Links", "Searches"),
        *("AppData", "Local", "LocalLow", "Roaming", "Temp", "Packages", "Programs"),
        *("Program Files", "Program Files (x86)", "ProgramData", "Windows"),
        *("Microsoft", "Google", "Mozilla", "Apple", "Adobe", "NVIDIA", "AMD", "Intel"),
        # development
        *(".git", ".github", "node_modules", "__pycache__", ".venv", "venv", "env"),
        *("site-packages", "Lib", "Scripts", "include", "bin", "obj", "out", "build"),
        *("dist", "target", "debug", "release", ".next", ".nuxt", ".angular", ".turbo"),
        *(".gradle", ".m2", ".nuget", "packages", ".cargo", ".rustup", ".npm", ".yarn"),
        *(".pnpm-store", "pnpm", ".cache", "cache", "Cache", "caches", "logs", "log"),
        *("tmp", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "coverage"),
        *(".android", "Android", "Sdk", ".vscode", ".idea", ".vs", "ipch", "x64", "x86"),
        *("src", "test", "tests", "docs", "data", "assets", "vendor", "third_party"),
        *("conda", "anaconda3", "miniconda3", "pkgs", "envs", ".conda", "pip", "uv"),
        *("Docker", "wsl", "Hyper-V", "Virtual Machines", "VirtualBox VMs"),
        # machine learning
        *("huggingface", "hub", ".ollama", "models", "datasets", "checkpoints"),
        *("torch", "transformers", "diffusers", "ComfyUI", "stable-diffusion-webui"),
        # games and launchers
        *("Steam", "steamapps", "common", "workshop", "shadercache", "Epic Games"),
        *("Battle.net", "Riot Games", "EA Games", "Ubisoft", "GOG Galaxy"),
        *("XboxGames", "WindowsApps"),
        # browsers and apps
        *("Chrome", "Edge", "Firefox", "User Data", "Default", "Code Cache"),
        *("GPUCache", "Service Worker", "CacheStorage", "IndexedDB", "Crashpad"),
        *("CrashDumps", "Installer", "Updates", "backup", "backups", "archive"),
        *("Recordings", "Screenshots", "Camera Roll", "OneDrive"),
    )
)

_GUID = re.compile(r"^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$", re.I)
_HEX = re.compile(r"^[0-9a-f]{8,}$", re.I)
_DATE = re.compile(r"^(19|20)\d{2}([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])$")
_VER = re.compile(r"^v?\d+(\.\d+){1,3}([-_.+]?[a-z0-9]+)?$", re.I)
_YEAR = re.compile(r"^(19|20)\d{2}$")
_NUM = re.compile(r"^\d+$")
_EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
_TOKEN = re.compile(r"<([DF]):([0-9a-f]{8,64})>(\.[a-z0-9]{1,8})?")
_PLACEHOLDER_ONLY = re.compile(r"^(?:<(?:USER|ORG|PC|EMAIL)>|[^0-9A-Za-z])*$")
_EXT_OK = re.compile(r"^[a-z0-9]{1,8}$")


@dataclass(frozen=True, slots=True)
class Identity:
    """Identity tokens, longest first per kind (case-insensitive matching)."""

    users: tuple[str, ...] = ()
    orgs: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    profile: str | None = None
    """``%USERPROFILE%``."""

    def tokens(self) -> list[tuple[str, str]]:
        """``(value, placeholder)``, longest value first."""
        pairs = [(v, "<USER>") for v in self.users]
        pairs += [(v, "<ORG>") for v in self.orgs]
        pairs += [(v, "<PC>") for v in self.hosts]
        return sorted(pairs, key=lambda p: -len(p[0]))


def _uniq(values: Iterable[str | None]) -> tuple[str, ...]:
    out: list[str] = []
    for v in values:
        v = (v or "").strip()
        if len(v) >= 2 and v.casefold() not in (o.casefold() for o in out):
            out.append(v)
    return tuple(out)


def gather_identity(env: Mapping[str, str] | None = None, *, node: str | None = None) -> Identity:
    """Identity tokens from the environment (``USERNAME``, the ``USERPROFILE`` folder
    name, ``USERDOMAIN``, ``COMPUTERNAME``) and the computer name. Reads nothing else
    (no registry in this slice)."""
    env = os.environ if env is None else env
    profile = env.get("USERPROFILE") or None
    # USERPROFILE is a Windows path: split it with Windows rules on every platform.
    profile_name = PureWindowsPath(profile).name if profile else None
    host = platform.node() if node is None else node
    return Identity(
        users=_uniq((env.get("USERNAME"), profile_name)),
        orgs=_uniq((env.get("USERDOMAIN"),)),
        hosts=_uniq((env.get("COMPUTERNAME"), host)),
        profile=profile,
    )


# --- the secret key -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SecretKey:
    key: bytes = field(repr=False)
    key_id: str


def _key_id(key: bytes) -> str:
    return hashlib.sha256(b"whereismygb-key-id:" + key).hexdigest()[:12]


def load_or_create_secret(data_dir: Path) -> SecretKey:
    """The per-install HMAC key from ``<data_dir>/secret.key``, created on first use.

    Raises:
        UnsafeLocationError: ``data_dir`` is not an owned folder (no marker), or the file
            is a link or not a regular file.
        OSError: the file cannot be read or created.
    """
    if not is_owned(data_dir):
        raise UnsafeLocationError(f"not an owned WhereIsMyGB folder: {data_dir}", code="not_owned")
    path = data_dir / SECRET_FILE
    for _ in range(2):
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            key = secrets.token_bytes(32)
            payload = {"version": 1, "key_id": _key_id(key), "key": key.hex()}
            try:
                with path.open("x", encoding="utf-8") as fh:
                    fh.write(json.dumps(payload) + "\n")
            except FileExistsError:
                continue  # created concurrently: read that one
            return SecretKey(key, _key_id(key))
        if path.is_symlink() or not path.is_file() or st.st_size > 4096:
            raise UnsafeLocationError(f"refusing to use {path}", code="not_a_file")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            key = bytes.fromhex(str(data["key"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise OSError(f"{path} is damaged; delete it to create a new key") from exc
        if len(key) < 16:
            raise OSError(f"{path} is damaged; delete it to create a new key")
        return SecretKey(key, _key_id(key))
    raise OSError(f"cannot create {path}")


# --- masking ------------------------------------------------------------------------------


def _segments(path: str) -> list[str]:
    return [s for s in path.replace("/", "\\").split("\\") if s]


class Masker:
    """Masks paths and names for one request (tokens grow on a collision inside it).

    ``level`` OFF (or ``secret=None`` with OFF) returns display-safe raw names."""

    def __init__(self, secret: SecretKey | None, identity: Identity, level: PrivacyLevel) -> None:
        if level is PrivacyLevel.BALANCED and secret is None:
            raise ValueError("balanced masking needs the secret key")
        self._secret = secret
        self._identity = identity
        self.level = level
        self._seen: dict[str, str] = {}  # token -> folded original

    @property
    def key_id(self) -> str | None:
        return self._secret.key_id if self._secret is not None and self.masking else None

    @property
    def masking(self) -> bool:
        return self.level is PrivacyLevel.BALANCED

    def new_request(self) -> Masker:
        """A masker with the same key and identity and an empty collision table."""
        return Masker(self._secret, self._identity, self.level)

    # -- tokens --

    def _digest(self, kind: str, name: str) -> str:
        if self._secret is None:
            raise ValueError("no secret key")
        msg = f"{kind}:{keys.fold(name)}".encode()
        return hmac.new(self._secret.key, msg, hashlib.sha256).hexdigest()

    def _token(self, kind: str, name: str) -> str:
        digest = self._digest(kind, name)
        folded = keys.fold(name)
        n = 8 if kind == "D" else 10
        while True:
            tok = f"<{kind}:{digest[:n]}>"
            other = self._seen.get(tok)
            if other is None or other == folded or n >= len(digest):
                self._seen[tok] = folded
                return tok
            n += 4

    def _identity_sub(self, name: str) -> str:
        out = _EMAIL.sub("<EMAIL>", name)
        for value, placeholder in self._identity.tokens():
            out = re.sub(re.escape(value), placeholder, out, flags=re.IGNORECASE)
        return out

    def name(self, name: str, *, is_dir: bool) -> str:
        """One folder or file name as it is sent."""
        shown = display_name(name)
        if not self.masking:
            return shown
        sub = self._identity_sub(name)
        if sub != name:
            if _PLACEHOLDER_ONLY.match(sub):
                return sub
            return self._hashed(name, is_dir=is_dir)
        if keys.fold(name) in KEEP_NAMES:
            return shown
        stem = name
        if not is_dir:
            ext = ext_of(name)
            if ext:
                stem = name[: -len(ext) - 1]
        for pattern, token in (
            (_GUID, "<GUID>"),
            (_DATE, "<DATE>"),
            (_YEAR, "<YEAR>"),
            (_NUM, "<NUM>"),
            (_HEX, "<HEX>"),
            (_VER, "<VER>"),
        ):
            if pattern.match(stem):
                if is_dir or stem == name:
                    return token
                return token + name[len(stem) :].casefold()
        return self._hashed(name, is_dir=is_dir)

    def ext(self, ext: str) -> str:
        """One extension (without the dot) as it is sent (see module docstring)."""
        shown = display_name(ext)[:EXT_MAX]
        if not self.masking:
            return shown
        if not ext or self._identity_sub(ext) != ext or not _EXT_OK.match(ext):
            return EXT_TOKEN
        return ext

    def _hashed(self, name: str, *, is_dir: bool) -> str:
        if is_dir:
            return self._token("D", name)
        ext = ext_of(name)
        suffix = f".{ext}" if ext and _EXT_OK.match(ext) else ""
        return self._token("F", name) + suffix

    def path(self, path: str, *, is_dir: bool) -> str:
        """A whole path as it is sent: ``%USERPROFILE%\\Documents\\<D:...>\\exports``."""
        if not self.masking:
            return "\\".join(display_name(s) for s in _segments(path))
        segs = _segments(path)
        head: list[str] = []
        rest = segs
        profile = self._identity.profile
        if profile:
            psegs = _segments(profile)
            if len(segs) >= len(psegs) and [keys.fold(s) for s in segs[: len(psegs)]] == [
                keys.fold(s) for s in psegs
            ]:
                head, rest = ["%USERPROFILE%"], segs[len(psegs) :]
        if not head and rest and rest[0].endswith(":"):
            head, rest = [rest[0].upper()], rest[1:]
        out = list(head)
        for i, seg in enumerate(rest):
            last = i == len(rest) - 1
            out.append(self.name(seg, is_dir=is_dir or not last))
        return "\\".join(out)

    # -- unmasking --

    def unmask(self, text: str, path: str, children: Iterable[tuple[str, bool]], lang: str) -> str:
        """``text`` (a model reason) with tokens resolved against the item's own path
        segments and sample child names (see module docstring)."""
        if not self.masking or not text:
            return text
        digests: dict[tuple[str, str], str] = {}
        for seg in _segments(path)[1:]:  # the item itself may be a folder or a file
            for kind in ("D", "F"):
                digests[(kind, self._digest(kind, seg))] = seg
        for name, is_dir in children:
            kind = "D" if is_dir else "F"
            digests[(kind, self._digest(kind, name))] = name

        def resolve(m: re.Match[str]) -> str:
            kind, hexpart = m.group(1), m.group(2)
            hits = {n for (k, d), n in digests.items() if k == kind and d.startswith(hexpart)}
            if len(hits) == 1:
                return display_name(hits.pop())  # the name already holds its extension
            unresolved = tr(lang, "ai.token.folder" if kind == "D" else "ai.token.file")
            return unresolved + (m.group(3) or "")

        out = _TOKEN.sub(resolve, text)
        for placeholder, values in (
            ("<USER>", self._identity.users),
            ("<ORG>", self._identity.orgs),
            ("<PC>", self._identity.hosts),
        ):
            if values:
                out = out.replace(placeholder, display_name(values[0]))
        if self._identity.profile:
            out = out.replace("%USERPROFILE%", "~")
        return out
