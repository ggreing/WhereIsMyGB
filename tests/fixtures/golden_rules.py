"""Golden fixture for the rule layer (DESIGN §12): a fake user profile under ``tmp_path``.

``build_rules_golden(profile)`` creates, below ``profile`` (the isolated ``USERPROFILE`` of
``conftest``; always inside pytest's temp folder on C:):

- ``AppData/LocalLow/NPKI/yessign/USER/signCert.der``           -> protected
- ``AppData/Local/Kakao/KakaoTalk/users/abc123/chat_data/...``  -> rule disabled by default
- ``AppData/Local/Programs/SomeApp/resources/app/node_modules`` -> must NOT match
- ``code/web/node_modules`` (package.json + lock, idle)         -> node_modules
- ``code/py/.venv`` without lock + ``code/py/__pycache__``      -> review / safe
- ``code/vm/.venv`` with lock holding ``disk.vhdx``             -> not selectable
- ``code/rs/target`` with ``Cargo.toml`` + exact CACHEDIR.TAG    -> cargo target
- ``code/fake/target`` with a wrong CACHEDIR.TAG signature      -> no match
- ``.cache/huggingface/hub`` with CACHEDIR.TAG, one model and one dataset -> per item
- ``AppData/Local/Temp/old.tmp`` (old) and ``fresh.tmp`` (now)  -> only old matches
- ``Downloads/old-setup.exe`` (old)                              -> review
- ``Synced/.stfolder`` (Syncthing marker) with ``proj/__pycache__`` and ``vm.vhdx``
  -> sync root: demoted, vhdx protected

Every file is tiny. All files and folders get an mtime 200 days in the past except
``fresh.tmp``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from storage_advisor.rules.tree import CACHEDIR_TAG_SIGNATURE

__all__ = ["OLD_AGE_S", "build_rules_golden"]

OLD_AGE_S = 200 * 86_400

_FILES: dict[str, bytes] = {
    "AppData/LocalLow/NPKI/yessign/USER/signCert.der": b"cert",
    "AppData/Local/Kakao/KakaoTalk/users/abc123/chat_data/img.jpg": b"j" * 300,
    "AppData/Local/Programs/SomeApp/resources/app/package.json": b"{}",
    "AppData/Local/Programs/SomeApp/resources/app/package-lock.json": b"{}",
    "AppData/Local/Programs/SomeApp/resources/app/node_modules/dep/index.js": b"x" * 200,
    "code/web/package.json": b"{}",
    "code/web/package-lock.json": b"{}",
    "code/web/node_modules/dep/index.js": b"x" * 500,
    "code/py/main.py": b"print()",
    "code/py/.venv/pyvenv.cfg": b"home = x",
    "code/py/.venv/Lib/site-packages/m.py": b"m",
    "code/py/__pycache__/main.cpython-313.pyc": b"c" * 100,
    "code/vm/uv.lock": b"lock",
    "code/vm/.venv/pyvenv.cfg": b"home = x",
    "code/vm/.venv/disk.vhdx": b"v" * 100,
    "code/rs/Cargo.toml": b"[package]",
    "code/rs/target/CACHEDIR.TAG": CACHEDIR_TAG_SIGNATURE + b"\n# cargo\n",
    "code/rs/target/debug/app.exe": b"e" * 400,
    "code/fake/Cargo.toml": b"[package]",
    "code/fake/target/CACHEDIR.TAG": b"Signature: not-the-real-one-000000000000000",
    "code/fake/target/debug/app.exe": b"e" * 10,
    ".cache/huggingface/hub/CACHEDIR.TAG": CACHEDIR_TAG_SIGNATURE,
    ".cache/huggingface/hub/models--org--model/blobs/abc": b"w" * 700,
    ".cache/huggingface/hub/datasets--org--set/blobs/def": b"d" * 300,
    "AppData/Local/Temp/old.tmp": b"t" * 50,
    "AppData/Local/Temp/fresh.tmp": b"t" * 50,
    "Downloads/old-setup.exe": b"s" * 80,
    "Synced/.stfolder/marker": b"",
    "Synced/proj/__pycache__/x.pyc": b"p",
    "Synced/vm.vhdx": b"v",
}


def build_rules_golden(profile: Path) -> list[Path]:
    """Create the tree (see module docstring) and return the created files."""
    created: list[Path] = []
    for rel, data in _FILES.items():
        path = profile / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        created.append(path)
    old = time.time() - OLD_AGE_S
    for dirpath, dirnames, filenames in os.walk(profile, topdown=False):
        for name in [*filenames, *dirnames]:
            p = Path(dirpath, name)
            if name != "fresh.tmp":
                os.utime(p, (old, old))
    return created
