"""
Lõi Gemini: đường dẫn, bảo mật phiên đăng nhập, bắt sự kiện
tải file của WebView2, dán ảnh tham chiếu qua clipboard, xoá watermark, điều khiển
cửa sổ Gemini bằng Win32.

Không có gì ở đây phụ thuộc giao diện — engine.py và main.py gọi vào.
"""

import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PIL import Image

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------ đường dẫn

def get_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_resource_dir() -> Path:
    """Tài nguyên ĐÓNG KÈM (chỉ đọc) nằm trong sys._MEIPASS khi đóng gói; dữ
    liệu người dùng (output, sets.json, phiên đăng nhập) vẫn cạnh file exe."""
    bundled = getattr(sys, "_MEIPASS", None)
    return Path(bundled) if bundled else get_app_dir()


APP_DIR = get_app_dir()
RESOURCE_DIR = get_resource_dir()

# HỒ SƠ (làn): `main.py --profile b` chạy một ImageSet THỨ HAI song song với ImageSet thường, đăng nhập một tài khoản Gemini KHÁC.
# Mỗi hồ sơ có phiên đăng nhập riêng (.webview_data_<tên>), dữ liệu riêng (profiles/<tên>/sets.json, settings.json, refs/) và tên
# cửa sổ riêng ("ImageSet [B]", "Gemini (nền) [B] - …"). Không có --profile = hành vi cũ, đường dẫn cũ.
PROFILE = ""
if "--profile" in sys.argv:
    _i = sys.argv.index("--profile")
    PROFILE = re.sub(r"[^a-z0-9]", "", (sys.argv[_i + 1] if _i + 1 < len(sys.argv) else "").lower())[:12]
PROFILE_TAG = f" [{PROFILE.upper()}]" if PROFILE else ""
DATA_DIR = APP_DIR / "profiles" / PROFILE if PROFILE else APP_DIR
if PROFILE:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
STORAGE_DIR = APP_DIR / (f".webview_data_{PROFILE}" if PROFILE else ".webview_data")
DEBUG_DUMP_PATH = DATA_DIR / "debug_dump.html"
_output_dir = APP_DIR / "output"


def get_output_dir() -> Path:
    return _output_dir


def set_output_dir(path) -> Path:
    """Đổi thư mục lưu ảnh. Mọi chỗ đều gọi get_output_dir() lúc chạy nên đổi
    ở đây là cả app theo ngay."""
    global _output_dir
    _output_dir = Path(path)
    return _output_dir


def safe_name(text: str) -> str:
    """Bỏ ký tự Windows không cho phép trong tên file/thư mục."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text or "").strip().rstrip(".")
    return name or "unnamed"


# ------------------------------------------------------- bảo mật phiên đăng nhập

# Dịch vụ đồng bộ đám mây: phiên đăng nhập Google mà nằm trong này thì coi như
# đã được tải lên máy chủ của bên thứ ba.
CLOUD_MARKERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud",
                 "yandexdisk", "box sync", "pcloud", "megasync")


def harden_session_store(path: Path) -> str:
    """Khoá .webview_data lại, chỉ chủ máy đọc được (cắt thừa kế quyền, chỉ chừa
    người dùng + SYSTEM + Administrators).

    CHỈ đặt trên thư mục, KHÔNG dùng /T: cờ (OI)(CI) là cờ kế thừa của thư mục;
    ép lên từng file con thì file thành DACL RỖNG và chính app cũng hết đọc nổi
    cookie (đã vấp thật)."""
    if not path.exists():
        return "chưa có thư mục phiên"
    user = os.environ.get("USERNAME") or ""
    if not user:
        return "không xác định được tài khoản Windows"
    try:
        proc = subprocess.run(
            ["icacls", str(path), "/inheritance:r",
             "/grant:r", f"{user}:(OI)(CI)F",
             "/grant:r", "*S-1-5-18:(OI)(CI)F",      # SYSTEM
             "/grant:r", "*S-1-5-32-544:(OI)(CI)F",  # Administrators
             "/Q"],
            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"không khoá được quyền ({exc})"
    if proc.returncode != 0:
        return f"không khoá được quyền ({(proc.stderr or '').strip()[:80]})"
    return "ok"


def purge_legacy_session(path: Path) -> int:
    """Xoá mọi thứ trong .webview_data trừ EBWebView/ (kho WebView2 mã hoá DPAPI).
    Đống còn lại là tàn dư của engine cũ, cookie chữ thường."""
    if not path.exists():
        return 0
    removed = 0
    for entry in path.iterdir():
        if entry.name in ("EBWebView", ".wipe_on_start"):
            continue
        try:
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def cloud_synced_warning(path: Path) -> str:
    low = str(path).lower()
    for marker in CLOUD_MARKERS:
        if marker in low:
            return marker
    return ""


def wipe_session_if_requested() -> bool:
    """Xoá phiên nếu lần chạy trước có đánh dấu 'Xoá phiên đăng nhập'. Phải làm
    trước khi WebView2 mở lại thư mục — đang chạy thì Chromium giữ file."""
    if not (STORAGE_DIR / ".wipe_on_start").exists():
        return False
    try:
        shutil.rmtree(STORAGE_DIR)
    except OSError:
        return False
    return True


def request_session_wipe() -> str:
    """Đánh dấu để lần mở app sau xoá phiên. Trả về '' nếu ok, ngược lại là lỗi."""
    try:
        STORAGE_DIR.mkdir(exist_ok=True)
        (STORAGE_DIR / ".wipe_on_start").write_text("1", encoding="utf-8")
    except OSError as exc:
        return str(exc)
    return ""


def session_summary() -> str:
    return ("Phiên Google lưu trong .webview_data (WebView2 mã hoá cookie bằng DPAPI "
            "gắn với tài khoản Windows của bạn; quyền thư mục đã khoá chỉ mình bạn).")


# ------------------------------------------------------------------ watermark

def _find_watermark_tool() -> Path:
    beside = APP_DIR / "tools" / "GeminiWatermarkToolGif.exe"
    if beside.exists():
        return beside
    return RESOURCE_DIR / "tools" / "GeminiWatermarkToolGif.exe"


WATERMARK_TOOL_GIF = _find_watermark_tool()


def _backup_original(path: Path):
    """Giữ bản gốc (còn watermark) trong <thư mục set>/_original/ trước khi khử."""
    try:
        keep = path.parent / "_original"
        keep.mkdir(exist_ok=True)
        if not (keep / path.name).exists():
            shutil.copy2(path, keep / path.name)
    except OSError:
        pass


def _remove_still(path: Path) -> bool:
    """Ảnh tĩnh: tự dò bố cục sao rồi đảo alpha (wmremove.py). Không thấy sao thì không đụng vào ảnh."""
    import wmremove                      # import muộn: cần numpy
    tools = RESOURCE_DIR / "tools"
    if not (tools / "wm_alpha_96.png").exists():
        tools = APP_DIR / "tools"
    tmp = path.with_name(path.stem + "__nowm" + path.suffix)
    try:
        if wmremove.remove(path, tmp, tools) is None:
            return False
        _backup_original(path)
        os.replace(tmp, path)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def remove_watermark(path: Path) -> bool:
    """Xoá watermark 'Gemini' khỏi ảnh đã lưu, TẠI CHỖ. True = ảnh đã được thay.

    Ảnh tĩnh dùng wmremove.py; GIF vẫn dùng GeminiWatermarkToolGif.exe. Lỗi thiếu numpy được ném ra cho engine báo."""
    if path.suffix.lower() != ".gif":
        try:
            return _remove_still(path)
        except (OSError, ValueError):
            return False
    if not WATERMARK_TOOL_GIF.exists():
        return False
    _backup_original(path)
    tmp = path.with_name(path.stem + "__nowm" + path.suffix)
    try:                                  # ghi ra file tạm: tool KHÔNG ghi output khi không thấy watermark
        for extra in ([], ["--legacy"]):
            proc = subprocess.run(
                [str(WATERMARK_TOOL_GIF), "--no-banner", "--quiet", "--denoise", "soft", *extra, "-i", str(path), "-o", str(tmp)],
                capture_output=True, timeout=180, creationflags=NO_WINDOW)
            if proc.returncode == 0 and tmp.exists():
                os.replace(tmp, path)
                return True
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        tmp.unlink(missing_ok=True)
    return False


# ------------------------------------------------------------------ downloads

class DownloadManager:
    """Bắt sự kiện tải file của WebView2 để tự lưu ảnh full-res do chính Gemini
    xuất ra, thay vì hộp thoại 'Save As' mặc định của pywebview."""

    def __init__(self):
        self.lock = threading.Lock()
        self.attached = False
        self.target_dir = None
        self.target_name = None
        self.result_path = None
        self.done = threading.Event()

    def expect(self, directory: Path, filename: str):
        with self.lock:
            self.target_dir = Path(directory)
            self.target_name = filename
            self.result_path = None
            self.done.clear()

    def wait(self, timeout=30):
        if self.done.wait(timeout):
            with self.lock:
                return self.result_path
        return None

    def attach(self, window, timeout=30):
        """CoreWebView2 được tạo bất đồng bộ nên phải chờ, bám ngay là chưa có gì."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._attach_wv2(window):
                return True
            time.sleep(0.5)
        return False

    def _attach_wv2(self, window):
        """pywebview HARD-CODE một SaveFileDialog trong on_download_starting; phải
        GỠ handler đó ra rồi mới gắn cái của mình. CoreWebView2 CHỈ đụng được từ
        luồng UI của WinForms nên phải đẩy qua Control.Invoke."""
        try:
            from webview.platforms.winforms import BrowserView
            from System import Func, Object

            browser = BrowserView.instances[window.uid].browser
            control = browser.webview

            def bind():
                core = control.CoreWebView2
                if core is None:
                    return ""
                try:
                    core.DownloadStarting -= browser.on_download_starting
                except Exception:
                    pass
                core.DownloadStarting += self._on_download_wv2
                return "ok"

            self.attached = control.Invoke(Func[Object](bind)) == "ok"
            return self.attached
        except Exception:
            return False

    def _on_download_wv2(self, _sender, args):
        try:
            with self.lock:
                directory = self.target_dir or get_output_dir()
                suggested = str(args.ResultFilePath or "")
                # Đuôi lấy theo tên file Gemini gợi ý (.png / .gif); không có thì theo tên đã expect().
                ext = (Path(suggested).suffix
                       or (Path(self.target_name).suffix if self.target_name else "")
                       or ".png")
                name = ((Path(self.target_name).stem + ext) if self.target_name
                        else (Path(suggested).name or "image.png"))
                directory.mkdir(parents=True, exist_ok=True)
                target = directory / name

            args.ResultFilePath = str(target)
            args.Handled = True          # tắt thanh tải mặc định của WebView2
            operation = args.DownloadOperation

            def on_state(_s=None, _e=None):
                if str(operation.State) != "Completed":
                    return
                with self.lock:
                    self.result_path = Path(str(operation.ResultFilePath))
                self.done.set()

            operation.StateChanged += on_state
            on_state()                   # phòng khi file bé, tải xong trước khi gắn
        except Exception:
            self.done.set()


DOWNLOADS = DownloadManager()


# ----------------------------------------------- clipboard (ảnh tham chiếu)

CF_DIB = 8
GMEM_MOVEABLE = 0x0002
VK_CONTROL, VK_V = 0x11, 0x56
KEYEVENTF_KEYUP = 0x0002

# BẪY ctypes: mặc định coi mọi hàm Win32 trả về c_int (32-bit), nhưng
# GlobalAlloc/GlobalLock/SetClipboardData trả HANDLE/con trỏ 64-bit. Không khai
# restype thì handle bị cắt -> NULL/rác, clipboard không bao giờ set được mà
# không có exception nào.
_kernel32 = ctypes.windll.kernel32
_user32 = ctypes.windll.user32
_kernel32.GlobalAlloc.restype = ctypes.c_void_p
_kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalFree.restype = ctypes.c_void_p
_kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
_user32.SetClipboardData.restype = ctypes.c_void_p
_user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]


class clipboard_lock:
    """Khoá LIÊN TIẾN TRÌNH quanh "ghi ảnh lên clipboard → dán vào Gemini": clipboard Windows chỉ có MỘT, nhiều ImageSet (mỗi tài khoản một
    tiến trình) dán song song sẽ đè ảnh của nhau. Mutex có tên; chờ tối đa `timeout` giây rồi cứ chạy (thà có nguy cơ lẫn ảnh còn hơn kẹt)."""
    NAME = "Local\\ImageSet_Clipboard_Paste"

    def __init__(self, timeout: float = 90.0):
        self.timeout, self.h = timeout, None

    def __enter__(self):
        try:
            k = ctypes.windll.kernel32
            k.CreateMutexW.restype = ctypes.c_void_p
            k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            self.h = k.CreateMutexW(None, 0, self.NAME)
            if self.h:
                got = k.WaitForSingleObject(self.h, int(self.timeout * 1000))
                if got not in (0, 0x80):                      # WAIT_OBJECT_0 / WAIT_ABANDONED = đã giữ khoá; còn lại (quá hạn) thì chạy không khoá
                    k.CloseHandle(ctypes.c_void_p(self.h))
                    self.h = None
        except Exception:  # noqa: BLE001 - không dùng được mutex thì chạy như cũ
            self.h = None
        return self

    def __exit__(self, *exc):
        if self.h:
            try:
                k = ctypes.windll.kernel32
                k.ReleaseMutex.argtypes = [ctypes.c_void_p]
                k.ReleaseMutex(self.h)
                k.CloseHandle(ctypes.c_void_p(self.h))
            except Exception:  # noqa: BLE001
                pass
        self.h = None
        return False


def set_clipboard_image(image: Image.Image) -> bool:
    """Ghi đè clipboard Windows bằng ảnh này (CF_DIB). XOÁ nội dung clipboard cũ."""
    output = io.BytesIO()
    image.convert("RGB").save(output, "BMP")
    data = output.getvalue()[14:]      # bỏ 14 byte BITMAPFILEHEADER
    output.close()

    h_global = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h_global:
        return False
    ptr = _kernel32.GlobalLock(h_global)
    if not ptr:
        _kernel32.GlobalFree(h_global)
        return False
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(h_global)

    if not _user32.OpenClipboard(0):
        _kernel32.GlobalFree(h_global)
        return False
    try:
        _user32.EmptyClipboard()
        # Thành công thì HĐH nắm quyền sở hữu h_global — KHÔNG tự GlobalFree nữa.
        if not _user32.SetClipboardData(CF_DIB, h_global):
            _kernel32.GlobalFree(h_global)
            return False
    finally:
        _user32.CloseClipboard()
    return True


def send_ctrl_v() -> bool:
    """Phím THẬT ở tầng OS (đường dự phòng khi không gọi được CDP). Phím OS đi vào CỬA SỔ ĐANG ACTIVE, nên CHỈ bắn khi chính cửa sổ
    Gemini đang là foreground — nếu không thì Ctrl+V rơi vào app khác của người dùng (chat, trình soạn thảo…). Trả False = không bắn."""
    hwnd = gemini_hwnd()
    if not hwnd or int(_user32.GetForegroundWindow() or 0) != int(hwnd):
        return False
    _user32.keybd_event(VK_CONTROL, 0, 0, 0)
    _user32.keybd_event(VK_V, 0, 0, 0)
    _user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
    _user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
    return True


# ------------------------------------------------ cửa sổ Gemini (Win32)

GEMINI_WINDOW_PREFIX = "Gemini ("
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x2
OFFSCREEN_POS = (-12000, -12000)
ONSCREEN_POS = (120, 80)


def find_hwnd(prefix: str):
    """Cửa sổ cấp cao của CHÍNH TIẾN TRÌNH NÀY có tiêu đề bắt đầu bằng `prefix`. Lọc theo tiến trình để hai ImageSet chạy song
    song (hai làn Gemini) không bao giờ ẩn/dán/nâng nhầm cửa sổ của nhau."""
    target = []
    me = os.getpid()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, buf, 256)
        if buf.value.startswith(prefix):
            owner = ctypes.c_ulong(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == me:
                target.append(hwnd)
        return True

    _user32.EnumWindows(callback, 0)
    return target[0] if target else None


def gemini_hwnd():
    return find_hwnd(GEMINI_WINDOW_PREFIX)


WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT, WS_EX_NOACTIVATE = 0x00000020, 0x08000000     # cửa sổ vô hình: chuột xuyên qua, không bao giờ giành active
WS_EX_APPWINDOW = 0x00040000      # WinForms đặt sẵn cờ này -> ép có nút thanh tác vụ, BẤT CHẤP TOOLWINDOW: phải gỡ cả hai
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
STEALTH = False          # chế độ nền (--background): cửa sổ Gemini ẩn khỏi thanh tác vụ/Alt-Tab khi không cần hiện


def _set_taskbar(hwnd, shown: bool):
    """Hiện/ẩn nút trên thanh tác vụ qua WS_EX_TOOLWINDOW (đổi kiểu này phải ẩn rồi hiện lại cửa sổ — hiện KHÔNG giành focus)."""
    style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ghost = WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    want = ((style & ~WS_EX_TOOLWINDOW & ~ghost) | WS_EX_APPWINDOW) if shown else ((style | WS_EX_TOOLWINDOW | ghost) & ~WS_EX_APPWINDOW)
    if want != style:
        visible = bool(_user32.IsWindowVisible(hwnd))
        if visible:
            _user32.ShowWindow(hwnd, SW_HIDE)
        _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, want)
        if visible:
            _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)


def hide_gemini(window):
    """KHÔNG dùng window.hide() và không đẩy ra ngoài màn hình: cả hai làm
    Chromium coi trang là ẩn/occluded rồi treo timer (câu trả lời kẹt ở
    aria-busy). Giữ nguyên vị trí nhưng gắn WS_EX_LAYERED + alpha=0: cửa sổ vẫn
    nằm trong vùng hiển thị mà trong suốt hoàn toàn. Chế độ nền (STEALTH) còn bỏ nút khỏi thanh tác vụ."""
    try:
        hwnd = gemini_hwnd()
        if hwnd:
            style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
            _user32.SetLayeredWindowAttributes(hwnd, 0, 0, LWA_ALPHA)
            if STEALTH:
                _set_taskbar(hwnd, False)
        else:
            window.move(*OFFSCREEN_POS)
    except Exception:
        pass


def stealth_start(timeout: float = 15.0) -> bool:
    """Chế độ nền: cửa sổ Gemini được tạo ẨN (hidden=True). Chờ nó có handle, làm trong suốt + bỏ khỏi thanh tác vụ rồi mới cho
    'hiện' không giành focus (SW_SHOWNOACTIVATE) để trang chạy như cửa sổ thường (không bị Chromium coi là ẩn/treo timer)."""
    global STEALTH
    STEALTH = True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = gemini_hwnd()
        if hwnd:
            style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW)
            _user32.SetLayeredWindowAttributes(hwnd, 0, 0, LWA_ALPHA)
            _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            return True
        time.sleep(0.1)
    return False


def show_gemini(window):
    try:
        hwnd = gemini_hwnd()
        if hwnd:
            style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style & ~WS_EX_LAYERED)
            if STEALTH:
                _set_taskbar(hwnd, True)
        window.show()
        window.move(*ONSCREEN_POS)
    except Exception:
        pass
    time.sleep(0.15)
    raise_gemini_window()


def raise_gemini_window():
    """Đưa cửa sổ Gemini lên trước: nhấc tạm lên TOPMOST rồi hạ xuống — cách chắc
    ăn nhất để vượt lên trên cửa sổ điều khiển."""
    try:
        hwnd = gemini_hwnd()
        if not hwnd:
            return
        HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
        SWP_NOMOVE, SWP_NOSIZE, SW_RESTORE = 0x0002, 0x0001, 9
        flags = SWP_NOMOVE | SWP_NOSIZE
        _user32.ShowWindow(hwnd, SW_RESTORE)
        _user32.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, flags)
        _user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        _user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        _user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def foreground_hwnd():
    """Cửa sổ đang có OS focus (của người dùng) — để trả focus lại đúng chỗ sau khi mượn tạm cửa sổ Gemini."""
    try:
        return int(_user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def restore_foreground(hwnd) -> bool:
    """Trả OS focus về `hwnd` (không kéo cửa sổ nào khác lên trước). False nếu không làm được."""
    try:
        if hwnd and _user32.IsWindow(hwnd):
            return bool(_user32.SetForegroundWindow(hwnd))
    except Exception:
        pass
    return False


def raise_window_by_title(prefix: str):
    """Trả OS focus về cửa sổ điều khiển sau khi mượn tạm để bắn Ctrl+V."""
    try:
        hwnd = find_hwnd(prefix)
        if hwnd:
            _user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
