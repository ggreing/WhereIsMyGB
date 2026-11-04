"""DataDirLock exclusivity within and across processes (DESIGN §5.1)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from storage_advisor.core.errors import LockBusyError, UnsafeLocationError
from storage_advisor.core.lock import LOCK_FILE_NAME, DataDirLock

_CHILD = """
import sys
from pathlib import Path
from storage_advisor.core.lock import DataDirLock
with DataDirLock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.readline()
print("released", flush=True)
"""


def test_lock_creates_file_and_releases(tmp_path: Path) -> None:
    data = tmp_path / "data"
    with DataDirLock(data) as lock:
        assert lock.held
        assert (data / LOCK_FILE_NAME).is_file()
    assert not lock.held
    assert (data / LOCK_FILE_NAME).is_file()  # never deleted
    with DataDirLock(data):
        pass


def test_second_handle_in_same_process_is_refused(tmp_path: Path) -> None:
    with DataDirLock(tmp_path), pytest.raises(LockBusyError) as info:
        DataDirLock(tmp_path).__enter__()
    assert info.value.code == "lock_busy"


def test_release_is_idempotent(tmp_path: Path) -> None:
    lock = DataDirLock(tmp_path)
    lock.__enter__()
    lock.release()
    lock.release()
    with DataDirLock(tmp_path):
        pass


def test_not_reentrant(tmp_path: Path) -> None:
    with DataDirLock(tmp_path) as lock, pytest.raises(RuntimeError):
        lock.__enter__()


def test_lock_is_exclusive_across_processes(tmp_path: Path) -> None:
    child = subprocess.Popen(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", _CHILD, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert child.stdin is not None
    assert child.stdout is not None
    try:
        assert child.stdout.readline().strip() == "locked"
        with pytest.raises(LockBusyError):
            DataDirLock(tmp_path).__enter__()
        child.stdin.write("\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "released"
        assert child.wait(timeout=30) == 0
        with DataDirLock(tmp_path):
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=30)
        child.stdin.close()
        child.stdout.close()


def test_child_blocked_while_parent_holds(tmp_path: Path) -> None:
    with DataDirLock(tmp_path):
        result = subprocess.run(  # noqa: S603 - fixed interpreter and script
            [sys.executable, "-c", _CHILD, str(tmp_path)],
            input="\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    assert result.returncode != 0
    assert "LockBusyError" in result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="UNC paths are Windows-only")
def test_unc_data_dir_refused() -> None:
    with pytest.raises(UnsafeLocationError) as info:
        DataDirLock(Path(r"\\server\share\stadv")).__enter__()
    assert info.value.code == "unc"
