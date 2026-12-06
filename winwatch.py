"""
Phát hiện cửa sổ ImageSet/Gemini của MỘT hồ sơ bị "Not Responding" (IsHungAppWindow) để bộ điều phối (multi.py) tự đóng và mở lại
luồng đó thay vì chờ vô hạn. Nhận diện cửa sổ theo nhãn hồ sơ trong tiêu đề: làn chính "ImageSet" / "Gemini (nền) - …",
hồ sơ phụ "ImageSet [A2]" / "Gemini (nền) [A2] - …". Chỉ tính cửa sổ của tiến trình python/pythonw (không nhầm cửa sổ Explorer).
"""

import ctypes
import os
from ctypes import wintypes

_u32 = ctypes.windll.user32
_k32 = ctypes.windll.kernel32
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PREFIXES = ("AnyImageSet", "ImageSet", "Gemini (nền)")
_EXES = {"python.exe", "pythonw.exe", "anyimageset.exe", "imageset.exe"}

_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _exe_name(pid: int) -> str:
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        _k32.CloseHandle(h)


def is_lane_window(title: str, tag: str) -> bool:
    """Cửa sổ thuộc hồ sơ có nhãn `tag` (tag="" = hồ sơ chính, KHÔNG tính cửa sổ của hồ sơ phụ)."""
    for prefix in _PREFIXES:
        if title.startswith(prefix):
            rest = title[len(prefix):]
            return rest.startswith(tag) if tag else not rest.startswith(" [")
    return False


def windows_state(tag: str = "") -> tuple:
    """(số cửa sổ của hồ sơ `tag` đang mở, số cửa sổ đang 'not responding')."""
    found = []
    title = ctypes.create_unicode_buffer(256)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _lp):
        if _u32.IsWindowVisible(hwnd):
            _u32.GetWindowTextW(hwnd, title, 256)
            if is_lane_window(title.value, tag):
                pid = wintypes.DWORD()
                _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if _exe_name(pid.value) in _EXES:
                    found.append(hwnd)
        return True

    _u32.EnumWindows(cb, 0)
    return len(found), sum(1 for h in found if _u32.IsHungAppWindow(h))
