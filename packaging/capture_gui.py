r"""Render every GUI screen offscreen to PNG for visual review (developer tool, not shipped).

Usage (from the repository root)::

    set QT_QPA_PLATFORM=offscreen
    set QT_SCALE_FACTOR=2
    set QT_QPA_FONTDIR=C:/Windows/Fonts
    py -3.13 -m uv run python packaging/capture_gui.py build/shots ko light

Safety (this tool must never touch the user's drives, profile or Recycle Bin):

* everything lives under ``build/demo`` (sample tree, ``STADV_HOME``, a fake Recycle Bin
  folder) and is deleted at the end;
* the drive list comes from a fake ``DriveApi`` (``C:`` nearly full, ``D:``, an exFAT
  ``E:``); the real drive enumeration is disabled. The ``C:\`` and ``D:\`` scans are
  path strings written straight into the demo ``scan.db`` and judged by the real rules
  (``tests/fixtures/drive_db.py``): nothing on those drives is listed, opened or stat'ed;
* known folders, ``HKCU\Environment``, sync roots and the Recycle Bin policy are the test
  suite's fakes; the OneDrive variables are removed;
* the only real move is of the sample tree under ``build/demo/work``, through the test
  ``MovingRecycler`` (a rename into ``build/demo/fake-bin``); the Recycle Bin capacity of
  the fabricated drives is a fake.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEMO = REPO / "build" / "demo"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "build" / "shots"
LANG = sys.argv[2] if len(sys.argv) > 2 else "ko"
THEME = sys.argv[3] if len(sys.argv) > 3 else "light"

if DEMO.exists():
    shutil.rmtree(DEMO)
(DEMO / "home").mkdir(parents=True)
(DEMO / "fake-bin").mkdir()
OUT.mkdir(parents=True, exist_ok=True)
os.environ["STADV_HOME"] = str(DEMO / "home")
for _k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
    os.environ.pop(_k, None)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(REPO / "tests"))

OLD = 1_600_000_000  # 2020-09: every sample project counts as idle
KB, MB, GB = 1024, 1024**2, 1024**3
ROOT = DEMO / "work"
PROFILE = r"C:\Users\minjun"


def put(rel: str, size: int = 200, text: str | None = None) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        p.write_text(text, encoding="utf-8")
    else:
        with p.open("wb") as f:
            f.write(b"\x5a" * size)


def blob(folder: str, total: int, n: int) -> None:
    for i in range(n):
        put(f"{folder}/pkg{i:02d}/index.bin", total // n)


# -- the sample tree of the real folder flow (moved through the fake Recycle Bin) --------------
put("web-shop/package.json", text='{"name": "web-shop"}\n')
put("web-shop/package-lock.json", text="{}\n")
put("web-shop/src/app.js", text="console.log('hi')\n")
blob("web-shop/node_modules", 24 * MB, 6)
put("ml-lab/pyproject.toml", text="[project]\nname='ml-lab'\n")
put("ml-lab/uv.lock", text="version = 1\n")
for m in ("train", "data", "model"):
    put(f"ml-lab/src/{m}.py", text="x = 1\n")
    put(f"ml-lab/src/__pycache__/{m}.cpython-313.pyc", 180 * KB)
put("ml-lab/.pytest_cache/CACHEDIR.TAG", text="Signature: 8a477f597d28d172789f06886806bc55\n")
put("ml-lab/.pytest_cache/v/cache/nodeids", 300 * KB)
put("ml-lab/.mypy_cache/3.13/train.data.json", 2 * MB)
put("old-script/main.py", text="print('x')\n")
put("old-script/venv/pyvenv.cfg", text="home = C:\\Python311\n")
blob("old-script/venv/Lib/site-packages", 8 * MB, 4)
put("keys/server.pem", text="-----BEGIN PRIVATE KEY-----\n(sample)\n")
for dirpath, dirnames, filenames in os.walk(ROOT, topdown=False):
    for name in filenames + dirnames:
        os.utime(os.path.join(dirpath, name), (OLD, OLD))  # noqa: PTH118

# -- fakes for every system value (the test suite's, see tests/conftest.py) --------------------
from fixtures.doctor import fake_probes  # noqa: E402
from fixtures.drive_db import write_tree  # noqa: E402
from fixtures.system import fake_known_folders, make_ctx  # noqa: E402
from fixtures.trees import DAY_NS, TreeBuilder  # noqa: E402
from storage_advisor.core.models import (  # noqa: E402
    DriveType,
    FsType,
    Media,
    ScanProgress,
    VolumeInfo,
)
from storage_advisor.platform import drives as platform_drives  # noqa: E402
from storage_advisor.platform import recycle  # noqa: E402
from storage_advisor.rules import context  # noqa: E402

context.known_folders_provider = lambda: fake_known_folders(PROFILE)  # type: ignore[assignment]
context.user_env_provider = lambda name: None  # type: ignore[assignment]
context.sync_roots_provider = list  # type: ignore[assignment]
context.canonical_provider = lambda p: p  # type: ignore[assignment]
context.entry_exists_provider = lambda p: False  # type: ignore[assignment]
recycle.registry_reader = lambda hive, sub, name: None  # type: ignore[assignment]


def _no_real_drive_call(*_a: object) -> object:
    raise AssertionError("capture_gui must not enumerate the real drives")


for _name in ("_sys_logical_drives", "_sys_drive_type", "_sys_volume_info", "_sys_disk_free"):
    setattr(platform_drives, _name, _no_real_drive_call)

INFO = {
    "C": (VolumeInfo("NTFS", FsType.NTFS, 1, 4096, label=""), (int(14.6 * GB), 476 * GB)),
    "D": (
        VolumeInfo("NTFS", FsType.NTFS, 2, 4096, label="게임" if LANG == "ko" else "Games"),
        (212 * GB, 931 * GB),
    ),
    "E": (VolumeInfo("exFAT", FsType.EXFAT, 3, 4096, label="USB"), (30 * GB, 64 * GB)),
}
DRIVE_API = platform_drives.DriveApi(
    logical_drives=lambda: (1 << 2) | (1 << 3) | (1 << 4),
    drive_type=lambda root: DriveType.FIXED,
    volume_info=lambda root: INFO[root[0]][0],
    disk_free=lambda root: INFO[root[0]][1],
    dos_device=lambda drive: "\\Device\\HarddiskVolume3",
    media=lambda root: Media.SSD if root[0] == "C" else Media.HDD,
    system_drive=lambda: "C:",
)

# -- fabricated whole-drive scans (path strings only, judged by the real rules) ----------------
from storage_advisor.rules.loader import load_builtin_rules  # noqa: E402
from storage_advisor.store.schema import SCAN_DB_NAME  # noqa: E402

CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]
U = "Users/minjun"
STALE = 1_793_750_400 * 1_000_000_000 - 200 * DAY_NS


def c_drive() -> TreeBuilder:
    b = TreeBuilder("C:\\")
    b.f("Windows/System32/driverstore.bin", alloc=int(27.9 * GB))
    b.f("Windows/SoftwareDistribution/Download/kb5031.cab", alloc=int(2.1 * GB))
    b.f("Windows.old/Windows/System32/old.bin", alloc=int(21.4 * GB))
    b.f("Program Files/Adobe/Photoshop/ps.bin", alloc=int(6.2 * GB))
    b.f("ProgramData/Package Cache/vs.msi", alloc=int(1.8 * GB))
    b.f("pagefile.sys", alloc=9 * GB)
    b.f("hiberfil.sys", alloc=int(12.7 * GB))
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Downloads", "Documents"):
        b.d(f"{U}/{sub}")
    b.f(f"{U}/AppData/Local/Docker/wsl/disk/docker_data.vhdx", alloc=int(18.2 * GB))
    b.f(
        f"{U}/.cache/huggingface/hub/models--meta-llama--Llama-3.1-8B/blobs/m.safetensors",
        alloc=int(15.1 * GB),
        mtime_ns=STALE,
    )
    web = f"{U}/dev/web-shop"
    b.f(f"{web}/package.json", mtime_ns=STALE)
    b.f(f"{web}/package-lock.json", mtime_ns=STALE)
    b.f(f"{web}/node_modules/react/big.js", alloc=int(4.1 * GB), mtime_ns=STALE)
    for i in range(6):
        b.f(f"{U}/AppData/Local/Temp/setup{i}.tmp", alloc=int(0.62 * GB), mtime_ns=STALE)
    b.f(
        f"{U}/AppData/Local/Google/Chrome/User Data/Default/Cache/Cache_Data/data_1",
        alloc=int(1.6 * GB),
        mtime_ns=STALE,
    )
    b.f(f"{U}/AppData/Roaming/discord/Cache/Cache_Data/data_1", alloc=int(1.2 * GB), mtime_ns=STALE)
    b.f(f"{U}/Downloads/VisualStudioSetup.exe", alloc=int(1.4 * GB), mtime_ns=STALE)
    b.f(f"{U}/Downloads/GameInstaller.msi", alloc=int(1.5 * GB), mtime_ns=STALE)
    b.f(f"{U}/Videos/recording-2026-10-01.mkv", alloc=int(3.4 * GB))
    b.f("Data/old-builds/build.bin", alloc=int(5.3 * GB))
    return b


def d_drive() -> TreeBuilder:
    b = TreeBuilder("D:\\")
    b.f(
        "SteamLibrary/steamapps/common/Cyberpunk 2077/archive/pc/content/basegame.archive",
        alloc=int(70.4 * GB),
    )
    b.f("SteamLibrary/steamapps/common/Baldurs Gate 3/Data/Gustav.pak", alloc=int(48.2 * GB))
    b.f("SteamLibrary/steamapps/libraryfolder.vdf")
    b.f("Epic/Fortnite/.egstore/manifest.manifest")
    b.f("Epic/Fortnite/FortniteGame/pak.ucas", alloc=int(31.5 * GB))
    b.f("Backup/photos-2024.zip", alloc=int(8.8 * GB))
    return b


DB = DEMO / "home"
from storage_advisor.core.appdirs import ensure_dirs, resolve_dirs  # noqa: E402

dirs = ensure_dirs(resolve_dirs())
db_path = dirs.cache / SCAN_DB_NAME
c_scan = write_tree(db_path, c_drive().build(), make_ctx(PROFILE, scan_root="C:\\"), CATALOG)
d_scan = write_tree(db_path, d_drive().build(), make_ctx(PROFILE, scan_root="D:\\"), CATALOG)

# -- the app over the real engine ---------------------------------------------------------------
from PySide6.QtCore import QCoreApplication  # noqa: E402

from storage_advisor.gui import app as gui_app  # noqa: E402
from storage_advisor.gui.backend import Suggestion, SystemBackend  # noqa: E402
from storage_advisor.gui.presenter import ScanRunView, drive_cards, scan_targets  # noqa: E402
from storage_advisor.gui.tasks import InlineRunner  # noqa: E402
from storage_advisor.gui.window import ConfirmDialog, MainWindow  # noqa: E402
from storage_advisor.platform.recycle import StorageSense  # noqa: E402
from storage_advisor.session.explain import Grade  # noqa: E402
from storage_advisor.trash.service import VolumePlan  # noqa: E402
from test_clean_cmd import MovingRecycler, make_runtime  # noqa: E402

rec = MovingRecycler(DEMO / "fake-bin")


class DemoBackend(SystemBackend):
    def suggestions(self) -> list[Suggestion]:
        return [Suggestion("downloads", rf"{PROFILE}\Downloads"), Suggestion("dev", str(ROOT))]

    def capacity(self, items):  # type: ignore[no-untyped-def]
        if all(i.path.startswith(str(ROOT)) for i in items):
            return super().capacity(items)  # the sample tree: the real preview
        drives = sorted({i.path[:3].upper() for i in items})
        size = sum(i.size for i in items)
        return [VolumePlan(d, 47 * GB, 2 * GB, len(items), size) for d in drives]


backend = DemoBackend(
    LANG,
    runtime_factory=lambda: make_runtime(rec),
    storage_sense=lambda: StorageSense(True, 30),
    probes_factory=lambda: fake_probes(user_env=lambda n: None),
    drive_api=DRIVE_API,
)
qapp = gui_app.create_app([])
w = MainWindow(backend, runner=InlineRunner(), opener=lambda p: None, theme=THEME)
w.notify = lambda level, text: print("notify", level, text)  # type: ignore[method-assign]
w.resize(1280, 820)
w.show()
suffix = f"{LANG}-{THEME}"


def shot(widget, name: str) -> None:  # type: ignore[no-untyped-def]
    widget.show()
    for _ in range(8):
        QCoreApplication.processEvents()
    path = OUT / f"{name}-{suffix}.png"
    widget.grab().save(str(path))
    print("saved", path.name)


# 1. drives
w.show_drives()
w.drives.cards["D:\\"].set_checked(True)
shot(w, "01-drives")

# 2. scanning (the page mid-run: C: walking, D: waiting)
view = ScanRunView(
    LANG, scan_targets([c for c in drive_cards(backend.drives(), LANG) if c.scannable])
)
w.scan_view = view
w._set_busy("scan")
w.scanning.start(view)
w._show(w.scanning, "drives")
view.begin(0)
view.update(
    0,
    ScanProgress(
        218_904,
        1_042_317,
        0,
        312 * GB,
        0,
        92.0,
        current=rf"{PROFILE}\AppData\Local\Docker\wsl\disk",
    ),
)
w.scanning.refresh()
shot(w, "02-scanning")
w._set_busy(None)

# 3. results, detail pane on a CHECK item (the Steam game)
w.show_results(backend.load_space([c_scan.scan_uid, d_scan.scan_uid]))
model = w.results_model
if model is None:
    raise SystemExit("no results")
game = next(
    r.key for r in model.rows if r.grade is Grade.CHECK and r.items[0].subcategory == "game"
)
w.results.select_key(game)
shot(w, "03-results")

# 3b. drill-down inside the Windows folder
win_row = next(r.key for r in model.rows if r.items[0].subcategory == "windows")
w.results.select_key(win_row)
uid, path = w.results.detail.view.inside  # type: ignore[union-attr,misc]
w.show_inside(uid, path)
shot(w, "03b-results-inside")

# 4. results filtered to one grade
w.results.bins[0].click()
shot(w, "04-results-safe")
w.results.bins[0].click()

# 5. confirm (the pre-selected items plus one CHECK item picked by hand)
check = next(i for r in model.rows for i in r.items if i.movable and not i.bulk_ok)
model.set_item(check.id, True)
w.results.refresh()
content = model.confirm(backend.capacity(model.selected_pool()), backend.recoverable_days())
dlg = ConfirmDialog(content, w)
dlg.adjustSize()
shot(dlg, "05-confirm")
dlg.deleteLater()

# 6. a real move of the sample tree (folder flow, fake Recycle Bin)
w.scan_folder(str(ROOT))
w.ask_confirm = lambda c: True  # type: ignore[method-assign]
w.results_model.select_safe()  # type: ignore[union-attr]
w.request_move()
shot(w, "06-moved")

# 7. history
w.show_history()
shot(w, "07-history")

# 8. diagnostics
w.show_about()
w.run_diagnostics()
shot(w, "08-diagnostics")

w.close()
QCoreApplication.processEvents()
print("moved", len(rec.calls), "items into", DEMO / "fake-bin")
