"""Fake system probes for ``stadv doctor`` tests (no real token, registry or Recycle Bin)."""

from __future__ import annotations

import dataclasses
from typing import Any

from fixtures.trash import volume_probe
from storage_advisor.doctor.checks import DoctorProbes
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.platform.sysinfo import OsInfo

__all__ = ["TEMP", "fake_probes"]

TEMP = r"C:\Users\alice\AppData\Local\Temp"


def fake_probes(**kw: Any) -> DoctorProbes:
    """A healthy Windows 11 x64 machine with a 1 GiB Recycle Bin on C:; override any field."""
    base = DoctorProbes(
        platform="win32",
        os_info=lambda: OsInfo("Windows", "11", "10.0.26200", 26200, "AMD64"),
        frozen=lambda: False,
        elevated=lambda: False,
        long_paths=lambda: True,
        vc_runtime=lambda: "v14.40.33810.00",
        cpu=lambda: {"avx": True, "avx2": True, "avx512f": False},
        volume=volume_probe(used=1024),
        storage_sense=lambda: StorageSense(False, None),
        sync_roots=list,
        user_env=lambda name: TEMP,
    )
    return dataclasses.replace(base, **kw)
