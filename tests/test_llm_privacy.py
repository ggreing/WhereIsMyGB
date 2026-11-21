r"""Masking for non-bundled endpoints (DESIGN §8.7)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from whereismygb.core.appdirs import AppDirs, ensure_dirs
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.llm.backend import endpoint_class_for
from whereismygb.llm.privacy import (
    SECRET_FILE,
    EndpointClass,
    Identity,
    Masker,
    PrivacyLevel,
    SecretKey,
    gather_identity,
    load_or_create_secret,
    needs_masking,
)

SECRET = SecretKey(b"k" * 32, "abc123")
IDENT = Identity(
    users=("alice", "Alice Kim"), orgs=("ACMECORP",), hosts=("ALICE-PC",), profile=r"C:\Users\alice"
)


def masker(level: PrivacyLevel = PrivacyLevel.BALANCED) -> Masker:
    return Masker(SECRET if level is PrivacyLevel.BALANCED else None, IDENT, level)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    return base


def test_masking_by_endpoint_class() -> None:
    assert not needs_masking(EndpointClass.BUNDLED, PrivacyLevel.BALANCED)
    assert needs_masking(EndpointClass.LOOPBACK, PrivacyLevel.BALANCED)
    assert needs_masking(EndpointClass.REMOTE, PrivacyLevel.BALANCED)
    assert not needs_masking(EndpointClass.REMOTE, PrivacyLevel.OFF)


def test_endpoint_class_for_urls() -> None:
    assert endpoint_class_for("http://127.0.0.1:11434") is EndpointClass.LOOPBACK
    assert endpoint_class_for("http://[::1]:1234") is EndpointClass.LOOPBACK
    assert endpoint_class_for("http://localhost:1234") is EndpointClass.LOOPBACK
    assert endpoint_class_for("http://192.168.0.5:11434") is EndpointClass.REMOTE
    assert endpoint_class_for("https://api.openai.com") is EndpointClass.REMOTE
    assert endpoint_class_for("http://127.0.0.2:1") is EndpointClass.LOOPBACK
    # A name that resolves to loopback could resolve elsewhere when the request connects:
    # it is remote, and no lookup happens at all (none before the user's consent).
    looked_up: list[str] = []

    def resolver(host: str) -> list[str]:
        looked_up.append(host)
        return ["127.0.0.2", "::1"]

    assert endpoint_class_for("http://box:1", resolver=resolver) is EndpointClass.REMOTE
    assert endpoint_class_for("http://loopback.example:1") is EndpointClass.REMOTE
    assert looked_up == []


def test_profile_root_identity_keep_list_and_hmac() -> None:
    m = masker()
    out = m.path(r"C:\Users\alice\Documents\ProjectX\node_modules", is_dir=True)
    parts = out.split("\\")
    assert parts[0] == "%USERPROFILE%"
    assert parts[1] == "Documents"
    assert re.fullmatch(r"<D:[0-9a-f]{8}>", parts[2])
    assert parts[3] == "node_modules"
    assert "alice" not in out.casefold() and "projectx" not in out.casefold()


def test_identity_tokens_and_mixed_segments() -> None:
    m = masker()
    assert m.name("alice", is_dir=True) == "<USER>"
    assert m.name("ALICE-PC", is_dir=True) == "<PC>"
    assert m.name("ACMECORP", is_dir=True) == "<ORG>"
    assert m.name("bob@example.com", is_dir=True) == "<EMAIL>"
    # A segment that is more than an identity token is hashed (masking beats keep-list).
    mixed = m.name("alice_cache", is_dir=True)
    assert re.fullmatch(r"<D:[0-9a-f]{8}>", mixed)
    out = m.path(r"D:\Work\ACMECORP\alice\data", is_dir=True)
    assert out.startswith("D:\\") and "<ORG>" in out and "<USER>" in out


def test_shape_tokens_and_files() -> None:
    m = masker()
    assert m.name("{3F2504E0-4F89-11D3-9A0C-0305E82C3301}", is_dir=True) == "<GUID>"
    assert m.name("2024-03-15", is_dir=True) == "<DATE>"
    assert m.name("2023", is_dir=True) == "<YEAR>"
    assert m.name("12345", is_dir=True) == "<NUM>"
    assert m.name("deadbeefcafe0123", is_dir=True) == "<HEX>"
    assert m.name("v1.2.3", is_dir=True) == "<VER>"
    f = m.name("Holiday Video.MKV", is_dir=False)
    assert re.fullmatch(r"<F:[0-9a-f]{10}>\.mkv", f)
    assert m.name("weird.%%%", is_dir=False).count(".") == 0


@pytest.mark.skipif(sys.platform == "linux", reason="name keys are case-sensitive on Linux")
def test_tokens_are_stable_case_insensitive_and_keyed() -> None:
    a = masker().name("Secret Plans", is_dir=True)
    assert masker().name("secret plans", is_dir=True) == a
    other = Masker(SecretKey(b"z" * 32, "zzz"), IDENT, PrivacyLevel.BALANCED)
    assert other.name("Secret Plans", is_dir=True) != a


def test_collisions_grow_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    m = masker()
    digests = {"D:one": "aaaaaaaa1111" + "0" * 52, "D:two": "aaaaaaaa2222" + "0" * 52}
    monkeypatch.setattr(m, "_digest", lambda kind, name: digests[f"{kind}:{name.casefold()}"])
    assert m.name("one", is_dir=True) == "<D:aaaaaaaa>"
    assert m.name("two", is_dir=True) == "<D:aaaaaaaa2222>"
    assert m.name("one", is_dir=True) == "<D:aaaaaaaa>"


def test_off_sends_display_safe_raw_names() -> None:
    m = masker(PrivacyLevel.OFF)
    assert m.key_id is None
    assert m.path("C:\\Users\\alice\\bad\u202ename\x07", is_dir=True) == r"C:\Users\alice\badname"
    assert m.name("x" * 100, is_dir=True) == "x" * 64


def test_unmask_resolves_own_names_only() -> None:
    m = masker()
    path = r"C:\Users\alice\Documents\ProjectX\exports"
    children = [("renders", True), ("final cut.mp4", False)]
    tok_dir = m.name("ProjectX", is_dir=True)
    tok_file = m.name("final cut.mp4", is_dir=False)
    reason = f"Exports of {tok_dir} incl {tok_file} and <D:00000000> by <USER>"
    out = m.unmask(reason, path, children, "en")
    assert "ProjectX" in out and "final cut.mp4" in out and "(folder)" in out
    assert "alice" in out
    assert ".mp4.mp4" not in out
    assert masker(PrivacyLevel.OFF).unmask("as is", path, children, "en") == "as is"


def test_gather_identity_reads_env_only() -> None:
    ident = gather_identity(
        {
            "USERNAME": "alice",
            "USERPROFILE": r"C:\Users\alice.ACME",
            "USERDOMAIN": "ACME",
            "COMPUTERNAME": "PC1",
        },
        node="pc1",
    )
    assert ident.users == ("alice", "alice.ACME")
    assert ident.orgs == ("ACME",)
    assert ident.hosts == ("PC1",)  # "pc1" is the same name


def test_secret_key_created_once_in_owned_dir(data_dir: Path) -> None:
    k1 = load_or_create_secret(data_dir)
    k2 = load_or_create_secret(data_dir)
    assert k1 == k2 and len(k1.key) == 32 and k1.key_id
    assert "key" not in repr(k1).replace("key_id", "")
    doc = json.loads((data_dir / SECRET_FILE).read_text(encoding="utf-8"))
    assert doc["key_id"] == k1.key_id


def test_secret_key_refuses_foreign_dir_and_damaged_file(tmp_path: Path, data_dir: Path) -> None:
    with pytest.raises(UnsafeLocationError):
        load_or_create_secret(tmp_path / "nowhere")
    (data_dir / SECRET_FILE).write_text("{not json", encoding="utf-8")
    with pytest.raises(OSError, match="damaged"):
        load_or_create_secret(data_dir)


def test_balanced_needs_a_secret() -> None:
    with pytest.raises(ValueError, match="secret"):
        Masker(None, IDENT, PrivacyLevel.BALANCED)
