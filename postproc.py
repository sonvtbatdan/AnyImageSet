"""Hậu xử lý ảnh asset cho cổng web: kiểm nền trong suốt thật, tách nền dự phòng (AnyPNG), cắt gọn viền trống.
Không bao giờ đổi kích thước ảnh: chỉ CẮT bỏ viền trong suốt; luôn ghi ra tệp MỚI."""
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from core_gemini import APP_DIR, NO_WINDOW

ANYPNG_DIR = APP_DIR.parent / "AnyPNG"
TRIM_ALPHA = 8          # điểm có alpha ≤ giá trị này coi là trống khi cắt viền


def has_alpha(path) -> bool:
    """Có điểm trong suốt thật (alpha = 0) không."""
    with Image.open(path) as im:
        if im.mode in ("P", "LA"):
            im = im.convert("RGBA")
        return "A" in im.getbands() and im.getchannel("A").getextrema()[0] < 16


def anypng_cutout(src: Path, dst: Path, timeout=240) -> bool:
    """Tách nền bằng AnyPNG (chạy ẩn, dòng lệnh). Không có AnyPNG hoặc lỗi → False."""
    py = ANYPNG_DIR / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        return False
    try:
        subprocess.run([str(py), str(ANYPNG_DIR / "anypng.py"), "--cli", str(src), str(dst), "--no-trim"], cwd=str(ANYPNG_DIR),
                       capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return dst.exists() and has_alpha(dst)


def trim(src: Path, dst: Path) -> bool:
    """Cắt viền trong suốt quanh asset (không resize). Trả True nếu đã cắt; ảnh không có phần trống/không có alpha thì chép nguyên."""
    with Image.open(src) as im:
        im = im.convert("RGBA")
        a = np.asarray(im.getchannel("A"))
        ys, xs = np.nonzero(a > TRIM_ALPHA)
        if not len(ys):
            im.save(dst)
            return False
        box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
        if box == (0, 0, im.width, im.height):
            im.save(dst)
            return False
        im.crop(box).save(dst)
        return True


def make_asset(src: Path, dst: Path):
    """Ảnh asset → PNG nền trong suốt đã cắt gọn. Trả (đường dẫn kết quả, có_nền_trong_suốt_thật, đã_cắt).
    Không có nền trong suốt mà cũng tách không được thì chép nguyên ảnh (đuôi gốc) và báo False."""
    work, ok = src, has_alpha(src)
    if not ok:
        tmp = dst.with_name(dst.stem + ".cut.png")
        if anypng_cutout(src, tmp):
            work, ok = tmp, True
    if not ok:
        out = dst.with_suffix(src.suffix)
        shutil.copy2(src, out)
        return out, False, False
    cut = trim(work, dst)
    if work is not src:
        work.unlink(missing_ok=True)
    return dst, True, cut
