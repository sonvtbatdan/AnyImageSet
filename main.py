"""
ImageSet — tạo BỘ ảnh đồng bộ phong cách bằng gemini.google.com (dùng tài khoản
Google đã đăng nhập, KHÔNG qua API/billing).

Kiến trúc:
  - Cửa sổ 1: trang gemini.google.com thật (WebView2). Đăng nhập xong thì bị làm
    trong suốt (alpha=0), KHÔNG hide() — xem core_gemini.hide_gemini.
  - Cửa sổ 2: giao diện (ui/index.html) nói chuyện với Python qua js_api, không mở
    cổng localhost nào.
"""

import os
import sys

# Bản đóng gói chạy không console: sys.stdout/stderr = None, print() sẽ ném lỗi.
if sys.stdout is None or sys.stderr is None:
    _log = open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "app_debug.log"),
                "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log

# Chromium tự "ngủ đông" trang không hiển thị -> câu trả lời kẹt ở aria-busy. WebView2
# đọc cờ từ biến môi trường RIÊNG (không phải QTWEBENGINE_CHROMIUM_FLAGS).
os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
    os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    + " --disable-backgrounding-occluded-windows"
      " --disable-renderer-backgrounding"
      " --disable-background-timer-throttling").strip()

import ctypes  # noqa: E402

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import base64  # noqa: E402
import collections  # noqa: E402
import json  # noqa: E402
import io  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import webview  # noqa: E402
from PIL import Image, ImageGrab  # noqa: E402

import core_gemini as core  # noqa: E402
import splitter  # noqa: E402
from core_gemini import DOWNLOADS, get_output_dir, safe_name  # noqa: E402
from engine import Engine, MAIN_WINDOW_TITLE, build_image_prompt, build_video_prompt  # noqa: E402
from gemini_driver import GeminiDriver, GEMINI_URL  # noqa: E402
from store import RATIOS, Store, parse_prompt_text  # noqa: E402

webview.settings["ALLOW_DOWNLOADS"] = True

APP_NAME = "AnyImageSet"
APP_VERSION = "2.0"
CONTACT_EMAIL = "sonvt.tzone@gmail.com"
AUTO_ROUNDS = 3                    # tạo nhiều tài khoản: tự chạy tiếp phần còn thiếu tối đa chừng này vòng
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
VIDEO_EXTS = (".mp4", ".webm", ".mov")
GIF_INLINE_MAX = 8 * 1024 * 1024     # GIF nhỏ hơn mức này được gửi nguyên file lên giao diện để xem có chuyển động
VIDEO_INLINE_MAX = 32 * 1024 * 1024  # MP4 nhỏ hơn mức này phát trực tiếp trong lightbox
_VIDEO_FALLBACK_SVG = (
    "data:image/svg+xml;base64,"
    + base64.b64encode(
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180">'
        b'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        b'<stop offset="0%" stop-color="#0c1b33"/><stop offset="100%" stop-color="#1e1b4b"/></linearGradient></defs>'
        b'<rect width="320" height="180" fill="url(#g)"/>'
        b'<circle cx="160" cy="90" r="30" fill="rgba(56,189,248,0.22)" stroke="#7dd3fc" stroke-width="2"/>'
        b'<polygon points="150,75 178,90 150,105" fill="#e0f2fe"/></svg>'
    ).decode("ascii")
)

STARTUP_WARNINGS = []
# `--background` (đi kèm --batch): chạy nền — giao diện ImageSet ẩn hẳn, cửa sổ Gemini trong suốt + không hiện trên thanh tác vụ.
# Cần đăng nhập Gemini thì cửa sổ Gemini TỰ hiện (batch.wait_login) rồi lại ẩn.
BACKGROUND = "--background" in sys.argv

# Chế độ BATCH do chương trình khác điều khiển: `main.py --batch spec.json` — xem batch.py.
BATCH_SPEC_PATH = None
if "--batch" in sys.argv:
    _i = sys.argv.index("--batch")
    BATCH_SPEC_PATH = sys.argv[_i + 1] if _i + 1 < len(sys.argv) else None


class Api:
    """Mọi method public ở đây gọi được từ JS: window.pywebview.api.<tên>(...).
    Trả về dữ liệu JSON thuần. Chạy trên thread riêng nên được phép chặn.

    CẤM đặt thuộc tính CÔNG KHAI (không gạch dưới) giữ đối tượng nặng ở đây (engine, cửa sổ, driver…): lúc trang nạp xong
    pywebview duyệt dir(api) và tự ĐI SÂU đệ quy vào mọi thuộc tính công khai. `api.engine` → driver → window → native →
    WinForms/COM khiến nó đụng hàng nghìn thuộc tính chéo luồng, trì hoãn sự kiện `loaded` và có thể làm cả hai cửa sổ
    "not responding" vĩnh viễn khi máy bận (đã tái hiện: bật mọi lõi CPU rồi mở --batch). Vì vậy mọi thứ nội bộ là `_xxx`."""

    def __init__(self, store, main_window_ref):
        self._store = store
        self._main = main_window_ref      # list 1 phần tử, điền sau khi tạo cửa sổ
        self._engine = None
        self._multi_run = None             # MultiRunner đang chạy (tạo ảnh nhiều tài khoản từ giao diện) hoặc None — tên có gạch dưới: pywebview không đi sâu
        self._checking_credits = False
        self._thumb_cache = collections.OrderedDict()
        self._thumb_lock = threading.Lock()

    # ------------------------------------------------------------ khởi động
    def boot(self):
        st = self._store
        return {
            "app": APP_NAME, "version": APP_VERSION, "contact": CONTACT_EMAIL,
            "ratios": RATIOS, "settings": st.settings,
            "output_dir": str(get_output_dir()),
            "sets": [self._set_summary(s) for s in st.sets],
            "session": core.session_summary(),
        }

    @staticmethod
    def _set_summary(s):
        return {"id": s["id"], "name": s["name"], "count": len(s["objects"]),
                "images": sum(len(o.get("files", [])) for o in s["objects"])}

    def state(self):
        return self._engine.snapshot() if self._engine else {"status": "Đang khởi động…", "events": []}

    # ------------------------------------------------------------------ Set
    def list_sets(self):
        return [self._set_summary(s) for s in self._store.sets]

    def get_set(self, set_id):
        s = self._store.get_set(set_id)
        if not s:
            return None
        out = dict(s)
        ref = self._store.resolve_style_ref(s) if hasattr(self._store, "resolve_style_ref") else s.get("style_ref")
        out["has_ref"] = bool(ref) and Path(ref).exists()
        out["objects"] = [dict(o, files=[f for f in o.get("files", []) if Path(f).exists()])
                          for o in s["objects"]]
        return out

    def create_set(self, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "Tên set không được để trống."}
        if any(s["name"].casefold() == name.casefold() for s in self._store.sets):
            return {"ok": False, "error": "Đã có set trùng tên."}
        s = self._store.create_set(name)
        self._store.set_setting("last_set", s["id"])
        return {"ok": True, "id": s["id"]}

    def update_set(self, set_id, fields):
        if "name" in fields:
            name = (fields["name"] or "").strip()
            if not name:
                return {"ok": False, "error": "Tên set không được để trống."}
            if any(s["name"].casefold() == name.casefold() and s["id"] != set_id
                   for s in self._store.sets):
                return {"ok": False, "error": "Đã có set trùng tên."}
            fields["name"] = name
        return {"ok": self._store.update_set(set_id, **fields)}

    def delete_set(self, set_id):
        return {"ok": self._store.delete_set(set_id)}

    def set_last_set(self, set_id):
        self._store.set_setting("last_set", set_id)

    # --------------------------------------------------------------- Object
    def add_object(self, set_id, name, prompt):
        o = self._store.add_object(set_id, name or "Object", prompt or "")
        return {"ok": bool(o), "id": o["id"] if o else ""}

    def update_object(self, set_id, obj_id, name, prompt):
        return {"ok": self._store.update_object(set_id, obj_id, name, prompt)}

    def delete_objects(self, set_id, obj_ids):
        return {"removed": self._store.delete_objects(set_id, obj_ids)}

    def move_object(self, set_id, obj_id, direction):
        return {"ok": self._store.move_object(set_id, obj_id, direction)}

    # -------------------------------------------------------- import / export
    def pick_prompt_file(self):
        """Mở hộp thoại chọn file, trả về nội dung text (giao diện tự gọi parse_text)."""
        path = self._dialog(webview.FileDialog.OPEN,
                            file_types=("Text (*.txt;*.md;*.csv)", "All files (*.*)"))
        if not path:
            return {"ok": False, "cancel": True}
        try:
            raw = Path(path[0]).read_bytes()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        for enc in ("utf-8-sig", "utf-16", "cp1258", "cp1252"):
            try:
                return {"ok": True, "name": Path(path[0]).name, "text": raw.decode(enc)}
            except (UnicodeDecodeError, UnicodeError):
                continue
        return {"ok": False, "error": "Không đọc được mã hoá của file."}

    def parse_text(self, text):
        return parse_prompt_text(text)

    def import_objects(self, set_id, items, on_duplicate):
        return self._store.import_objects(set_id, items, on_duplicate)

    def existing_names(self, set_id):
        s = self._store.get_set(set_id)
        return [o["name"] for o in s["objects"]] if s else []

    def export_prompts(self, set_id):
        s = self._store.get_set(set_id)
        if not s:
            return {"ok": False}
        path = self._dialog(webview.FileDialog.SAVE, save_filename=f"{safe_name(s['name'])}.txt")
        if not path:
            return {"ok": False, "cancel": True}
        target = path if isinstance(path, str) else path[0]
        try:
            Path(target).write_text(self._store.export_text(set_id), encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(target)}

    # ------------------------------------------------- ảnh style mẫu của set
    def pick_style_ref(self, set_id):
        path = self._dialog(webview.FileDialog.OPEN,
                            file_types=("Ảnh (*.png;*.jpg;*.jpeg;*.webp)", "All files (*.*)"))
        if not path:
            return {"ok": False, "cancel": True}
        err = self._store.set_style_ref(set_id, path[0])
        return {"ok": not err, "error": err}

    def paste_style_ref(self, set_id):
        img = ImageGrab.grabclipboard()
        if not isinstance(img, Image.Image):
            return {"ok": False, "error": "Clipboard không có ảnh."}
        tmp = Path(tempfile.gettempdir()) / f"imageset_ref_{int(time.time())}.png"
        try:
            img.save(tmp)
            err = self._store.set_style_ref(set_id, tmp)
        finally:
            tmp.unlink(missing_ok=True)
        return {"ok": not err, "error": err}

    def use_as_style_ref(self, set_id, path):
        err = self._store.set_style_ref(set_id, path)
        if not err:
            self._store.update_set(set_id, use_ref=True)
        return {"ok": not err, "error": err}

    def clear_style_ref(self, set_id):
        self._store.clear_style_ref(set_id)
        return {"ok": True}

    # ----------------------------------------------------------------- ảnh
    def image_data(self, path, max_edge=320):
        """Data URL ảnh thu nhỏ (JPEG hoặc PNG giữ alpha nếu có nền trong suốt). Có cache LRU theo (path, mtime, cỡ)."""
        try:
            p = Path(path)
            key = (str(p), p.stat().st_mtime_ns, max_edge)
        except OSError:
            return ""
        with self._thumb_lock:
            hit = self._thumb_cache.get(key)
            if hit:
                self._thumb_cache.move_to_end(key)
                return hit
        if p.suffix.lower() in VIDEO_EXTS:
            url = _VIDEO_FALLBACK_SVG
            try:
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-ss", "0.2", "-i", str(p), "-frames:v", "1",
                     "-vf", f"scale='min({max_edge},iw)':-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                    capture_output=True, timeout=8, creationflags=core.NO_WINDOW,
                )
                if proc.returncode == 0 and proc.stdout:
                    url = "data:image/jpeg;base64," + base64.b64encode(proc.stdout).decode("ascii")
            except (OSError, subprocess.SubprocessError):
                pass
            with self._thumb_lock:
                self._thumb_cache[key] = url
                if len(self._thumb_cache) > 400:
                    self._thumb_cache.popitem(last=False)
            return url
        if p.suffix.lower() == ".gif":
            try:
                if p.stat().st_size <= GIF_INLINE_MAX:   # gửi nguyên GIF: thumbnail/lightbox chạy được chuyển động
                    url = "data:image/gif;base64," + base64.b64encode(p.read_bytes()).decode()
                    with self._thumb_lock:
                        self._thumb_cache[key] = url
                        if len(self._thumb_cache) > 400:
                            self._thumb_cache.popitem(last=False)
                    return url
            except OSError:
                return ""
        try:
            img = Image.open(p)
            img.load()
            has_alpha = False
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                has_alpha = rgba.getchannel("A").getextrema()[0] < 255
                img = rgba if has_alpha else rgba.convert("RGB")
            else:
                img = img.convert("RGB")
            img.thumbnail((max_edge, max_edge))
            buf = io.BytesIO()
            if has_alpha:
                img.save(buf, "PNG", optimize=True)
                mime = "image/png"
            else:
                img.save(buf, "JPEG", quality=85 if max_edge > 600 else 80)
                mime = "image/jpeg"
        except (OSError, ValueError):
            return ""
        url = f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode()
        with self._thumb_lock:
            self._thumb_cache[key] = url
            if len(self._thumb_cache) > 400:
                self._thumb_cache.popitem(last=False)
        return url

    def video_data(self, path):
        """Data URL cho video .mp4 (nếu <= VIDEO_INLINE_MAX) để phát trực tiếp trong lightbox."""
        try:
            p = Path(path)
            if p.suffix.lower() not in VIDEO_EXTS or not p.is_file():
                return ""
            if p.stat().st_size > VIDEO_INLINE_MAX:
                return ""
            mime = "video/webm" if p.suffix.lower() == ".webm" else "video/mp4"
            return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")
        except OSError:
            return ""

    def image_info(self, path):
        try:
            p = Path(path)
            if p.suffix.lower() in VIDEO_EXTS:
                return {"kind": "video", "w": 0, "h": 0, "kb": p.stat().st_size // 1024, "name": p.name}
            with Image.open(p) as im:
                w, h = im.size
            return {"kind": "image", "w": w, "h": h, "kb": p.stat().st_size // 1024, "name": p.name}
        except (OSError, ValueError):
            return {}

    def ref_data(self, set_id):
        s = self._store.get_set(set_id)
        if not s:
            return ""
        ref = self._store.resolve_style_ref(s) if hasattr(self._store, "resolve_style_ref") else s.get("style_ref")
        return self.image_data(ref, 480) if ref else ""

    def open_file(self, path):
        try:
            os.startfile(path)
        except OSError:
            pass

    def open_folder(self, path=""):
        try:
            if path and Path(path).exists():
                subprocess.Popen(["explorer", "/select,", str(Path(path))])
            else:
                folder = Path(path) if path else get_output_dir()
                folder.mkdir(parents=True, exist_ok=True)
                os.startfile(folder)
        except OSError:
            pass

    def open_set_folder(self, set_id):
        s = self._store.get_set(set_id)
        if s:
            folder = get_output_dir() / safe_name(s["name"])
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)

    def copy_image(self, path):
        if Path(path).suffix.lower() in (".gif", *VIDEO_EXTS):
            # Clipboard dạng ảnh (bitmap) chỉ giữ khung đầu: copy GIF/MP4 dưới dạng FILE để dán vào chat/Explorer vẫn giữ nguyên file.
            try:
                proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                       "Set-Clipboard -LiteralPath $env:ISET_COPY_PATH"],
                                      env={**os.environ, "ISET_COPY_PATH": str(Path(path))},
                                      capture_output=True, timeout=20, creationflags=core.NO_WINDOW)
                return {"ok": proc.returncode == 0}
            except (OSError, subprocess.SubprocessError):
                return {"ok": False}
        try:
            img = Image.open(path)
            img.load()
        except (OSError, ValueError):
            return {"ok": False}
        return {"ok": core.set_clipboard_image(img)}

    def delete_image(self, set_id, obj_id, path):
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        self._store.remove_file(set_id, obj_id, path)
        if self._engine:
            self._engine.rev += 1
        return {"ok": True}

    # ------------------------------------------------------------ tách asset
    def pick_split_source(self):
        path = self._dialog(webview.FileDialog.OPEN,
                            file_types=("Ảnh (*.png;*.jpg;*.jpeg;*.webp)", "All files (*.*)"))
        if not path:
            return {"ok": False, "cancel": True}
        return self._split_source(path[0])

    def paste_split_source(self):
        clip = ImageGrab.grabclipboard()
        if isinstance(clip, list):               # copy FILE trong Explorer
            return self._split_source(clip[0]) if clip else {"ok": False, "error": "Clipboard không có ảnh."}
        if not isinstance(clip, Image.Image):
            return {"ok": False, "error": "Clipboard không có ảnh."}
        path = Path(tempfile.gettempdir()) / f"anh_dan_{time.strftime('%Y%m%d_%H%M%S')}.png"
        clip.save(path)
        return self._split_source(path)

    def _split_source(self, path):
        info = self.image_info(path)
        if not info:
            return {"ok": False, "error": "Không đọc được ảnh."}
        return {"ok": True, "path": str(path), "thumb": self.image_data(path, 480), **info}

    def split_assets(self, path, text, background=True):
        if not self._engine:
            return {"ok": False, "error": "Engine chưa sẵn sàng."}
        if self._multi_run is not None:
            return {"ok": False, "error": "Đang tạo ảnh nhiều tài khoản — bấm Dừng hoặc chờ xong."}
        if not path or not Path(path).is_file():
            return {"ok": False, "error": "Chọn ảnh tổng thể trước."}
        assets = splitter.parse_assets(text)
        if not assets:
            return {"ok": False, "error": "Liệt kê ít nhất 1 asset cần tách."}
        self._engine.enqueue_split(path, assets, background)
        return {"ok": True, "count": len(assets)}

    # -------------------------------------------------------------- tạo ảnh
    def preview_prompt(self, set_id, obj_id):
        s = self._store.get_set(set_id)
        o = self._store.get_object(set_id, obj_id)
        if not s or not o:
            return ""
        if s.get("format") == "video":
            return build_video_prompt(s, o["prompt"])
        return build_image_prompt(s, o["prompt"], bool(s.get("use_ref") and s.get("style_ref")))

    def generate(self, set_id, obj_ids):
        if not self._engine:
            return {"ok": False, "error": "Engine chưa sẵn sàng."}
        if self._multi_run is not None:
            return {"ok": False, "error": "Đang tạo ảnh nhiều tài khoản — bấm Dừng hoặc chờ xong."}
        import accounts
        accts = accounts.enabled()
        need = accounts.required_tier(self._store.get_set(set_id) or {})
        if need != "free":
            ok = accounts.eligible(accts, need)
            if not ok:
                return {"ok": False, "error": f"Set này cần tài khoản hạng {need.upper()} trở lên. Chỉnh hạng/bật tài khoản trong Cài đặt."}
            if [a["id"] for a in ok] != [accounts.MAIN_ID] and (len(obj_ids) >= 2 or accounts.MAIN_ID not in [a["id"] for a in ok]):
                return self._generate_multi(set_id, obj_ids, ok)
        elif len(accts) >= 2 and len(obj_ids) >= 2:
            return self._generate_multi(set_id, obj_ids, accts)
        err = self._engine.enqueue(set_id, obj_ids)
        return {"ok": not err, "error": err}

    def stop(self):
        if self._multi_run is not None:
            self._multi_run.cancel()
        if self._engine:
            self._engine.stop()

    # --------------------------------------------- tạo ảnh NHIỀU TÀI KHOẢN (mỗi tài khoản một luồng; xem multi.py)
    def _generate_multi(self, set_id, obj_ids, accts):
        import multi
        eng, store = self._engine, self._store
        s = store.get_set(set_id)
        if not s:
            return {"ok": False, "error": "Chưa chọn set."}
        objs = [o for o in s["objects"] if o["id"] in set(obj_ids)]
        if not objs:
            return {"ok": False, "error": "Tick ít nhất 1 object."}
        empty = [o["name"] for o in objs if not o["prompt"].strip()]
        if empty:
            return {"ok": False, "error": "Object chưa có prompt: " + ", ".join(empty[:5])}
        ref_path = store.resolve_style_ref(s) if hasattr(store, "resolve_style_ref") else s.get("style_ref")
        ref = ref_path if (s.get("use_ref") and ref_path and Path(ref_path).exists()) else ""
        names = [o["name"].strip() for o in objs]
        by_name = {o["name"].strip(): o["id"] for o in objs}
        status = core.DATA_DIR / ".multi" / f"{set_id}.status.json"
        fmt = s.get("format") or "image"
        want_ext = ".mp4" if fmt == "video" else (".gif" if fmt == "gif" else None)
        base = {"set_name": s["name"], "style": s.get("style", ""), "ratio": s.get("ratio", "16:9"), "format": fmt,
                "video_model": s.get("video_model") or "veo",
                "prefix": s.get("prefix", ""),
                "transparent": bool(s.get("transparent")), "tier": s.get("need", "free"),
                "suffix": s.get("suffix", ""), "style_ref": ref, "status_path": str(status), "output_dir": str(get_output_dir()),
                "accounts": [a["id"] for a in accts]}
        prompts = {o["name"].strip(): o["prompt"] for o in objs}
        total = len(names)
        eng.multi = {"set_id": set_id, "waiting": [[set_id, i] for i in by_name.values()], "log": [], "lanes": [], "pct": 0.0}
        unit = "clip" if fmt == "video" else "ảnh"
        eng.set_status(f"Tạo {unit} bằng {len(accts)} tài khoản song song…")

        def run_round(todo, round_no):
            spec = dict(base, objects=[{"name": n, "prompt": prompts[n]} for n in todo])
            runner = multi.MultiRunner(spec, accts, on_update=lambda d: self._multi_update(set_id, by_name, names, d, round_no, want_ext=want_ext))

            def spawn(lane, spec_path):
                if lane.id == "main":            # tài khoản chính = chính cửa sổ Gemini của giao diện này: chạy ngay trong Engine hiện có
                    shard = json.loads(Path(spec_path).read_text(encoding="utf-8"))
                    return multi.LocalProc(eng, store, set_id, shard["queue_dir"], shard["lane_id"], shard["status_path"], fmt=fmt)
                return runner._spawn_real(lane, spec_path)
            runner.spawn = spawn
            self._multi_run = runner
            return runner, runner.run()

        def missing_names():
            cur = store.get_set(set_id) or {"objects": []}
            have = {o["name"].strip() for o in cur["objects"]
                    if any(Path(f).is_file() and (want_ext is None or Path(f).suffix.lower() == want_ext) for f in o.get("files", []))}
            return [n for n in names if n not in have]

        def work():
            code, rounds, runner = 1, 0, None
            todo = list(names)
            try:
                while True:
                    rounds += 1
                    before = len(missing_names())
                    runner, code = run_round(todo, rounds)
                    todo = missing_names()
                    # Tự tiếp tục phần còn thiếu (tối đa AUTO_ROUNDS vòng, dừng khi vòng vừa rồi không tạo thêm được ảnh nào / hết hạn mức / bị dừng)
                    if runner.cancelled or code == 3 or not todo or rounds >= AUTO_ROUNDS or len(todo) >= before:
                        break
                    runner.log(f"Còn thiếu {len(todo)} ảnh — tự tạo tiếp (vòng {rounds + 1}/{AUTO_ROUNDS}).")
                    eng.set_status(f"Còn thiếu {len(todo)} ảnh — tự tạo tiếp (vòng {rounds + 1}/{AUTO_ROUNDS})…")
            finally:
                left = missing_names()
                n = total - len(left)
                data = multi.read_status(status) or {}
                if not left:
                    eng.emit("toast", f"Đã tạo đủ {n}/{total} ảnh", f"bằng {len(accts)} tài khoản song song")
                elif code == 3:
                    eng.emit("warn", "Hết hạn mức ở mọi tài khoản", (data.get("message") or "")[:600])
                elif runner is not None and runner.cancelled:
                    eng.emit("toast", "Đã dừng", f"đã có {n}/{total} ảnh")
                else:
                    eng.emit("warn", f"Còn thiếu {len(left)} ảnh", (data.get("message") or "")[:600])
                eng.set_status(f"Xong lượt nhiều tài khoản: {n}/{total} ảnh." + (f" Chi tiết: {status.with_suffix('.log')}" if left else ""))
                eng.set_progress("")
                eng.rev += 1
                self._multi_run = None             # dọn trạng thái SAU CÙNG (sau khi đã phát thông báo): giao diện thấy 'hết bận' đồng thời với thông báo
                eng.multi = None
        threading.Thread(target=work, daemon=True, name="multi-run").start()
        return {"ok": True, "error": ""}

    def _multi_update(self, set_id, by_name, names, data, round_no=1, want_ext=None):
        """Mỗi ~1s từ MultiRunner: nạp ảnh/clip mới vào Set của giao diện, cập nhật thanh trạng thái + danh sách 'đang chờ'."""
        eng, store = self._engine, self._store
        added = False
        s = store.get_set(set_id)
        have = {o["name"].strip(): o for o in (s or {"objects": []})["objects"]}
        for name, path in (data.get("files") or {}).items():
            o = have.get(name.strip())
            if o and str(path) not in o.get("files", []):
                store.add_file(set_id, o["id"], path)
                added = True
        if added:
            eng.rev += 1
        if eng.multi is not None:
            eng.multi["waiting"] = [[set_id, by_name[n]] for n in data.get("missing", []) if n in by_name]
        tot = max(1, len(names))
        now = {o["name"].strip(): o for o in (store.get_set(set_id) or {"objects": []})["objects"]}
        done_all = sum(1 for n in names if n in now and any(
            Path(f).is_file() and (want_ext is None or Path(f).suffix.lower() == want_ext) for f in now[n].get("files", [])))
        if eng.multi is not None:
            eng.multi["log"] = data.get("log", [])
            eng.multi["lanes"] = data.get("lanes", [])
            eng.multi["pct"] = round(100.0 * done_all / tot, 1)
        unit = "clip" if want_ext == ".mp4" else "ảnh"
        eng.set_progress(f"{done_all}/{tot} {unit} · {len(data.get('lanes', []))} luồng" + (f" · vòng {round_no}" if round_no > 1 else ""))
        eng.set_status(data.get("message", ""))

    # ----------------------------------------------------- tài khoản Gemini (nhiều luồng)
    def accounts_list(self):
        import accounts
        return {"accounts": accounts.summary(), "enabled": len(accounts.enabled())}

    def account_add(self, label="", email=""):
        import accounts
        accounts.add(label, email)
        return self.accounts_list()

    def account_update(self, acc_id, fields):
        import accounts
        try:
            accounts.update(acc_id, **{k: v for k, v in (fields or {}).items() if k in ("label", "email", "enabled", "tier")})
        except KeyError:
            return {"error": "Không thấy tài khoản này."}
        return self.accounts_list()

    def account_remove(self, acc_id):
        import accounts
        if self._multi_run is not None:
            return {"error": "Đang tạo ảnh nhiều tài khoản — dừng rồi hãy xoá tài khoản."}
        try:
            accounts.remove(acc_id)
        except ValueError as exc:
            return {"error": str(exc)}
        return self.accounts_list()

    def account_login(self, acc_id):
        """Tài khoản chính = cửa sổ Gemini của chính giao diện này (hiện lên); tài khoản khác = mở cửa sổ đăng nhập riêng (--login)."""
        import accounts
        import multi
        if not accounts.get(acc_id):
            return {"error": "Không thấy tài khoản này."}
        if acc_id == accounts.MAIN_ID:
            if self._engine:
                self._engine.show_gemini()
            return {"ok": True, "how": "main"}
        subprocess.Popen(multi.login_command(acc_id), cwd=str(core.APP_DIR), close_fds=True)
        return {"ok": True, "how": "window"}

    def accounts_check_flow_credits(self, acc_ids=None):
        """Kiểm tra ngầm số dư tín dụng Google Flow cho các tài khoản (mỗi hồ sơ phụ chạy tiến trình ẩn riêng)."""
        import concurrent.futures
        import accounts
        import multi

        if self._checking_credits:
            return {"ok": False, "error": "Đang kiểm tra tín dụng Flow rồi — vui lòng chờ xong."}
        if self._multi_run is not None or (self._engine and self._engine.busy):
            return {"ok": False, "error": "Đang tạo ảnh/clip — chờ xong rồi hãy kiểm tra credit Flow."}

        targets = [a for a in accounts.load() if (not acc_ids or a["id"] in acc_ids) and accounts.storage_dir(a["id"]).is_dir()]
        if not targets:
            return {"ok": False, "error": "Chưa có tài khoản nào có phiên đăng nhập."}

        self._checking_credits = True

        def probe_sub(aid):
            try:
                subprocess.run(
                    multi.flow_credits_command(aid),
                    cwd=str(core.APP_DIR),
                    capture_output=True,
                    timeout=50,
                    creationflags=core.NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                pass

        def work():
            try:
                others = [a["id"] for a in targets if a["id"] != accounts.MAIN_ID]
                has_main = any(a["id"] == accounts.MAIN_ID for a in targets)
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                    futs = [ex.submit(probe_sub, aid) for aid in others]
                    if has_main and self._engine:
                        try:
                            self._engine.check_flow_credits()
                        except Exception:  # noqa: BLE001
                            pass
                    for fut in futs:
                        fut.result()
                if self._engine:
                    self._engine.emit("toast", "Đã kiểm tra tín dụng Flow", f"Đã cập nhật {len(targets)} tài khoản.")
            finally:
                self._checking_credits = False

        threading.Thread(target=work, daemon=True, name="flow-credits").start()
        return {"ok": True, "count": len(targets)}

    def resume(self):
        if self._engine:
            self._engine.resume()

    def toggle_gemini(self):
        if self._engine:
            self._engine.toggle_gemini()
        return self._engine.gemini_visible if self._engine else False

    # ------------------------------------------------------------- cài đặt
    def set_setting(self, key, value):
        self._store.set_setting(key, value)
        return True

    def choose_output_dir(self):
        path = self._dialog(webview.FileDialog.FOLDER)
        if not path:
            return {"ok": False, "cancel": True}
        core.set_output_dir(path[0])
        self._store.set_setting("output_dir", path[0])
        return {"ok": True, "path": path[0]}

    def portal_state(self):
        import portal_agent
        return portal_agent.state()

    def portal_set(self, on):
        import portal_agent
        try:
            return portal_agent.turn(bool(on))
        except OSError as exc:
            return {"error": f"Không bật/tắt được cổng web: {exc}"}

    def portal_open(self):
        import portal_agent
        url = portal_agent.state().get("url")
        if url:
            os.startfile(url)
        return {"ok": bool(url)}

    def forget_session(self):
        err = core.request_session_wipe()
        return {"ok": not err, "error": err}

    def quit(self):
        if self._multi_run is not None:
            self._multi_run.cancel()
        os._exit(0)

    def js_error(self, msg):
        # Lỗi JS của giao diện -> app_debug.log để dò khi không có DevTools.
        try:
            with open(core.APP_DIR / "app_debug.log", "a", encoding="utf-8") as fh:
                fh.write(f"[JS] {msg}\n")
        except OSError:
            pass

    def copy_text(self, text):
        # navigator.clipboard có thể bị chặn trong WebView2; dùng đường Win32.
        try:
            subprocess.run(["clip"], input=text.encode("utf-16le"), creationflags=core.NO_WINDOW)
            return True
        except OSError:
            return False

    # ------------------------------------------------------------ nội bộ
    def _dialog(self, kind, **kwargs):
        win = self._main[0]
        return win.create_file_dialog(kind, **kwargs) if win else None


def run_control_panel(gemini_window, api):
    if BACKGROUND:
        core.stealth_start()
    time.sleep(1.5)
    if not DOWNLOADS.attach(gemini_window):
        STARTUP_WARNINGS.append(
            "Không móc được sự kiện tải file của trình duyệt. Ảnh sẽ chỉ lưu được "
            "bản xem trước 1024px thay vì bản đầy đủ. Thử mở lại app.")
    api._engine = Engine(api._store, gemini_window, GeminiDriver)
    api._engine.startup_check(list(STARTUP_WARNINGS))
    STARTUP_WARNINGS.clear()
    if BATCH_SPEC_PATH:
        _start_batch(api)


def _start_batch(api):
    import batch
    try:
        batch.start_in_thread(api._store, api._engine, BATCH_SPEC_PATH)
    except Exception as exc:  # noqa: BLE001 - spec hỏng/thiếu: báo ra status file nếu đọc được, rồi thoát
        msg = f"Không chạy được batch: {exc}"
        try:
            with open(core.APP_DIR / "app_debug.log", "a", encoding="utf-8") as fh:
                fh.write(f"[batch] {msg}\n")
            raw = json.loads(Path(BATCH_SPEC_PATH).read_text(encoding="utf-8-sig"))
            Path(raw["status_path"]).write_text(
                json.dumps({"state": "error", "message": msg, "updated": time.time(), "pid": os.getpid()},
                           ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        os._exit(1)


def _login_mode():
    """`main.py --login [--profile x]`: CHỈ mở cửa sổ Gemini của hồ sơ để bạn đăng nhập tài khoản Google (phiên được nhớ trong hồ sơ).
    Đóng cửa sổ là xong. Tự kiểm tra đăng nhập định kỳ và ghi login.json để nơi khác biết tài khoản đã đăng nhập chưa."""
    import accounts
    core.STORAGE_DIR.mkdir(exist_ok=True)
    core.harden_session_store(core.STORAGE_DIR)
    win = webview.create_window(f"Đăng nhập Gemini{core.PROFILE_TAG}", url=GEMINI_URL, width=1100, height=850)
    win.events.closed += lambda: os._exit(0)

    def watch():
        time.sleep(6)
        drv = GeminiDriver(win)
        while True:
            try:
                accounts.write_login_state(bool(drv.check_login().get("logged_in")))
            except Exception:  # noqa: BLE001 - trang đang nạp/chuyển hướng
                pass
            time.sleep(3)

    webview.start(watch, private_mode=False, storage_path=str(core.STORAGE_DIR), gui="edgechromium")


def _flow_credits_mode():
    """`main.py --flow-credits [--profile x]`: mở ẩn flow.google.com, đọc số dư tín dụng + gói, lưu flow_credit.json rồi thoát."""
    import accounts
    from flow_driver import FLOW_URL, FlowDriver

    if not core.STORAGE_DIR.is_dir():
        print(json.dumps({"ok": False, "error": "NO_SESSION"}, ensure_ascii=False))
        os._exit(1)

    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "") + " --mute-audio"
    ).strip()
    title = f"Gemini (nền){core.PROFILE_TAG} - Flow Credit"
    win = webview.create_window(title, url=FLOW_URL, width=1280, height=900, x=-16000, y=-16000, hidden=True)

    def probe():
        info = {"ok": False, "error": "UNKNOWN"}
        try:
            core.stealth_start(timeout=12.0)
            time.sleep(2.0)
            drv = FlowDriver(win)
            rd = drv.wait_ready(timeout=28.0)
            if rd.get("ok"):
                accounts.write_login_state(True)
                info = drv.check_credits(ensure_open=False)
                if info.get("ok"):
                    accounts.write_flow_credit(info)
            else:
                if rd.get("error") == "NOT_LOGGED_IN":
                    accounts.write_login_state(False)
                info = rd
        except Exception as exc:  # noqa: BLE001
            info = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            try:
                print(json.dumps(info, ensure_ascii=False), flush=True)
            except Exception:  # noqa: BLE001
                pass
            os._exit(0 if info.get("ok") else 1)

    webview.start(probe, private_mode=False, storage_path=str(core.STORAGE_DIR), gui="edgechromium")


def _multi_mode():
    """`main.py --batch spec.json` mà spec có từ 2 tài khoản trở lên → tiến trình ĐIỀU PHỐI (không cửa sổ): xem multi.py."""
    import multi
    code = 1
    try:
        code = multi.run_from_spec(BATCH_SPEC_PATH)
    except Exception as exc:  # noqa: BLE001
        msg = f"Không chạy được batch nhiều tài khoản: {exc}"
        try:
            with open(core.APP_DIR / "app_debug.log", "a", encoding="utf-8") as fh:
                fh.write(f"[batch] {msg}\n")
            raw = json.loads(Path(BATCH_SPEC_PATH).read_text(encoding="utf-8-sig"))
            Path(raw["status_path"]).write_text(
                json.dumps({"state": "error", "message": msg, "updated": time.time(), "pid": os.getpid()}, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    os._exit(code)


def _is_multi_spec() -> bool:
    if not BATCH_SPEC_PATH:
        return False
    try:
        return len(json.loads(Path(BATCH_SPEC_PATH).read_text(encoding="utf-8-sig")).get("accounts") or []) >= 2
    except (OSError, ValueError):
        return False


def main():
    if "--portal-agent" in sys.argv:
        import portal_agent
        os._exit(portal_agent.main() or 0)
    if "--flow-credits" in sys.argv:
        return _flow_credits_mode()
    if "--login" in sys.argv:
        return _login_mode()
    if _is_multi_spec():
        return _multi_mode()
    core.wipe_session_if_requested()
    core.STORAGE_DIR.mkdir(exist_ok=True)
    core.harden_session_store(core.STORAGE_DIR)
    core.purge_legacy_session(core.STORAGE_DIR)
    leak = core.cloud_synced_warning(core.STORAGE_DIR)
    if leak:
        STARTUP_WARNINGS.append(
            f"Phiên đăng nhập Google đang nằm trong thư mục đồng bộ '{leak}' — coi như "
            "đã tải lên máy chủ bên thứ ba. Nên chuyển app ra ngoài.")
    core.DEBUG_DUMP_PATH.unlink(missing_ok=True)   # bản DOM cũ có tiêu đề chat riêng tư

    store = Store()
    if store.settings.get("output_dir"):
        core.set_output_dir(store.settings["output_dir"])

    main_ref = [None]
    api = Api(store, main_ref)

    gemini_window = webview.create_window(
        f"Gemini (nền){core.PROFILE_TAG} - đăng nhập Google ở đây", url=GEMINI_URL, width=1100, height=850,
        hidden=BACKGROUND)
    # Người dùng bấm X cửa sổ Gemini: chỉ giấu đi, đóng thật là app mất đường điều khiển.
    gemini_window.events.closing += lambda: (core.hide_gemini(gemini_window) or False)

    html = (core.RESOURCE_DIR / "ui" / "index.html").read_text(encoding="utf-8")
    main_window = webview.create_window(
        MAIN_WINDOW_TITLE, html=html, js_api=api, width=1480, height=900,
        min_size=(1100, 700), background_color="#050812", text_select=True, hidden=BACKGROUND)
    main_ref[0] = main_window
    main_window.events.closed += lambda: api.quit()
    # Chế độ batch chỉ được gửi yêu cầu tạo ảnh SAU khi cả giao diện lẫn trang Gemini đã nạp xong (xem batch.wait_ready).
    import batch
    gemini_window.events.loaded += lambda: batch.READY["gemini"].set()
    main_window.events.loaded += lambda: batch.READY["ui"].set()

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AnyImageSet.Desktop.1")
        except Exception:
            pass
    ico_path = core.RESOURCE_DIR / "assets" / "anyimageset.ico"
    if not ico_path.exists():
        ico_path = core.RESOURCE_DIR / "assets" / "imageset.ico"
    webview.start(run_control_panel, (gemini_window, api),
                  private_mode=False, storage_path=str(core.STORAGE_DIR), gui="edgechromium",
                  icon=str(ico_path) if ico_path.exists() else None)


if __name__ == "__main__":
    main()
