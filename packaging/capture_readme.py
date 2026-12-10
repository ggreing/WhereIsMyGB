r"""Draw the README pictures: the demo GIF and the still screens (developer tool, not shipped).

Usage (from the repository root; Pillow is only needed here, so it is not a dependency)::

    py -3.13 -m uv run --with pillow python packaging/capture_readme.py docs/images en dark

Runs :mod:`capture_gui` first and reuses its window, so the same safety rules hold: an
offscreen window over made-up drives and scans, no real drive, profile, Recycle Bin, AI or
network. The move shown at the end is drawn from made-up results; nothing is moved.

Writes ``demo-<lang>.gif`` and ``<page>-<lang>.png``.
"""

from __future__ import annotations

import sys
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/images")
LANG = sys.argv[2] if len(sys.argv) > 2 else "en"
THEME = sys.argv[3] if len(sys.argv) > 3 else "dark"
sys.argv = [sys.argv[0], "build/readme-shots", LANG, THEME]

import capture_gui as demo  # noqa: E402  (renders every screen once, then we go on)
from PIL import Image  # noqa: E402
from PySide6.QtCore import QCoreApplication, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QWidget  # noqa: E402

from whereismygb.core.models import ScanProgress  # noqa: E402
from whereismygb.gui.backend import MoveReport  # noqa: E402
from whereismygb.gui.presenter import (  # noqa: E402
    ExecutionView,
    ScanRunView,
    drive_cards,
    scan_targets,
)
from whereismygb.gui.window import ConfirmDialog  # noqa: E402
from whereismygb.session.clean import MultiSummary  # noqa: E402
from whereismygb.trash.model import ItemResult, Outcome  # noqa: E402

GB = demo.GB
GIF_WIDTH = 1120
CAPTION = 48  # height of the caption strip above the window, logical px
CAPTIONS = {
    "en": (
        "1  Pick the drives to scan",
        "2  Wait while names and sizes are read",
        "3  See what takes the space, by grade",
        "4  Click an item to see what it is and why",
        "5  Check the list, then confirm",
        "6  Items go to the Recycle Bin, so you can undo it",
    ),
    "ko": (
        "1  검사할 드라이브 고르기",
        "2  이름과 크기를 읽는 동안 기다리기",
        "3  공간을 쓰는 항목을 등급별로 보기",
        "4  항목을 눌러 무엇인지, 왜 그런지 보기",
        "5  목록을 확인하고 옮기기",
        "6  휴지통으로 옮기니 되돌릴 수 있어요",
    ),
}[LANG]

w = demo.w
w.notify = lambda level, text: None  # type: ignore[method-assign]
w.resize(1280, 820)
w.show()
OUT.mkdir(parents=True, exist_ok=True)

frames: list[tuple[QImage, int]] = []
step = 0
mouse = QPoint(900, 560)
overlay: QWidget | None = None


def pump() -> None:
    for _ in range(8):
        QCoreApplication.processEvents()


def draw_mouse(p: QPainter, at: QPoint, pressed: bool) -> None:
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if pressed:
        p.setPen(QPen(QColor("#D4A84B"), 2.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(at, 15, 15)
    arrow = [(0, 0), (0, 19), (4.6, 14.8), (7.8, 21.8), (11, 20.4), (7.9, 13.6), (14, 13.4)]
    p.setPen(QPen(QColor("#111312"), 1.4))
    p.setBrush(QColor("#FFFFFF"))
    p.drawPolygon(QPolygonF([QPointF(at.x() + x, at.y() + y) for x, y in arrow]))


def window_image() -> QPixmap:
    """The window, with the open dialog centred over it (dimmed)."""
    pump()
    pm = w.grab()
    if overlay is not None:
        top = overlay.grab()
        p = QPainter(pm)
        p.fillRect(QRect(0, 0, w.width(), w.height()), QColor(0, 0, 0, 140))
        p.drawPixmap(overlay_origin(), top)
        p.end()
    return pm


def overlay_origin() -> QPoint:
    if overlay is None:
        raise SystemExit("no open dialog")
    return QPoint((w.width() - overlay.width()) // 2, (w.height() - overlay.height()) // 2)


def frame(ms: int, pressed: bool = False) -> None:
    body = window_image()
    ratio = body.devicePixelRatio()
    full = QPixmap(round(w.width() * ratio), round((w.height() + CAPTION) * ratio))
    full.setDevicePixelRatio(ratio)
    full.fill(QColor("#000000"))
    p = QPainter(full)
    font = QFont("Bahnschrift")
    font.setFamilies(["Bahnschrift", "Malgun Gothic"])
    font.setPixelSize(20)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor("#E9ECEA"))
    flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
    p.drawText(QRect(20, 0, w.width() - 40, CAPTION), flags, CAPTIONS[step])
    p.drawPixmap(0, CAPTION, body)
    draw_mouse(p, mouse + QPoint(0, CAPTION), pressed)
    p.end()
    frames.append((full.toImage(), ms))


def centre(widget: QWidget) -> QPoint:
    at = widget.rect().center()
    if overlay is not None and (widget is overlay or overlay.isAncestorOf(widget)):
        return widget.mapTo(overlay, at) + overlay_origin()
    return widget.mapTo(w, at)


def move_to(target: QPoint, steps: int = 6) -> None:
    global mouse
    start = QPoint(mouse)
    for i in range(1, steps + 1):
        t = 1 - (1 - i / steps) ** 3  # ease out
        mouse = start + (target - start) * t
        frame(50)


def click(target: QPoint) -> None:
    move_to(target)
    frame(180, pressed=True)


def still(name: str, crop: QRect | None = None) -> None:
    path = OUT / f"{name}-{LANG}.png"
    pm = window_image()
    if crop is not None:
        ratio = pm.devicePixelRatio()
        pm = pm.copy(QRect(crop.topLeft() * ratio, crop.size() * ratio))
    image = to_pil(pm.toImage())
    image.quantize(256, dither=Image.Dither.NONE).save(path, optimize=True)
    print("saved", path, path.stat().st_size // 1024, "KB")


def to_pil(image: QImage) -> Image.Image:
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    data = bytes(image.constBits())
    size = (image.width(), image.height())
    return Image.frombytes("RGB", size, data, "raw", "RGB", image.bytesPerLine())


# 1. drives
demo.ai.save_settings(demo.AISettings())
w.show_drives()
for c in w.drives.cards.values():
    c.set_checked(False)
pump()
frame(1300)
for root in ("C:\\", "D:\\"):
    card = w.drives.cards[root]
    click(card.mapTo(w, QPoint(card.width() - 34, card.height() // 2)))
    card.set_checked(True)
    frame(450)
still("drives")
click(centre(w.drives.start_button))

# 2. scanning
step = 1
view = ScanRunView(
    LANG, scan_targets([c for c in drive_cards(demo.backend.drives(), LANG) if c.scannable])
)
w.scan_view = view
w._set_busy("scan")
w.scanning.start(view)
w._show(w.scanning, "drives")
PLACES = {
    0: ("Windows\\System32", r"Users\minjun\AppData\Local\Docker", r"Users\minjun\Downloads"),
    1: (r"SteamLibrary\steamapps\common", r"Epic\Fortnite", "Backup"),
}
for i, (root, total) in enumerate((("C:\\", 461 * GB), ("D:\\", 719 * GB))):
    view.begin(i)
    for n in range(1, 7):
        part = n / 6
        view.update(
            i,
            ScanProgress(
                int(218_904 * part),
                int(1_042_317 * part),
                0,
                int(total * part),
                0,
                40.0 * part,
                current=root + PLACES[i][(n - 1) // 2],
            ),
        )
        w.scanning.refresh()
        frame(190)
    view.done(i, "demo")
w.scanning.refresh()
frame(400)
w._set_busy(None)

# 3. results: the overview, then one grade
step = 2
# capture_gui's folder scan replaced the made-up C: scan: write both again
uids = [
    demo.write_tree(
        demo.db_path, tree().build(), demo.make_ctx(demo.PROFILE, scan_root=root), demo.CATALOG
    ).scan_uid
    for root, tree in (("C:\\", demo.c_drive), ("D:\\", demo.d_drive))
]
data = demo.backend.load_space(uids)
w.show_results(data)
w.ai.close_strip()
model = w.results_model
if model is None:
    raise SystemExit("no results")
pump()
frame(2200)
still("results")
safe = w.results.bins[0]
click(centre(safe))
safe.click()
frame(1800)
click(centre(safe))
safe.click()
frame(400)

# 4. one item: what it is, why, and what to do
step = 3
llama = next(r for r in model.rows if any(".cache" in i.path for i in r.items))
index = w.results.list_model.index(w.results.list_model.row_of(llama.key))
w.results.list.scrollTo(index)
pump()
box = w.results.list.visualRect(index)
row_at = w.results.list.viewport().mapTo(w, QPoint(box.left() + 260, box.center().y()))
check_at = w.results.list.viewport().mapTo(w, QPoint(box.left() + 24, box.center().y()))
click(row_at)
w.results.select_key(llama.key)
frame(2600)
click(check_at)
w.results.toggle_row(llama.key)
frame(900)
still("detail")
click(centre(w.results.move_button))

# 5. the confirmation
step = 4
pool = model.selected_pool()
titles, sizes = model.titles(), model.freed_sizes()
dialog = ConfirmDialog(model.confirm(demo.backend.capacity(pool), 30), w)
dialog.adjustSize()
overlay = dialog
frame(2000)
if dialog.acknowledge is not None:
    box = dialog.acknowledge
    click(box.mapTo(dialog, QPoint(10, box.height() // 2)) + overlay_origin())
    box.setChecked(True)
    frame(600)
still("confirm")
click(centre(dialog.move_button))
overlay = None
dialog.hide()

# 6. moving (made-up results) and the result page
step = 5
run = ExecutionView(LANG, total=len(pool), titles=titles, sizes=sizes)
w.execution = run
w.executing.start(run)
w._show(w.executing, None)
frame(300)
for item in pool:
    w.executing.add(run.add(ItemResult(item, Outcome.RECYCLED)))
    frame(170)
w.executing.finish(MoveReport(MultiSummary(())))
frame(3500)
still("moved")

# settings, for the AI section of the README (without the model folder of this PC)
w.show_settings()
pump()
still("settings", QRect(220, 0, 900, 470))
w.close()
pump()

# one palette for the whole GIF: flat colours stay flat and unchanged areas compress away
small: list[Image.Image] = []
for image, _ms in frames:
    pil = to_pil(image)
    small.append(
        pil.resize((GIF_WIDTH, round(pil.height * GIF_WIDTH / pil.width)), Image.Resampling.LANCZOS)
    )
sample = small[:: max(1, len(small) // 24)]
sheet = Image.new("RGB", (GIF_WIDTH, sum(f.height for f in sample)))
y = 0
for f in sample:
    sheet.paste(f, (0, y))
    y += f.height
# small but important colours (logo, grades, gold) get their own area, or they are averaged away
ratio = GIF_WIDTH / w.width()
logo = small[0].crop(tuple(round(v * ratio) for v in (16, CAPTION + 18, 48, CAPTION + 50)))
sheet.paste(logo.resize((600, 600), Image.Resampling.NEAREST), (0, 0))
for n, colour in enumerate(("#D4A84B", "#4CC985", "#F0AE3C", "#FF6B5E")):
    sheet.paste(Image.new("RGB", (120, 600), colour), (600 + 120 * n, 0))
palette = sheet.quantize(256, dither=Image.Dither.NONE)
gif = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in small]
path = OUT / f"demo-{LANG}.gif"
gif[0].save(
    path,
    save_all=True,
    append_images=gif[1:],
    duration=[ms for _, ms in frames],
    loop=0,
    optimize=False,
    disposal=1,
)
print("saved", path, path.stat().st_size // 1024, "KB", len(gif), "frames")
