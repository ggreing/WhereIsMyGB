r"""``trash.volume``: the volume pre-flight and Recycle Bin capacity (DESIGN §7.1 step 5).

Every probe is a fake: no volume API, registry value or Recycle Bin is touched."""

from __future__ import annotations

import dataclasses

import pytest

from fixtures.trash import GUID, volume_probe
from storage_advisor.core.models import DriveType, FsType, VolumeInfo
from storage_advisor.platform.recycle import BinSettings
from storage_advisor.trash.model import Reason
from storage_advisor.trash.volume import BinState, VolumeGate, VolumeProbe

MIB = 1024 * 1024
P = r"C:\Users\alice\proj\__pycache__"


def gate(**kw: object) -> VolumeGate:
    probe = volume_probe()
    probe = dataclasses.replace(probe, **kw)  # type: ignore[arg-type]
    return VolumeGate(probe)


def _raise(*_a: object) -> object:
    raise OSError(87, "The parameter is incorrect")


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"volume_path_name": _raise}, Reason.VOLUME_UNKNOWN),
        ({"volume_path_name": lambda p: "C:\\mnt\\vol\\"}, Reason.NOT_DRIVE_ROOT),
        ({"volume_path_name": lambda p: "Z:\\subst-dir\\"}, Reason.NOT_DRIVE_ROOT),
        ({"volume_guid": lambda r: None}, Reason.NO_VOLUME_GUID),
        ({"query_dos_device": lambda d: None}, Reason.VOLUME_UNKNOWN),
        ({"query_dos_device": lambda d: "\\??\\C:\\target"}, Reason.SUBST),
        ({"drive_type": lambda r: DriveType.REMOVABLE}, Reason.NOT_FIXED),
        ({"drive_type": lambda r: DriveType.REMOTE}, Reason.NOT_FIXED),
        ({"volume_info": _raise}, Reason.VOLUME_UNKNOWN),
        (
            {"volume_info": lambda r: VolumeInfo("FAT32", FsType.FAT32, 1, 4096)},
            Reason.UNSUPPORTED_FS,
        ),
        (
            {"volume_info": lambda r: VolumeInfo("exFAT", FsType.EXFAT, 1, 4096)},
            Reason.UNSUPPORTED_FS,
        ),
        ({"no_recycle_files": lambda: True}, Reason.NO_RECYCLE_POLICY),
        ({"bin_settings": lambda g: BinSettings(1024, True)}, Reason.NUKE_ON_DELETE),
        ({"bin_settings": lambda g: BinSettings(None, None)}, Reason.CAPACITY_UNKNOWN),
        ({"size_policy": lambda: 5, "disk_total": _raise}, Reason.CAPACITY_UNKNOWN),
        ({"bin_usage": lambda r: None}, Reason.CAPACITY_UNKNOWN),
    ],
)
def test_refusals(overrides: dict[str, object], reason: Reason) -> None:
    g = gate(**overrides)
    refused = g.admit(P, 1)
    assert refused is not None and refused[0] is reason
    assert g.volumes() == []


def test_healthy_volume_and_cumulative_capacity() -> None:
    g = gate(bin_usage=lambda r: 1000 * MIB)  # 1 GiB bin, 1000 MiB used -> 24 MiB left
    assert g.admit(P, 20 * MIB) is None
    refused = g.admit(P + "2", 5 * MIB)
    assert refused is not None and refused[0] is Reason.BIN_CAPACITY
    assert g.admit(P + "3", 4 * MIB) is None
    (st,) = g.volumes()
    assert (st.root, st.guid, st.capacity, st.used, st.admitted) == (
        "C:\\",
        GUID,
        1024 * MIB,
        1000 * MIB,
        24 * MIB,
    )
    assert st.remaining == 0


def test_policy_percentage_lowers_capacity() -> None:
    g = gate(size_policy=lambda: 1, disk_total=lambda r: 10 * 1024 * MIB)  # 1 % of 10 GiB
    st = g.state(P)
    assert isinstance(st, BinState) and st.capacity == 1024 * MIB * 10 // 100
    g = gate(size_policy=lambda: 50, disk_total=lambda r: 10 * 1024 * MIB)
    st = g.state(P)
    assert isinstance(st, BinState) and st.capacity == 1024 * MIB  # MaxCapacity is lower


def test_path_length_and_caching() -> None:
    calls: list[str] = []

    def guid(root: str) -> str:
        calls.append(root)
        return GUID

    g = gate(volume_guid=guid, volume_path_name=lambda p: "c:\\")
    long_path = "C:\\" + "x" * 257
    refused = g.admit(long_path, 1)
    assert refused == (Reason.PATH_TOO_LONG, "260")
    assert g.admit(P, 1) is None and g.admit(P + "x", 1) is None
    assert calls == ["c:\\"]  # probed once per root
    bad = gate(volume_guid=lambda r: None)
    assert bad.state(P) == (Reason.NO_VOLUME_GUID, "C:\\")
    assert bad.state(P) == (Reason.NO_VOLUME_GUID, "C:\\")  # cached refusal


def test_default_probe_uses_platform_functions() -> None:
    probe = VolumeProbe()
    assert probe.volume_path_name.__module__.endswith("platform.volume")
    assert probe.bin_usage.__module__.endswith("platform.recycle")


def test_disk_total_reads_the_volume(tmp_path: object) -> None:
    from storage_advisor.trash import volume as volume_mod

    assert volume_mod._disk_total(str(tmp_path)) > 0
