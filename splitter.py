"""Tách Asset: gửi 1 ảnh tổng thể + danh sách asset, Gemini trả NHIỀU ảnh trong một câu trả lời. Tải hết, khử watermark,
gom vào thư mục "<tên ảnh>_assets" cùng bản sao ảnh gốc. Không resize ảnh nào."""
import base64
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

import core_gemini as core
from core_gemini import DOWNLOADS, get_output_dir, safe_name

SET_ID = "__split__"
TRIES, WAIT_S = 3, 30
BACKGROUND_NAME = "Nền (đã bỏ asset)"


def parse_assets(text: str) -> list:
    """Mỗi dòng một asset; chỉ có một dòng thì tách theo dấu phẩy/chấm phẩy. Bỏ gạch đầu dòng và số thứ tự."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) == 1:
        lines = re.split(r"[,;]", lines[0])
    out = (re.sub(r"^\s*(?:[-*•+]|\d+[.)])\s*", "", ln).strip(" .,;") for ln in lines)
    return [a for a in out if a]


def build_prompt(assets: list, background: bool) -> str:
    total = len(assets) + bool(background)
    lines = [f"Extract assets from the attached image. Generate exactly {total} separate images in this one reply, "
             "one image per numbered item, in this order:"]
    lines += [f"{i}. ONLY this asset, isolated on a transparent background: {a}" for i, a in enumerate(assets, 1)]
    if background:
        lines.append(f"{total}. The attached image with ALL the assets listed above removed: same framing and aspect ratio, "
                     "fill the uncovered areas naturally, change nothing else. This one is NOT transparent.")
    lines.append("Rules for asset images: exactly one asset per image, never a collage or sprite sheet; show the whole asset "
                 "(redraw any hidden or cut-off parts) with the same art style, colours, proportions and detail as in the "
                 "attached image; REAL transparent background (PNG alpha = 0), no checkerboard pattern, no cast shadow, "
                 "no added text or labels.")
    lines.append("Do not skip or merge any item.")
    return "\n".join(lines)


class SplitJob:
    set_id = SET_ID
    set_name = "Tách Asset"

    def __init__(self, source, assets, background=True):
        self.source = Path(source)
        self.assets = list(assets)
        self.background = bool(background)
        self.obj_id = str(time.time_ns())
        self.name = self.source.stem

    def label(self):
        return f"Tách asset · {self.source.name}"


def _new_folder(source: Path) -> Path:
    """Cạnh ảnh gốc; ảnh dán từ clipboard (nằm trong Temp) thì vào thư mục lưu ảnh của app."""
    temp = Path(tempfile.gettempdir()).resolve()
    base = get_output_dir() / "Tách Asset" if source.resolve().parent == temp else source.parent
    folder, n = base / f"{source.stem}_assets", 2
    while folder.exists():
        folder, n = base / f"{source.stem}_assets_{n}", n + 1
    folder.mkdir(parents=True)
    return folder


def _download(eng, index: int, folder: Path):
    """Trả (đường dẫn, là_bản_gốc). Nút tải không ăn thì lưu bản xem trước lấy qua canvas."""
    stem = f"_part{index + 1:02d}"
    for _ in range(TRIES):
        if eng.cancel_flag.is_set():
            break
        DOWNLOADS.expect(folder, stem + ".png")
        if not eng.driver.click_download(index=index).get("ok"):
            break
        got = DOWNLOADS.wait(timeout=WAIT_S)
        if got and Path(got).stem == stem and Path(got).exists():   # file tải trễ của ảnh trước không được nhận nhầm
            return Path(got), True
        time.sleep(3)
    grab = eng.driver.grab_at(index)
    if not grab.get("ok"):
        return None, False
    path = folder / (stem + ".png")
    path.write_bytes(base64.b64decode(grab["dataUrl"].split(",", 1)[1]))
    return path, False


def _info(path: Path):
    """(tỉ lệ khung, có nền trong suốt thật)"""
    with Image.open(path) as im:
        ratio = im.width / im.height
        if im.mode in ("P", "LA"):
            im = im.convert("RGBA")
        clear = "A" in im.getbands() and im.getchannel("A").getextrema()[0] < 16
    return ratio, clear


def name_files(files: list, assets: list, background: bool, source_ratio: float):
    """files = [(đường dẫn, tỉ lệ, trong_suốt)] theo thứ tự Gemini trả. Trả ([tên mới], khớp_đủ_tên)."""
    bg = None
    if background:
        opaque = [i for i, f in enumerate(files) if not f[2]]
        if opaque and len(opaque) < len(files):
            bg = min(reversed(opaque), key=lambda i: abs(files[i][1] - source_ratio))
        elif len(files) == len(assets) + 1:
            bg = len(files) - 1
    rest = len(files) - (bg is not None)
    matched = rest == len(assets)
    names, used, k = [], {BACKGROUND_NAME.casefold()}, 0
    for i in range(len(files)):
        if i == bg:
            names.append(BACKGROUND_NAME)
            continue
        base = (safe_name(assets[k])[:60].strip(" .") or "asset") if matched else f"asset_{k + 1:02d}"
        k += 1
        name, n = base, 2
        while name.casefold() in used:
            name, n = f"{base} {n}", n + 1
        used.add(name.casefold())
        names.append(name)
    return names, matched


TOAST_PS = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>AnyImageSet</text><text>-</text></binding></visual><audio silent="true"/></toast>')
$x.GetElementsByTagName('text').Item(1).InnerText = $env:ISET_TOAST
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(text: str):
    """Thông báo Windows, không âm thanh."""
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", "-"], stdin=subprocess.PIPE,
                         env={**os.environ, "ISET_TOAST": text}, creationflags=core.NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).communicate(TOAST_PS.encode(), timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def run(eng, job: SplitJob):
    label = job.label()
    prompt = build_prompt(job.assets, job.background)
    expected = len(job.assets) + job.background
    try:
        with Image.open(job.source) as raw:
            source_ratio = raw.width / raw.height
            picture = raw.convert("RGB")
    except (OSError, ValueError):
        eng._report_error(f"{label}: không đọc được ảnh gốc.")
        return

    eng._pace()
    eng.set_progress(f"Đang gửi ảnh: {label}")
    try:
        chat = eng.driver.new_chat()
        if not chat.get("ok"):
            eng.set_status(f"{label}: không mở được chat mới ({chat.get('error')}).")
        res = eng._paste_ref_images([picture])
        if res.get("ok"):
            time.sleep(3)                                     # ảnh gốc to cần thời gian tải lên
            eng.set_progress(f"Gemini đang tách {expected} ảnh…")
            res = eng.driver.ask_images(prompt, expected, timeout=300 + 60 * expected, cancel=eng.cancel_flag.is_set)
    finally:
        eng._last_image_call = time.monotonic()

    if not res.get("ok"):
        text = (res.get("text") or "").strip()
        if eng._requeue_if_quota(job, text):
            return
        if res.get("error") != "CANCELLED":
            eng._report_error(f"{label}: lỗi ({res.get('error')})" + (f" — Gemini trả lời: {text[:300]}" if text else ""),
                              res.get("error"))
        return

    folder = _new_folder(job.source)
    shutil.copy2(job.source, folder / job.source.name)
    got, previews = [], 0
    for i in range(res["count"]):
        eng.set_progress(f"Đang tải ảnh {i + 1}/{res['count']}")
        path, full = _download(eng, i, folder)
        if path:
            got.append(path)
            previews += not full

    files = []
    for path in got:
        try:
            files.append((path, *_info(path)))
        except (OSError, ValueError):
            pass
    names, matched = name_files(files, job.assets, job.background, source_ratio)

    eng.set_progress("Đang khử watermark…")
    opaque, no_wm_lib = 0, False
    for (path, _, clear), name in zip(files, names):
        target = folder / (name + path.suffix)
        if target.exists():                                   # trùng tên ảnh gốc
            target = folder / (name + " (tách)" + path.suffix)
        path.replace(target)
        try:
            core.remove_watermark(target)                     # chức năng này luôn khử, không phụ thuộc cài đặt
        except ImportError:
            no_wm_lib = True
        opaque += name != BACKGROUND_NAME and not clear

    notes = [f"Đã lưu {len(files)}/{expected} ảnh cùng ảnh gốc vào:\n{folder}"]
    if len(files) < expected:
        notes.append(f"Thiếu {expected - len(files)} ảnh — thử tách lại, hoặc chia danh sách asset ngắn hơn.")
    if not matched:
        notes.append("Số ảnh asset không khớp danh sách nên được đặt tên asset_01, asset_02…")
    if opaque:
        notes.append(f"{opaque} ảnh asset không có nền trong suốt thật.")
    if previews:
        notes.append(f"{previews} ảnh chỉ tải được bản xem trước (nhỏ hơn bản gốc).")
    if no_wm_lib:
        notes.append("Chưa khử được watermark vì thiếu thư viện numpy.")
    (folder / "_prompt.txt").write_text(f"{datetime.now().isoformat(timespec='seconds')}\n\n{prompt}\n", encoding="utf-8")
    eng.set_status(f"Tách asset xong: {len(files)}/{expected} ảnh → {folder}")
    eng.set_progress("")
    eng.emit("split_done", "Tách asset xong", "\n\n".join(notes), path=str(folder))
    notify(f"Tách asset xong: {len(files)}/{expected} ảnh ({job.source.name})")
