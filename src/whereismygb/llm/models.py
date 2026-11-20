r"""The local model: built-in manifest, download, verification, removal (DESIGN §8.6, ADR-0003).

**Manifest** (:data:`MANIFEST`): each entry pins a Hugging Face repository at a commit,
one GGUF file, its exact size and sha256 and its licence. The default is Qwen3.5-2B
(Q4_K_M, 1.28 GB) when the PC has at least 8 GB of RAM, else Qwen3.5-0.8B (Q4_K_M,
0.53 GB) (:func:`choose_model`). URL form:
``https://huggingface.co/<repo>/resolve/<revision>/<file>``.

**Download** (:func:`download_model`) runs only when called; the GUI asks for consent
first. It

1. checks the free space of the target volume (the bytes still missing plus a 1 GiB
   margin);
2. streams to ``<file>.part`` with an HTTP ``Range`` resume of an existing part, a
   progress callback and cancellation (a cancelled download keeps its ``.part``);
3. checks the size and sha256 and the GGUF magic bytes, then ``os.replace`` makes it the
   model file and writes a small stamp ``<file>.verified`` (size, ``mtime_ns``, sha256).
   A mismatch deletes the ``.part``.

Only ``https`` URLs are fetched (``http`` only to a loopback host, for tests), and every
redirect hop is checked the same way before it is followed (Hugging Face redirects to its
CDN).

**Verification on reuse** (:func:`verify_model`): a model whose stamp matches its current
size and ``mtime_ns`` (and the manifest's sha256) is trusted without hashing; otherwise
the file is hashed once (1.3 GB: only on a worker thread, before the engine starts) and
the stamp is written again when it matches. The settings page's status only compares the
size (:func:`installed_model`).

**Folder**: ``<data dir>\models`` by default; an override names a parent folder only
and the model lives in its own subfolder ``whereismygb-models`` (DESIGN §9.2: drive roots,
the profile, known folders and UNC paths are refused). Both carry the
``.whereismygb-owned`` marker. :func:`remove_model` deletes only the manifest's file
names (and their ``.part``) inside a marked folder, never through a link.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from whereismygb.__about__ import __version__
from whereismygb.core.appdirs import (
    claim_dir,
    is_owned,
    read_install_id,
    validate_override_root,
)
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.llm.backend import endpoint_class_for
from whereismygb.llm.privacy import EndpointClass

__all__ = [
    "BASE_URL",
    "DEFAULT_MODEL",
    "LOW_RAM_MODEL",
    "MANIFEST",
    "MODELS_SUBDIR",
    "OVERRIDE_SUBDIR",
    "SPACE_MARGIN",
    "ModelError",
    "ModelSpec",
    "choose_model",
    "download_model",
    "installed_model",
    "model_dir",
    "model_url",
    "remove_model",
    "verify_model",
]

BASE_URL = "https://huggingface.co"
MODELS_SUBDIR = "models"
OVERRIDE_SUBDIR = "whereismygb-models"
#: Free space kept besides the model (bytes).
SPACE_MARGIN = 1024**3
_LOW_RAM_BYTES = 8 * 1024**3
_CHUNK = 1024 * 1024
_GGUF_MAGIC = b"GGUF"


class ModelError(Exception):
    """``code``: ``no_space``, ``network``, ``http``, ``checksum``, ``not_gguf``,
    ``cancelled``, ``unsafe_location`` or ``io``."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ModelSpec:
    id: str
    repo: str
    revision: str
    file: str
    size: int
    sha256: str
    license: str
    min_ram_bytes: int = 0


DEFAULT_MODEL = ModelSpec(
    id="qwen3.5-2b-q4_k_m",
    repo="unsloth/Qwen3.5-2B-GGUF",
    revision="f6d5376be1edb4d416d56da11e5397a961aca8ae",
    file="Qwen3.5-2B-Q4_K_M.gguf",
    size=1_280_835_840,
    sha256="aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223",
    license="Apache-2.0",
    min_ram_bytes=_LOW_RAM_BYTES,
)
LOW_RAM_MODEL = ModelSpec(
    id="qwen3.5-0.8b-q4_k_m",
    repo="unsloth/Qwen3.5-0.8B-GGUF",
    revision="6ab461498e2023f6e3c1baea90a8f0fe38ab64d0",
    file="Qwen3.5-0.8B-Q4_K_M.gguf",
    size=532_517_120,
    sha256="bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517",
    license="Apache-2.0",
)
#: Largest first: :func:`choose_model` takes the first entry the RAM allows.
MANIFEST: tuple[ModelSpec, ...] = (DEFAULT_MODEL, LOW_RAM_MODEL)


def choose_model(ram_bytes: int | None, manifest: Sequence[ModelSpec] = MANIFEST) -> ModelSpec:
    """The default model for this much RAM (unknown RAM: the low-RAM model)."""
    for spec in manifest:
        if ram_bytes is not None and ram_bytes >= spec.min_ram_bytes:
            return spec
    return manifest[-1]


def model_url(spec: ModelSpec, base_url: str = BASE_URL) -> str:
    return f"{base_url.rstrip('/')}/{spec.repo}/resolve/{spec.revision}/{spec.file}"


def model_dir(data_dir: Path, override: str | None = None) -> Path:
    """The owned model folder (created with its marker; see module docstring).

    Raises:
        ModelError: ``unsafe_location`` for a refused override or a foreign folder.
    """
    install_id = read_install_id(data_dir)
    if install_id is None:
        raise ModelError("unsafe_location", f"not an owned WhereIsMyGB folder: {data_dir}")
    try:
        if override:
            root = validate_override_root(override)
            return claim_dir(root / OVERRIDE_SUBDIR, install_id)
        return claim_dir(data_dir / MODELS_SUBDIR, install_id)
    except UnsafeLocationError as exc:
        raise ModelError("unsafe_location", f"cannot use this model folder ({exc.code})") from None


def _regular_file(path: Path) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    attrs = getattr(st, "st_file_attributes", 0)
    if stat.S_ISLNK(st.st_mode) or attrs & 0x400 or not stat.S_ISREG(st.st_mode):
        return None
    return st


def installed_model(
    directory: Path, manifest: Sequence[ModelSpec] = MANIFEST
) -> tuple[ModelSpec, Path] | None:
    """The first manifest model present in ``directory`` with its exact size."""
    for spec in manifest:
        path = directory / spec.file
        st = _regular_file(path)
        if st is not None and st.st_size == spec.size:
            return spec, path
    return None


def model_bytes(directory: Path, manifest: Sequence[ModelSpec] = MANIFEST) -> int:
    """Bytes the manifest's files and partial downloads take in ``directory``."""
    total = 0
    for spec in manifest:
        for name in (spec.file, spec.file + ".part"):
            st = _regular_file(directory / name)
            if st is not None:
                total += st.st_size
    return total


def remove_model(
    directory: Path, spec: ModelSpec | None = None, manifest: Sequence[ModelSpec] = MANIFEST
) -> int:
    """Delete ``spec``'s file and ``.part`` (every manifest model when None) from the owned
    ``directory``; returns the bytes freed.

    Raises:
        ModelError: ``unsafe_location`` when the folder has no marker.
    """
    if not is_owned(directory):
        raise ModelError("unsafe_location", f"not an owned model folder: {directory}")
    freed = 0
    for s in [spec] if spec is not None else list(manifest):
        for name in (s.file, s.file + ".part", s.file + _STAMP):
            path = directory / name
            st = _regular_file(path)
            if st is None:
                continue
            path.unlink()
            freed += st.st_size
    return freed


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and endpoint_class_for(url, resolver=lambda _h: ()) is (
        EndpointClass.LOOPBACK
    ):
        return
    raise ModelError("network", "model downloads use https only")


def _hash_file(path: Path, hasher: hashlib._Hash, cancel: threading.Event) -> None:
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            if cancel.is_set():
                raise ModelError("cancelled")
            hasher.update(chunk)


Progress = Callable[[int, int], None]
_STAMP = ".verified"


def _write_stamp(path: Path, spec: ModelSpec) -> None:
    st = os.lstat(path)
    doc = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": spec.sha256.casefold()}
    stamp = path.with_name(path.name + _STAMP)
    tmp = path.with_name(path.name + _STAMP + ".tmp")
    tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    tmp.replace(stamp)


def verify_model(path: Path, spec: ModelSpec, cancel: threading.Event | None = None) -> bool:
    """True when ``path`` is ``spec``'s file: by its stamp when that still matches the
    file's size and ``mtime_ns``, else by hashing it (and stamping it again). See module
    docstring."""
    st = _regular_file(path)
    if st is None or st.st_size != spec.size:
        return False
    stamp = path.with_name(path.name + _STAMP)
    try:
        doc = json.loads(stamp.read_text(encoding="utf-8")) if _regular_file(stamp) else None
    except (OSError, ValueError):
        doc = None
    if (
        isinstance(doc, dict)
        and doc.get("size") == st.st_size
        and doc.get("mtime_ns") == st.st_mtime_ns
        and doc.get("sha256") == spec.sha256.casefold()
    ):
        return True
    hasher = hashlib.sha256()
    try:
        _hash_file(path, hasher, cancel or threading.Event())
    except OSError:
        return False
    if hasher.hexdigest() != spec.sha256.casefold():
        return False
    with contextlib.suppress(OSError):  # verified now; hashed again next time otherwise
        _write_stamp(path, spec)
    return True


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an allowed URL (``_check_url``)."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        try:
            _check_url(newurl)
        except ModelError:
            close = getattr(fp, "close", None)
            if callable(close):
                close()  # the refused redirect's response is not read any further
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # type: ignore[arg-type]


def download_model(
    spec: ModelSpec,
    directory: Path,
    *,
    base_url: str = BASE_URL,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    free_space: Callable[[Path], int] | None = None,
    timeout_s: float = 60.0,
) -> Path:
    """Download and verify ``spec`` into the owned ``directory`` (see module docstring);
    returns the model path. An installed file of the right size is returned as is.

    Raises:
        ModelError: see :class:`ModelError` codes.
    """
    cancel = cancel or threading.Event()
    if not is_owned(directory):
        raise ModelError("unsafe_location", f"not an owned model folder: {directory}")
    final = directory / spec.file
    st = _regular_file(final)
    if st is not None and st.st_size == spec.size:
        if verify_model(final, spec, cancel):
            return final
        final.unlink()  # the right size but not the right file: download it again
    part = directory / (spec.file + ".part")
    pst = _regular_file(part)
    if pst is None and part.exists():
        raise ModelError("unsafe_location", f"refusing to write through {part}")
    have = pst.st_size if pst is not None else 0
    if have > spec.size:
        part.unlink()
        have = 0
    free = (free_space or (lambda p: shutil.disk_usage(p).free))(directory)
    if free < spec.size - have + SPACE_MARGIN:
        raise ModelError(
            "no_space",
            f"needs {spec.size - have + SPACE_MARGIN} bytes free, {free} are free",
        )
    url = model_url(spec, base_url)
    _check_url(url)
    hasher = hashlib.sha256()
    if have:
        _hash_file(part, hasher, cancel)
    headers = {"User-Agent": f"WhereIsMyGB/{__version__}", "Accept-Encoding": "identity"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - scheme checked
    try:
        resp = urllib.request.build_opener(_CheckedRedirect()).open(  # noqa: S310
            request, timeout=timeout_s
        )
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if not (code == 416 and have == spec.size):
            raise ModelError("http", f"the server answered {code}") from None
        resp = None
    except (urllib.error.URLError, OSError) as exc:
        raise ModelError("network", str(getattr(exc, "reason", exc))) from None
    if resp is not None:
        with resp:
            status = resp.status
            restart = status == 200 or (
                status == 206
                and not str(resp.headers.get("Content-Range", "")).startswith(f"bytes {have}-")
            )
            if status not in (200, 206):
                raise ModelError("http", f"the server answered {status}")
            if restart and have:
                have = 0
                hasher = hashlib.sha256()
            try:
                with part.open("wb" if restart else "ab") as out:
                    while True:
                        if cancel.is_set():
                            raise ModelError("cancelled")
                        chunk = resp.read(_CHUNK)
                        if not chunk:
                            break
                        have += len(chunk)
                        if have > spec.size:
                            raise ModelError("checksum", "the download is larger than expected")
                        out.write(chunk)
                        hasher.update(chunk)
                        if progress is not None:
                            progress(have, spec.size)
            except ModelError as exc:
                if exc.code != "cancelled":
                    part.unlink(missing_ok=True)
                raise
            except OSError as exc:
                raise ModelError("io", str(exc)) from None
    if have != spec.size or hasher.hexdigest() != spec.sha256.casefold():
        part.unlink(missing_ok=True)
        raise ModelError("checksum", "the downloaded file does not match the manifest")
    with part.open("rb") as fh:
        magic = fh.read(4)
    if magic != _GGUF_MAGIC:
        part.unlink(missing_ok=True)
        raise ModelError("not_gguf", "the downloaded file is not a GGUF model")
    part.replace(final)
    with contextlib.suppress(OSError):  # verified now; hashed again before first use otherwise
        _write_stamp(final, spec)
    return final
