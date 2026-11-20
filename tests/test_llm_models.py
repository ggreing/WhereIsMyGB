"""The model manager against a local fake file server and a test-only manifest."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from fixtures.llm import FileServer
from whereismygb.core.appdirs import MARKER_NAME, AppDirs, ensure_dirs, is_owned
from whereismygb.llm.models import (
    DEFAULT_MODEL,
    LOW_RAM_MODEL,
    MANIFEST,
    OVERRIDE_SUBDIR,
    ModelError,
    ModelSpec,
    choose_model,
    download_model,
    installed_model,
    model_bytes,
    model_dir,
    model_url,
    remove_model,
)

DATA = b"GGUF" + os.urandom(2_500_000)


def spec_for(data: bytes, name: str = "tiny.gguf") -> ModelSpec:
    return ModelSpec(
        id="tiny",
        repo="test/tiny-GGUF",
        revision="0" * 40,
        file=name,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        license="MIT",
    )


SPEC = spec_for(DATA)
PATH = f"/{SPEC.repo}/resolve/{SPEC.revision}/{SPEC.file}"
BIG = 10**15


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    return base


@pytest.fixture
def mdir(data_dir: Path) -> Path:
    return model_dir(data_dir)


@pytest.fixture
def server() -> Iterator[FileServer]:
    s = FileServer(PATH, DATA)
    yield s
    s.close()


def test_builtin_manifest_and_choice() -> None:
    assert DEFAULT_MODEL.repo == "unsloth/Qwen3.5-2B-GGUF"
    assert DEFAULT_MODEL.size == 1_280_835_840 and DEFAULT_MODEL.license == "Apache-2.0"
    assert LOW_RAM_MODEL.file == "Qwen3.5-0.8B-Q4_K_M.gguf" and LOW_RAM_MODEL.size == 532_517_120
    assert model_url(DEFAULT_MODEL) == (
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/"
        "f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf"
    )
    assert choose_model(16 * 1024**3) is DEFAULT_MODEL
    assert choose_model(8 * 1024**3) is DEFAULT_MODEL
    assert choose_model(8 * 1024**3 - 1) is LOW_RAM_MODEL
    assert choose_model(None) is LOW_RAM_MODEL
    assert len(MANIFEST) == 2


def test_model_dir_default_and_override(data_dir: Path, tmp_path: Path) -> None:
    d = model_dir(data_dir)
    assert d == data_dir / "models" and is_owned(d)
    root = tmp_path / "bigdisk"
    root.mkdir()
    o = model_dir(data_dir, str(root))
    assert o == root / OVERRIDE_SUBDIR and (o / MARKER_NAME).is_file()
    with pytest.raises(ModelError) as info:
        model_dir(data_dir, "C:\\")
    assert info.value.code == "unsafe_location"
    with pytest.raises(ModelError):
        model_dir(tmp_path / "not-owned")


def test_download_verifies_and_reports_progress(mdir: Path, server: FileServer) -> None:
    seen: list[tuple[int, int]] = []
    path = download_model(
        SPEC,
        mdir,
        base_url=server.base_url,
        progress=lambda a, b: seen.append((a, b)),
        free_space=lambda p: BIG,
    )
    assert path.read_bytes() == DATA and not (mdir / (SPEC.file + ".part")).exists()
    assert seen[-1] == (len(DATA), len(DATA)) and len(seen) >= 2
    assert installed_model(mdir, [SPEC]) == (SPEC, path)
    assert download_model(SPEC, mdir, base_url="http://127.0.0.1:9") == path  # already there
    assert "range" not in server.requests[0]


def test_resume_with_range(mdir: Path, server: FileServer) -> None:
    (mdir / (SPEC.file + ".part")).write_bytes(DATA[:700_000])
    path = download_model(SPEC, mdir, base_url=server.base_url, free_space=lambda p: BIG)
    assert path.read_bytes() == DATA
    assert server.requests[0]["range"] == "bytes=700000-"


def test_server_ignoring_range_restarts(mdir: Path, server: FileServer) -> None:
    server.ignore_range = True
    (mdir / (SPEC.file + ".part")).write_bytes(DATA[:700_000])
    assert (
        download_model(SPEC, mdir, base_url=server.base_url, free_space=lambda p: BIG).read_bytes()
        == DATA
    )


def test_complete_part_and_416(mdir: Path, server: FileServer) -> None:
    (mdir / (SPEC.file + ".part")).write_bytes(DATA)
    assert download_model(SPEC, mdir, base_url=server.base_url, free_space=lambda p: BIG).is_file()


def test_checksum_and_magic_failures_delete_the_part(mdir: Path) -> None:
    bad = spec_for(DATA)
    srv = FileServer(PATH, DATA[:-1] + b"X")
    try:
        with pytest.raises(ModelError) as info:
            download_model(bad, mdir, base_url=srv.base_url, free_space=lambda p: BIG)
        assert info.value.code == "checksum"
        assert not (mdir / (bad.file + ".part")).exists()
    finally:
        srv.close()
    plain = b"NOTGGUF" + b"x" * 1000
    spec = spec_for(plain, "plain.gguf")
    srv = FileServer(f"/{spec.repo}/resolve/{spec.revision}/{spec.file}", plain)
    try:
        with pytest.raises(ModelError) as info:
            download_model(spec, mdir, base_url=srv.base_url, free_space=lambda p: BIG)
        assert info.value.code == "not_gguf"
        assert not (mdir / spec.file).exists() and not (mdir / (spec.file + ".part")).exists()
    finally:
        srv.close()


def test_space_check_happens_first(mdir: Path, server: FileServer) -> None:
    with pytest.raises(ModelError) as info:
        download_model(SPEC, mdir, base_url=server.base_url, free_space=lambda p: len(DATA))
    assert info.value.code == "no_space" and server.requests == []


def test_cancel_keeps_the_part(mdir: Path, server: FileServer) -> None:
    cancel = threading.Event()
    with pytest.raises(ModelError) as info:
        download_model(
            SPEC,
            mdir,
            base_url=server.base_url,
            cancel=cancel,
            progress=lambda a, b: cancel.set(),
            free_space=lambda p: BIG,
        )
    assert info.value.code == "cancelled"
    part = mdir / (SPEC.file + ".part")
    assert part.is_file() and 0 < part.stat().st_size < len(DATA)


def test_https_only_and_http_errors(mdir: Path, server: FileServer) -> None:
    with pytest.raises(ModelError) as info:
        download_model(SPEC, mdir, base_url="http://example.com", free_space=lambda p: BIG)
    assert info.value.code == "network"
    server.fail_status = 404
    with pytest.raises(ModelError) as info:
        download_model(SPEC, mdir, base_url=server.base_url, free_space=lambda p: BIG)
    assert info.value.code == "http"


def test_download_refuses_a_foreign_folder(tmp_path: Path, server: FileServer) -> None:
    with pytest.raises(ModelError) as info:
        download_model(SPEC, tmp_path, base_url=server.base_url, free_space=lambda p: BIG)
    assert info.value.code == "unsafe_location"


def test_remove_only_known_names(mdir: Path, tmp_path: Path) -> None:
    (mdir / SPEC.file).write_bytes(DATA)
    (mdir / (SPEC.file + ".part")).write_bytes(b"12")
    (mdir / "notes.txt").write_text("mine", encoding="utf-8")
    assert model_bytes(mdir, [SPEC]) == len(DATA) + 2
    assert remove_model(mdir, SPEC) == len(DATA) + 2
    assert (mdir / "notes.txt").is_file() and installed_model(mdir, [SPEC]) is None
    with pytest.raises(ModelError):
        remove_model(tmp_path)
