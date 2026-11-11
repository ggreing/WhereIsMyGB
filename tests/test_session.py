"""The UI-neutral ``session`` package and the GUI's real backend over it (DESIGN §10.5).

``session.clean`` drives the same ``trash.service`` gates for ``stadv clean`` and the GUI;
``gui.backend.SystemBackend.execute`` is ``stadv clean --select <handles> --execute``
with changed items skipped. Every tree here is a few files under ``tmp_path``; the
runtime is the fake of ``test_clean_cmd`` (the "recycler" renames into ``tmp_path``).
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from fixtures.doctor import fake_probes
from fixtures.trash import item
from storage_advisor.core.appdirs import HOME_ENV, resolve_dirs
from storage_advisor.core.errors import ExitCode, LockBusyError, StadvError
from storage_advisor.core.lock import DataDirLock
from storage_advisor.core.models import ScanRow
from storage_advisor.gui.backend import CleanStatus, SmokeBackend, SystemBackend
from storage_advisor.gui.presenter import ResultsModel
from storage_advisor.platform.drives import DriveApi
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.session import clean as session_clean
from storage_advisor.session.clean import (
    CleanSession,
    CleanSummary,
    Confirmed,
    clean_session,
    exceeds,
    exit_code_for,
    is_big_batch,
    never_confirm,
    total_size,
)
from storage_advisor.session.plan import recoverable_days
from storage_advisor.trash.audit import read_records
from storage_advisor.trash.model import Item, ItemResult, Outcome, Reason
from storage_advisor.trash.service import (
    CleanRefusedError,
    CleanRequest,
    CleanUsageError,
    Excluded,
)
from test_clean_cmd import MovingRecycler, _old, make_runtime, scan

windows = pytest.mark.skipif(sys.platform != "win32", reason="clean is Windows-only")
OK_STATUS = CleanStatus(platform_ok=True, elevated=False)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if sys.platform == "win32" and not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on the C: volume")
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def rec(tmp_path: Path, home: Path) -> MovingRecycler:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    return MovingRecycler(bin_dir)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for name in ("a", "b"):
        pyc = root / name / "__pycache__"
        pyc.mkdir(parents=True)
        (pyc / f"stadv-gui-{name}.pyc").write_bytes(b"x" * 100)
        (root / name / "m.py").write_text("x = 1\n")
        _old(pyc / f"stadv-gui-{name}.pyc", pyc)
    return root


# --- pure helpers -------------------------------------------------------------------------------


def test_exit_codes_and_summary() -> None:
    a = item("C:\\x\\a", fid=1, logical=10, alloc=4096)
    ok = ItemResult(a, Outcome.RECYCLED)
    refused = ItemResult(a, Outcome.REFUSED, Reason.CHANGED)
    assert exit_code_for([]) is ExitCode.OK
    assert exit_code_for([ok]) is ExitCode.OK
    assert exit_code_for([ok, refused]) is ExitCode.PARTIAL
    for bad in (Outcome.PERMANENT, Outcome.TIMEOUT, Outcome.INTERRUPTED):
        assert exit_code_for([ok, ItemResult(a, bad)]) is ExitCode.ERROR
    s = CleanSummary((ok, refused, ItemResult(a, Outcome.ERROR), ItemResult(a, Outcome.TIMEOUT)))
    assert s.recycled == 1 and s.count(Outcome.REFUSED) == 1 and s.errors == 2
    assert s.moved_bytes == 4096 and s.exit_code is ExitCode.ERROR and not s.alarm
    assert CleanSummary((ok,), floor=ExitCode.PARTIAL).exit_code is ExitCode.PARTIAL
    assert CleanSummary((ItemResult(a, Outcome.PERMANENT),)).alarm
    refused_alarm = ItemResult(a, Outcome.REFUSED, Reason.PERMANENT_DELETE)
    assert CleanSummary((refused_alarm,)).alarm
    assert never_confirm(a, None) is False  # type: ignore[arg-type]


def test_limits() -> None:
    items = [item(f"C:\\x\\{i}", fid=i, logical=10, alloc=100) for i in range(3)]
    assert total_size(items) == 300
    assert not exceeds(items, max_items=None, max_bytes=None)
    assert exceeds(items, max_items=2, max_bytes=None)
    assert exceeds(items, max_items=None, max_bytes=299)
    assert not exceeds(items, max_items=3, max_bytes=300)
    assert not is_big_batch(items)
    assert is_big_batch(items, max_items=2) and is_big_batch(items, max_bytes=299)


def test_recoverable_days() -> None:
    assert recoverable_days(lambda: StorageSense(True, 14)) == 14
    assert recoverable_days(lambda: StorageSense(True, 0)) is None

    def broken() -> StorageSense:
        raise OSError("registry")

    assert recoverable_days(broken) is None


def test_plan_before_open_is_an_error(tmp_path: Path) -> None:
    s = CleanSession(
        CleanRequest(),
        data_dir=tmp_path,
        db_path=tmp_path / "scan.db",
        runtime=make_runtime(MovingRecycler(tmp_path)),
        gather=lambda: None,  # type: ignore[arg-type,return-value]
    )
    with pytest.raises(RuntimeError, match="open"):
        _ = s.plan


# --- a real (tiny) run ------------------------------------------------------------------------


@windows
def test_session_open_capacity_execute(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    request = CleanRequest(select=(handles["a"], "zz"))
    with clean_session(request, make_runtime(rec)) as s:
        plan = s.open()
        assert "dev.pycache" in s.rules
        assert s.floor is ExitCode.PARTIAL  # "zz" is not a handle
        items = s.items_for(plan.initial | {999_999})
        assert [i.handle for i in items] == [handles["a"]]
        assert s.capacity(items)[0].fit_items == 1
        seen: list[ItemResult] = []
        summary = s.execute(items, on_result=seen.append)
    assert summary.recycled == 1 and summary.exit_code is ExitCode.PARTIAL
    assert [r.outcome for r in seen] == [Outcome.RECYCLED]
    assert [r["event"] for r in read_records(resolve_dirs().data)] == ["before", "after"]
    with DataDirLock(resolve_dirs().data):  # released after the with block
        pass


@windows
def test_session_holds_the_lock(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    with clean_session(CleanRequest(), make_runtime(rec)), pytest.raises(LockBusyError):
        DataDirLock(resolve_dirs().data).__enter__()


# --- the GUI backend over the session ----------------------------------------------------------


def _backend(rec: MovingRecycler, **kw: object) -> SystemBackend:
    return SystemBackend(
        "en",
        runtime_factory=lambda: make_runtime(rec, **kw),
        storage_sense=lambda: StorageSense(True, 1),
        probes_factory=fake_probes,
        drive_api=_one_drive_api(),
    )


def _one_drive_api() -> DriveApi:
    """A fake ``C:`` only (no real drive is ever listed in tests)."""
    from storage_advisor.core.models import DriveType, FsType, Media, VolumeInfo

    return DriveApi(
        logical_drives=lambda: 1 << 2,
        drive_type=lambda root: DriveType.FIXED,
        volume_info=lambda root: VolumeInfo("NTFS", FsType.NTFS, 1, 4096, label="System"),
        disk_free=lambda root: (10 * 1024**3, 100 * 1024**3),
        dos_device=lambda drive: "\\Device\\HarddiskVolume3",
        media=lambda root: Media.SSD,
        system_drive=lambda: "C:",
    )


def _scanned(backend: SystemBackend, tree: Path) -> ResultsModel:
    outcome = backend.scan(
        str(tree), progress=lambda p: None, cancel=threading.Event(), on_phase=lambda p: None
    )
    data = backend.load_space([outcome.scan.scan_uid])
    return ResultsModel(data, "en", backend.clean_status())


def _confirmed(model: ResultsModel) -> list[Confirmed]:
    return model.confirmed()


@windows
def test_backend_drives_scan_space_execute_history(tree: Path, rec: MovingRecycler) -> None:
    backend = _backend(rec)
    choices = backend.drives()
    assert [c.name for c in choices] == ["System (C:)"] and choices[0].last_scan is None
    progress: list[object] = []
    phases: list[str] = []
    outcome = backend.scan(
        str(tree), progress=progress.append, cancel=threading.Event(), on_phase=phases.append
    )
    assert phases == ["judging"]
    data = backend.load_space([outcome.scan.scan_uid])
    model = ResultsModel(data, "en", backend.clean_status())
    assert model.can_clean and len(model.selected) == 2
    assert all(i.movable and i.bulk_ok and i.pool_item is not None for i in model.selected_items())
    assert backend.recoverable_days() == 1
    assert backend.capacity(model.selected_pool())[0].fit_items == 2
    inside = backend.inside(outcome.scan.scan_uid, str(tree), data.view)
    assert inside is not None and {e.name for e in inside.folders} == {"a", "b"}
    assert backend.inside(outcome.scan.scan_uid, str(tree / "nope"), None) is None
    results: list[ItemResult] = []
    excluded: list[Excluded] = []
    report = backend.execute(model.confirmed(), results.append, excluded.append)
    assert report.error is None and report.summary.recycled == 2 and len(results) == 2
    assert excluded == [] and report.summary.exit_code is ExitCode.OK
    assert not (tree / "a" / "__pycache__").exists()
    hist = backend.history()
    assert [e.outcome for e in hist.entries] == ["recycled", "recycled"]
    assert backend.storage_sense() == StorageSense(True, 1)
    assert not backend.diagnostics().failed


def _age_scan(by_s: int) -> None:
    """Move the recorded times of every scan ``by_s`` seconds into the past."""
    import sqlite3

    from storage_advisor.store.schema import SCAN_DB_NAME

    conn = sqlite3.connect(resolve_dirs().cache / SCAN_DB_NAME)
    try:
        conn.execute(
            "UPDATE scan SET started_at = started_at - ?, finished_at = finished_at - ?",
            (by_s, by_s),
        )
        conn.commit()
    finally:
        conn.close()


@windows
def test_backend_execute_refusals(tree: Path, rec: MovingRecycler) -> None:
    elevated = _backend(rec, elevated=lambda: True)
    model = _scanned(elevated, tree)
    assert elevated.clean_status().elevated and not model.can_clean
    report = elevated.execute(model.confirmed(), lambda r: None, lambda e: None)
    assert isinstance(report.error, CleanRefusedError) and report.error.code == "elevated"
    assert report.summary.results == () and rec.calls == []
    # changed items are skipped, never reconfirmed
    model = _scanned(_backend(rec), tree)
    (tree / "b" / "__pycache__" / "new.pyc").write_bytes(b"y")
    b_item = [
        c
        for c, i in zip(model.confirmed(), model.selected_items(), strict=True)
        if i.path.endswith("b\\__pycache__")
    ]
    report = _backend(rec).execute(b_item, lambda r: None, lambda e: None)
    assert [r.outcome for r in report.summary.results] == [Outcome.SKIPPED]
    assert rec.calls == []


@windows
def test_backend_refuses_a_scan_that_went_stale_after_loading(
    tree: Path, rec: MovingRecycler
) -> None:
    """Results loaded, then the scan passes the 24-hour limit before Move: the scan gate of
    the rebuilt plan refuses the scan (nothing is examined or moved)."""
    model = _scanned(_backend(rec), tree)
    assert model.can_clean
    _age_scan(25 * 3600)
    excluded: list[Excluded] = []
    report = _backend(rec).execute(model.confirmed(), lambda r: None, excluded.append)
    assert report.summary.runs[0].refused == "scan_too_old"
    assert [e.reason for e in excluded] == [Reason.SCAN_TOO_OLD] * 2
    assert report.summary.exit_code is ExitCode.REFUSED
    assert rec.calls == [] and (tree / "a" / "__pycache__").exists()
    stale = ResultsModel(
        _backend(rec).load_space([model.view.drives[0].scan.scan_uid]), "en", OK_STATUS
    )
    assert stale.stale and not stale.can_clean


@windows
def test_backend_refuses_a_replaced_scan_clearly(tree: Path, rec: MovingRecycler) -> None:
    """The confirmed scan was replaced by a rescan: "scan not found" instead of a plan
    built from the latest scan."""
    model = _scanned(_backend(rec), tree)
    _scanned(_backend(rec), tree)  # retention drops the old scan of this root
    report = _backend(rec).execute(model.confirmed(), lambda r: None, lambda e: None)
    assert report.summary.runs[0].refused == "scan_not_found" and rec.calls == []
    gone = _backend(rec).load_space([model.view.drives[0].scan.scan_uid])
    assert [n.code for n in gone.view.notices] == ["scan_not_found"] and gone.view.items == ()


@windows
def test_backend_refuses_items_that_are_not_the_confirmed_ones(
    tree: Path, rec: MovingRecycler
) -> None:
    import dataclasses

    model = _scanned(_backend(rec), tree)
    good, other = model.confirmed()
    # same handle, but the confirmed item had another path (key): refused, not moved
    forged = dataclasses.replace(good, path_key=good.path_key + "-x")
    excluded: list[Excluded] = []
    report = _backend(rec).execute([forged, other], lambda r: None, excluded.append)
    assert [e.reason for e in excluded] == [Reason.NOT_CONFIRMED]
    assert [r.item.handle for r in report.summary.results] == [other.handle]
    assert report.summary.exit_code is ExitCode.PARTIAL
    assert Path(good.path).exists() and len(rec.calls) == 1


@windows
def test_backend_lock_busy_is_raised(tree: Path, rec: MovingRecycler) -> None:
    model = _scanned(_backend(rec), tree)
    with DataDirLock(resolve_dirs().data), pytest.raises(LockBusyError):
        _backend(rec).execute(model.confirmed(), lambda r: None, lambda e: None)


@windows
def test_backend_reports_last_run_when_the_executor_fails(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _scanned(_backend(rec), tree)

    def broken(*_a: object, **_k: object) -> object:
        raise StadvError("the executor cannot start", code="executor_unavailable")

    monkeypatch.setattr(session_clean, "execute", broken)
    excluded: list[Excluded] = []
    report = _backend(rec).execute(model.confirmed(), lambda r: None, excluded.append)
    assert isinstance(report.error, StadvError) and report.error.code == "executor_unavailable"
    assert report.summary.runs and report.summary.results == () and rec.calls == []


def test_backend_status_and_empty_data(home: Path, rec: MovingRecycler) -> None:
    darwin = _backend(rec, platform="darwin")
    assert darwin.clean_status() == type(darwin.clean_status())(False, False)

    def boom() -> bool:
        raise OSError("token")

    assert _backend(rec, elevated=boom).clean_status().elevated

    def unreadable() -> StorageSense:
        raise OSError("registry")

    backend = SystemBackend(
        "en", runtime_factory=lambda: make_runtime(rec), storage_sense=unreadable
    )
    assert backend.storage_sense() is None and backend.recoverable_days() is None
    assert backend.history().entries == []
    smoke = SmokeBackend("en")
    assert smoke.drives() == [] and smoke.suggestions() == []


def test_backend_suggestions_and_sync_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from storage_advisor.gui import backend as gui_backend

    calls: list[object] = []
    monkeypatch.setattr(gui_backend, "suggest_folders", lambda: calls.append(1) or [])
    b = SystemBackend("en")
    assert b.suggestions() == [] and calls == [1]
    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", list)
    monkeypatch.setenv("OneDrive", str(Path.home() / "OneDrive"))
    if sys.platform == "win32":
        assert b.check_location(str(Path.home() / "OneDrive" / "Docs")) == "sync_root"
    assert b.check_location(str(Path.home() / "dev")) is None
    assert b.check_location("\\\\server\\share") == "remote"


def test_cli_never_imports_qt() -> None:
    code = (
        "import sys\n"
        "import storage_advisor.cli.app\n"
        "import storage_advisor.gui.app\n"
        "import storage_advisor.gui.backend\n"
        "import storage_advisor.gui.presenter\n"
        "import storage_advisor.gui.theme\n"
        "import storage_advisor.gui.icons\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in ('PySide6', 'shiboken6')]\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr


class _Pool:
    def __init__(self, items: list[Item]) -> None:
        self._items = items

    def selected_items(self) -> list[Item]:
        return self._items


def _latest() -> ScanRow | None:
    from storage_advisor.store import queries
    from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db

    db = resolve_dirs().cache / SCAN_DB_NAME
    if not db.exists():
        return None
    conn = open_scan_db(db, readonly=True)
    try:
        return queries.latest_scan(conn)
    finally:
        conn.close()


def _loaded(backend: SystemBackend) -> _Pool:
    """The pre-selected pool items of the latest scan, through the space view."""
    latest = _latest()
    assert latest is not None
    model = ResultsModel(backend.load_space([latest.scan_uid]), "en", OK_STATUS)
    return _Pool(model.selected_pool())


def test_gui_main_without_pyside6(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import builtins

    from storage_advisor.gui import app as gui_app

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("PySide6"):
            raise ImportError("No module named 'PySide6'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert gui_app.main([]) == 1
    assert 'pip install "storage-advisor[gui]"' in capsys.readouterr().err


def test_stadv_gui_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from storage_advisor.cli.app import app
    from storage_advisor.gui import app as gui_app

    seen: list[list[str]] = []
    monkeypatch.setattr(gui_app, "main", lambda argv=None: seen.append(list(argv or [])) or 0)
    assert CliRunner().invoke(app, ["gui", "--lang", "ko"]).exit_code == 0
    monkeypatch.setattr(gui_app, "main", lambda argv=None: 1)
    assert CliRunner().invoke(app, ["gui"]).exit_code == 1
    assert seen == [["--lang", "ko"]]


def test_session_module_is_used_by_the_cli() -> None:
    from storage_advisor.cli import clean_cmd

    assert clean_cmd.clean_session is session_clean.clean_session


def test_finding_helpers_and_admin_rows() -> None:
    from fixtures.gui import finding
    from storage_advisor.rules.loader import load_rules
    from storage_advisor.session import plan as session_plan
    from storage_advisor.session.findings import risk_totals

    rows = [
        finding(1, "C:\\a", default_selected=True, bulk_ok=True, reclaim=10),
        finding(2, "C:\\b", action="native_command", selectable=False, reclaim=99),
        finding(3, "C:\\c", source="protected", risk="never", selectable=False, reclaim=5),
    ]
    totals = risk_totals(rows)
    assert totals["safe"] == {
        "count": 1,
        "reclaim_bytes": 10,
        "selectable": 1,
        "default_selected_bytes": 10,
    }
    rules = load_rules(None).by_id
    admin = finding(
        4,
        "C:\\d",
        source="unmatched",
        rule_ids=(),
        risk="review",
        selectable=False,
        block_reason="requires_admin",
    )
    cmds, excluded = session_plan._command_rows([admin], rules, "abcdef0123", "en")
    assert cmds == [] and excluded == []  # admin-only, but not a rule/protected finding


def test_stadv_gui_without_the_gui_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A console exe that does not bundle storage_advisor.gui (or a pip install without the
    extra) says what to do instead of failing with a traceback."""
    import builtins

    from typer.testing import CliRunner

    from storage_advisor.cli.app import app
    from storage_advisor.gui import app as gui_app

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("storage_advisor.gui"):
            raise ImportError("No module named 'storage_advisor.gui'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake_import)
    result = CliRunner().invoke(app, ["gui", "--lang", "en"])
    assert result.exit_code == 1 and 'pip install "storage-advisor[gui]"' in result.output
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    result = CliRunner().invoke(app, ["gui", "--lang", "ko"])
    assert result.exit_code == 1 and "StorageAdvisor.exe" in result.output
    result = CliRunner().invoke(app, ["gui", "--lang", "xx"])
    assert result.exit_code == 1 and "StorageAdvisor.exe" in result.output
    monkeypatch.setattr(builtins, "__import__", real_import)
    assert "Start menu" in gui_app.unavailable_text("en", frozen=True)
    assert "pip install" in gui_app.unavailable_text("en", frozen=False)


def test_console_spec_keeps_qt_out() -> None:
    spec = (Path(__file__).parents[1] / "packaging" / "pyinstaller" / "stadv.spec").read_text(
        encoding="utf-8"
    )
    assert 'GUI_EXCLUDES = ["storage_advisor.gui", "PySide6", "shiboken6"]' in spec
    assert "*GUI_EXCLUDES" in spec
    assert 'not m.startswith("storage_advisor.gui")' in spec


def test_unfinished_and_alarm_helpers() -> None:
    from storage_advisor.session.clean import is_alarm, is_unfinished

    a = item("C:\\x\\a", fid=1)
    timeout_gone = ItemResult(a, Outcome.TIMEOUT, Reason.TIMEOUT, target_present=False)
    assert is_unfinished(timeout_gone) and not is_alarm(timeout_gone)
    unknown = ItemResult(a, Outcome.INTERRUPTED, target_present=None)
    assert is_unfinished(unknown) and not is_alarm(unknown)
    present = ItemResult(a, Outcome.INTERRUPTED, target_present=True)
    assert not is_unfinished(present) and not is_alarm(present)
    perm = ItemResult(a, Outcome.PERMANENT, Reason.PERMANENT_DELETE)
    assert is_alarm(perm) and not is_unfinished(perm)
    s = CleanSummary((timeout_gone, present))
    assert s.unfinished and not s.alarm


@windows
def test_run_scan_honours_a_cancel_during_judging(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancel pressed while the rules run: the scan is aborted (code "cancelled") and
    nothing of it is kept."""
    from storage_advisor.scan import service

    cancel = threading.Event()
    real_judge = service._judge

    def judge_then_cancel(*args: object, **kwargs: object) -> object:
        out = real_judge(*args, **kwargs)  # type: ignore[arg-type]
        cancel.set()
        return out

    monkeypatch.setattr(service, "_judge", judge_then_cancel)
    with pytest.raises(StadvError) as exc:
        service.run_scan(tree, cancel=cancel)
    assert exc.value.code == "cancelled"
    assert _latest() is None


# --- confirmed items (session.clean.CleanSession.open_confirmed) ------------------------------


def _set_scan_uid(old: str, new: str) -> None:
    import sqlite3

    from storage_advisor.store.schema import SCAN_DB_NAME

    conn = sqlite3.connect(resolve_dirs().cache / SCAN_DB_NAME)
    try:
        conn.execute("UPDATE scan SET scan_uid = ? WHERE scan_uid = ?", (new, old))
        conn.commit()
    finally:
        conn.close()


def _second_tree(tmp_path: Path) -> Path:
    root = tmp_path / "other"
    pyc = root / "c" / "__pycache__"
    pyc.mkdir(parents=True)
    (pyc / "stadv-gui-c.pyc").write_bytes(b"z" * 100)
    (root / "c" / "m.py").write_text("x = 1\n")
    _old(pyc / "stadv-gui-c.pyc", pyc)
    return root


@windows
def test_confirmed_runs_only_the_confirmed_items(tree: Path, rec: MovingRecycler) -> None:
    """An extra item in the plan (b: default-selected, and even named by the request's own
    ``select`` and filters) never runs: only the confirmed item a does."""
    scan(tree)
    a, b = _loaded(_backend(rec)).selected_items()
    request = CleanRequest(select=(b.handle,), risks=("review",))
    with clean_session(request, make_runtime(rec)) as s:
        confirmed = s.open_confirmed([Confirmed.of(a), Confirmed.of(a)])  # duplicate: once
        assert [i.handle for i in confirmed.items] == [a.handle]
        assert confirmed.excluded == [] and s.floor is ExitCode.OK
        assert confirmed.plan is s.plan and confirmed.plan.scan.scan_uid == a.scan_uid
        summary = s.execute(confirmed.items)
    assert [r.item.handle for r in summary.results] == [a.handle]
    assert summary.exit_code is ExitCode.OK
    assert not Path(a.path).exists() and Path(b.path).exists()


@windows
def test_confirmed_missing_and_changed_items_are_excluded(tree: Path, rec: MovingRecycler) -> None:
    import dataclasses

    scan(tree)
    a, b = _loaded(_backend(rec)).selected_items()
    missing = Confirmed(a.scan_uid, 999_999, "c:\\nowhere")  # no path to show
    changed = dataclasses.replace(Confirmed.of(b), path_key=b.target.path_key + "-x")
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        confirmed = s.open_confirmed([Confirmed.of(a), missing, changed])
        assert [i.handle for i in confirmed.items] == [a.handle]
        assert [(e.handle, e.path, e.reason) for e in confirmed.excluded] == [
            (f"{a.scan_uid[:6]}:999999", None, Reason.FINDING_NOT_FOUND),
            (b.handle, b.path, Reason.NOT_CONFIRMED),
        ]
        assert confirmed.excluded[1].size == b.size
        assert s.floor is ExitCode.PARTIAL
        summary = s.execute(confirmed.items)
    assert summary.exit_code is ExitCode.PARTIAL and summary.recycled == 1
    assert Path(b.path).exists() and len(rec.calls) == 1


@windows
def test_confirmed_items_the_plan_leaves_out_keep_its_reason(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A confirmed item the plan leaves out (here: its rule's application is running) is
    excluded with the plan's own reason and detail."""
    import dataclasses
    from collections import Counter

    scan(tree)
    a, b = _loaded(_backend(rec)).selected_items()
    real = session_clean.load_rules

    class _Rules:
        def __init__(self, data_dir: Path) -> None:
            rules = real(data_dir).by_id
            rules["dev.pycache"] = dataclasses.replace(
                rules["dev.pycache"], requires_closed=("python.exe",)
            )
            self.by_id = rules

    monkeypatch.setattr(session_clean, "load_rules", _Rules)
    runtime = make_runtime(rec, processes=lambda: Counter({"python.exe": 2}))
    with clean_session(CleanRequest(), runtime) as s:
        confirmed = s.open_confirmed([Confirmed.of(a), Confirmed.of(b)])
    assert confirmed.items == []
    assert [(e.handle, e.reason, e.detail) for e in confirmed.excluded] == [
        (a.handle, Reason.APP_RUNNING, "python.exe x2"),
        (b.handle, Reason.APP_RUNNING, "python.exe x2"),
    ]
    assert rec.calls == []


@windows
def test_confirmed_scan_with_a_shared_prefix_is_planned_exactly(
    tmp_path: Path, tree: Path, rec: MovingRecycler
) -> None:
    """Two scans whose uids share the 6-character handle prefix: the confirmed scan is
    found by its full uid (a prefix lookup finds neither), for either of them."""
    import dataclasses

    scan(tree)
    first = _loaded(_backend(rec)).selected_items()
    scan(_second_tree(tmp_path))
    (second,) = _loaded(_backend(rec)).selected_items()
    twin = first[0].scan_uid[:6] + second.scan_uid[6:]
    assert twin != first[0].scan_uid
    _set_scan_uid(second.scan_uid, twin)
    second = dataclasses.replace(second, scan_uid=twin)
    assert first[0].handle.split(":")[0] == second.handle.split(":")[0]
    for items in (first, [second]):
        with clean_session(CleanRequest(), make_runtime(rec)) as s:
            confirmed = s.open_confirmed([Confirmed.of(i) for i in items])
            assert confirmed.plan.scan.scan_uid == items[0].scan_uid
            assert [i.handle for i in confirmed.items] == [i.handle for i in items]
            assert confirmed.excluded == [] and s.floor is ExitCode.OK
    # stadv clean --select <short handle> keeps its prefix semantics: ambiguous, not found
    with clean_session(CleanRequest(select=(first[0].handle,)), make_runtime(rec)) as s:
        plan = s.open()
    assert [e.reason for e in plan.excluded if e.handle == first[0].handle] == [
        Reason.SCAN_NOT_FOUND
    ]


@windows
def test_confirmed_scan_that_is_gone_never_falls_back(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    old = _loaded(_backend(rec)).selected_items()
    scan(tree)  # retention drops the old scan; the latest scan has the same findings
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        with pytest.raises(CleanRefusedError) as exc:
            s.open_confirmed([Confirmed.of(i) for i in old])
        assert exc.value.code == "scan_not_found"
        assert exc.value.exit_code is ExitCode.REFUSED
        with pytest.raises(CleanUsageError) as usage:
            s.open_confirmed([])
        assert usage.value.code == "not_one_scan"
        mixed = [Confirmed.of(old[0]), Confirmed("f" * 32, 1, "c:\\x")]
        with pytest.raises(CleanUsageError, match="exactly one scan"):
            s.open_confirmed(mixed)
    assert rec.calls == [] and all(Path(i.path).exists() for i in old)


def test_confirmed_handle() -> None:
    a = item("C:\\x\\a", fid=7, scan_uid="0123456789abcdef0123456789abcdef")
    c = Confirmed.of(a)
    assert (c.scan_uid, c.finding_id, c.path_key, c.path) == (
        a.scan_uid,
        7,
        a.target.path_key,
        a.path,
    )
    assert c.handle == a.handle == "012345:7"


@windows
def test_confirmed_floor_ignores_the_request_select(tree: Path, rec: MovingRecycler) -> None:
    """The request's own ``select`` is not part of a confirmed plan: an unusable handle
    there does not make a run of fully usable confirmed items PARTIAL."""
    scan(tree)
    a, _b = _loaded(_backend(rec)).selected_items()
    with clean_session(CleanRequest(select=("zz",)), make_runtime(rec)) as s:
        confirmed = s.open_confirmed([Confirmed.of(a)])
        assert [i.handle for i in confirmed.items] == [a.handle] and confirmed.excluded == []
        assert s.floor is ExitCode.OK
        summary = s.execute(confirmed.items)
        assert summary.exit_code is ExitCode.OK
        s.open()  # the request's own plan again: "zz" is not a handle
        assert s.floor is ExitCode.PARTIAL


@windows
def test_confirmed_exclusions_show_the_confirmed_path(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    a, _b = _loaded(_backend(rec)).selected_items()
    gone = Confirmed(a.scan_uid, 999_999, "c:\\gone\\x", "C:\\gone\\x")
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        confirmed = s.open_confirmed([gone])
    assert [(e.handle, e.path, e.reason) for e in confirmed.excluded] == [
        (gone.handle, "C:\\gone\\x", Reason.FINDING_NOT_FOUND)
    ]


@windows
def test_conflicting_confirmations_are_not_executed(tree: Path, rec: MovingRecycler) -> None:
    """The same finding confirmed twice with different path keys is excluded as
    not_confirmed (whichever came first); exact duplicates are fine."""
    import dataclasses

    scan(tree)
    a, b = _loaded(_backend(rec)).selected_items()
    other_a = dataclasses.replace(Confirmed.of(a), path_key=a.target.path_key + "-x")
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        confirmed = s.open_confirmed([Confirmed.of(a), Confirmed.of(b), other_a, Confirmed.of(b)])
        assert [i.handle for i in confirmed.items] == [b.handle]
        assert [(e.handle, e.path, e.reason, e.detail) for e in confirmed.excluded] == [
            (a.handle, a.path, Reason.NOT_CONFIRMED, "confirmed twice")
        ]
        assert s.floor is ExitCode.PARTIAL
        summary = s.execute(confirmed.items)
    assert [r.item.handle for r in summary.results] == [b.handle]
    assert Path(a.path).exists() and len(rec.calls) == 1
