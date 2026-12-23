"""
Engine của ImageSet: hàng đợi tạo ảnh qua Gemini, không phụ thuộc giao diện.

KHÔNG có bước "hỏi Gemini mô tả chủ đề". Prompt gửi đi là
  [khối STYLE chung của set] + [prompt của object] + [tỉ lệ]
ghép từ dữ liệu người dùng nhập, nguyên văn — nên mọi ảnh trong set nhận cùng một
khối style, và (tuỳ chọn) cùng một ảnh style mẫu đính kèm.

MỖI yêu cầu gửi Gemini đều mở CUỘC TRÒ CHUYỆN MỚI: hỏi nhiều lượt trong cùng một
chat làm ảnh sau bị nhiễu bởi ngữ cảnh câu trước.
"""

import base64
import io
import json
import queue
import random
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

import core_gemini as core
import splitter
from core_gemini import DOWNLOADS, get_output_dir, safe_name
from gemini_driver import MEDIA_GIF, MEDIA_IMAGE, run_js

DOWNLOAD_TRIES, DOWNLOAD_WAIT = 3, 25
FULL_RES_MIN_EDGE = 1024
BG_RETRY_DELAY_S = 90
BG_RETRY_MAX = 6
PACE_IMAGE = (25.0, 70.0)
REF_IMAGE_MAX_EDGE = 1280
MAIN_WINDOW_TITLE = "AnyImageSet" + core.PROFILE_TAG

GIF_TRIES = 3                # số lần thử tạo GIF (chat mới mỗi lần) khi Gemini trả chữ thay vì GIF
GIF_TIMEOUT_S = 360          # GIF (Gemini Omni) đo thật ~35s; chừa rộng cho lúc Gemini chậm
VIDEO_TIMEOUT_S = 420        # Video Veo/Flow: đo thật ~55-90s; chừa rộng cho lúc hàng đợi đông
VIDEO_DOWNLOAD_WAIT = 45
MEDIA_VIDEO = "video"
FORMATS = ("image", "gif", "video")   # set["format"]: "image" (PNG) | "gif" (GIF ~3s) | "video" (MP4 qua Google Flow/Veo)


def set_format(set_data) -> str:
    f = (set_data or {}).get("format") or "image"
    return f if f in FORMATS else "image"


SELECTOR_ERRORS = ("NO_INPUT_FOUND", "NO_SEND_BUTTON", "NO_DOWNLOAD_BUTTON", "NO_RESPONSE")

STYLE_REF_NOTE = ("Attached image = STYLE REFERENCE: copy its art style exactly (technique, palette, lines, "
                  "lighting, detail) but NOT its subject, pose or composition.")

# Gemini thỉnh thoảng từ chối vẽ vì "interests of third-party content providers".
# Việc này KHÔNG ổn định: cùng một prompt lúc chặn lúc không.
REFUSAL_HINTS = (
    "can't generate", "cannot generate", "unable to create",
    "không thể tạo", "chính sách", "policy", "guidelines",
)
# Phiên Gemini hỏng (không liên quan prompt): gửi lại ngay thì 72% lại lỗi -> phải nghỉ + nạp lại trang.
BROKEN_HINTS = (
    "encountered an error", "encountering an error", "having a hard time fulfilling", "something went wrong",
    "đã xảy ra lỗi", "gặp lỗi", "gặp sự cố",
)
# Gemini quên mình vẽ được (trả lời như chatbot chữ): cũng nạp lại rồi gửi nguyên prompt.
TEXT_ONLY_HINTS = (
    "language model", "text interface", "text-based", "unable to generate images", "cannot directly generate",
    "cannot generate raw", "mô hình ngôn ngữ", "dựa trên văn bản", "have access to that content",
)
BROKEN_WAITS = (0, 60, 120, 300, 300)   # giây nghỉ theo số lần lỗi LIÊN TIẾP; lỗi quá số này -> tạm dừng tài khoản
MAX_REFUSALS = 2                        # một prompt bị chặn chừng này lần thì không gửi nữa
# Hết hạn mức trong ngày: thử lại bao nhiêu lần cũng vô ích, phải dừng cả loạt.
QUOTA_HINTS = (
    "limit resets", "check your usage", "usage limit", "reached your limit",
    "hạn mức", "đạt đến giới hạn", "giới hạn tạo ảnh", "giới hạn sử dụng", "vượt quá giới hạn",
    "đặt lại vào", "đặt lại sau",
)


def looks_like_refusal(text):
    low = (text or "").lower()
    if "third-party" in low or "bên thứ ba" in low:
        return True
    return any(h in low for h in REFUSAL_HINTS) and not looks_broken(low)


def looks_broken(text):
    low = (text or "").lower()
    return any(h in low for h in BROKEN_HINTS + TEXT_ONLY_HINTS)


def looks_like_quota(text):
    low = (text or "").lower()
    return any(h in low for h in QUOTA_HINTS)


TRANSPARENT_NOTE = ("Output a PNG with a REAL transparent background (alpha = 0 everywhere outside the artwork): no backdrop, "
                    "no checkerboard pattern, no floor, no cast shadow on the background.")

SUBJECT_KIND_EN = {"character": "CHARACTER", "setting": "SETTING", "extra": "REFERENCE"}
MAX_SUBJECT_IMAGES = 8             # tổng ảnh nhân vật/bối cảnh đính cho MỘT ảnh (Gemini nhận ≤10 ảnh/prompt, chừa chỗ cho ảnh style)
SUBJECT_IMAGE_MAX_EDGE = 1024      # ảnh tham khảo chủ thể thu nhỏ về cỡ này trước khi dán (dán nhiều ảnh nên giữ nhẹ)

SCENE_REF_RULE = ("REFERENCE images are the author's own pictures for THIS scene: follow them closely for what the scene shows (subjects, props, "
                  "setting, mood, composition) while redrawing everything in the art style.")
SUBJECT_REF_RULE = ("Draw each reference subject recognisably (face, build, armour/clothing, colours, markings, silhouette; "
                    "vehicle/place: same design and look) in the art style, with the pose and composition from Subject. "
                    "Never copy a CHARACTER reference's pose or background; a SETTING reference is the environment.")


def subject_ref_block(subjects, first_index=1) -> str:
    """Chú thích cho các ảnh nhân vật/bối cảnh đính kèm: ảnh thứ mấy là của chủ thể nào (ảnh được dán theo ĐÚNG thứ tự này).
    subjects = [{'label','kind','desc','images'}], 'images' chỉ cần có len()."""
    order, notes, idx = [], [], first_index
    for s in subjects or []:
        n = len(s.get("images") or [])
        if not n:
            continue
        span = f"image {idx}" if n == 1 else f"images {idx}-{idx + n - 1}"
        idx += n
        kind = SUBJECT_KIND_EN.get(s.get("kind"), "CHARACTER")
        order.append(f'{span} = {kind} "{s["label"]}"')
        if (s.get("desc") or "").strip():
            notes.append(f'"{s["label"]}": {" ".join(s["desc"].split())}')
    if not order:
        return ""
    head = "Reference images: " + ("image 1 = STYLE reference; " if first_index > 1 else "") + "; ".join(order) + "."
    out = [head, SUBJECT_REF_RULE]
    if any(s.get("kind") == "extra" and s.get("images") for s in subjects or []):
        out.append(SCENE_REF_RULE)
    if notes:
        out.append("Notes — " + " ".join(f"{n}." if not n.endswith(".") else n for n in notes))
    return "\n".join(out)


def build_image_prompt(set_data: dict, obj_prompt: str, has_ref: bool, subjects=None) -> str:
    """Prompt cuối gửi Gemini. Dùng chung cho cả 'xem trước prompt' ở giao diện. `subjects` (tuỳ chọn, chỉ batch dùng):
    nhân vật/bối cảnh có ảnh tham khảo đính kèm sau ảnh style — xem subject_ref_block.
    Set format "gif": vẫn là prompt ẢNH TĨNH (giữ tỉ lệ khung); sau khi có ảnh sạch, engine đưa ngược lên Gemini ở chế độ GIF (xem _animate_and_save)
    (kiểu "Create a GIF." trong prompt và nút "Tạo ảnh động" trên ảnh đều bỏ: nút làm watermark chồng nhau)."""
    if set_data.get("raw"):   # spec "raw": true = gửi ĐÚNG prompt của object (ảnh đính kèm vẫn dán), không chèn chữ nào
        return obj_prompt.strip()
    style = (set_data.get("style") or "").strip()
    parts = ["Generate an image."]
    subject = " ".join(p for p in (set_data.get("prefix", "").strip(),
                                   obj_prompt.strip(),
                                   set_data.get("suffix", "").strip()) if p)
    parts.append(f"Subject: {subject}")
    if style:
        parts.append(f"Art style (identical for every image in the set): {style}")
    if has_ref:
        parts.append(STYLE_REF_NOTE)
    block = subject_ref_block(subjects, 2 if has_ref else 1)
    if block:
        parts.append(block)
    if set_data.get("transparent"):
        parts.append(TRANSPARENT_NOTE)
    parts.append(f"Aspect ratio {set_data.get('ratio') or '1:1'}.")
    return "\n".join(parts)


def build_video_prompt(set_data: dict, obj_prompt: str) -> str:
    """Prompt gửi Google Flow (Veo 3.1 - Lite / Omni 1.2 Flash). Tỉ lệ khung hình chọn qua nút trên giao diện Flow nên không chèn vào chữ."""
    if set_data.get("raw"):
        return obj_prompt.strip()
    subject = " ".join(p for p in (set_data.get("prefix", "").strip(),
                                   obj_prompt.strip(),
                                   set_data.get("suffix", "").strip()) if p)
    style = (set_data.get("style") or "").strip()
    if style and subject:
        return f"{subject}. Visual style: {style}"
    return subject or style


class Job:
    def __init__(self, set_data, obj, ref_image=None, subjects=None):
        self.set_id = set_data["id"]
        self.set_name = set_data["name"]
        self.obj_id = obj["id"]
        self.name = obj["name"]
        self.prompt = obj["prompt"]
        # Đóng băng lúc xếp việc: đổi style giữa chừng không ảnh hưởng việc đã xếp.
        self.set_snapshot = {k: set_data.get(k, "") for k in
                             ("id", "name", "style", "ratio", "prefix", "suffix", "format", "video_model", "raw", "transparent")}
        fmt = set_format(set_data)
        self.media = MEDIA_VIDEO if fmt == "video" else (MEDIA_GIF if fmt == "gif" else MEDIA_IMAGE)
        self.ref_image = ref_image
        self.subjects = subjects or []     # [{'label','kind','desc','images':[PIL]}] — ảnh nhân vật/bối cảnh (chỉ chế độ batch)

    def subject_images(self):
        return [im for s in self.subjects for im in s["images"]]

    def label(self):
        return f"{self.name} · {self.set_name}"


class Engine:
    def __init__(self, store, gemini_window, driver_cls):
        self.store = store
        self.window = gemini_window
        self.driver = driver_cls(gemini_window, log=self.set_status)
        self.flow_driver = None            # khởi tạo lười khi chạy job format="video" hoặc kiểm tra credit Flow
        self._on_flow = False
        self.job_queue = queue.Queue()
        self.cancel_flag = threading.Event()
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.busy = False
        self.status = "Đang khởi động…"
        self.progress = ""
        self.events = []
        self.rev = 0                       # tăng mỗi khi danh sách ảnh đổi
        self.logged_in = None
        self.gemini_visible = False
        self.pending_full = []
        self.provided_stills = {}          # {tên object: đường dẫn ảnh tĩnh CÓ SẴN} (batch spec.stills, format gif): bỏ bước vẽ, đi thẳng sang tạo GIF
        self.motion_hints = {}             # {tên object: mô tả chuyển động viết sẵn} (batch spec.motions); thiếu thì Gemini tự mô tả từ ảnh
        self._last_image_call = 0.0
        self._broken_streak = 0
        self._refused = {}                 # {prompt: số lần bị chặn}
        self.pause_reason = None           # lý do tạm dừng khác hết hạn mức
        self._lock = threading.Lock()
        self._bg_full_lock = threading.Lock()
        self._current_key = None           # (set_id, obj_id) đang chạy
        self._queued_keys = []
        # Tạo ảnh NHIỀU TÀI KHOẢN từ giao diện (main.Api): {"set_id", "waiting": [[set_id, obj_id]...]} khi đang chạy, None khi không.
        self.multi = None
        # {obj_id: [{'label','kind','desc','images':[đường dẫn]}]} do batch.py gắn: nhân vật/bối cảnh nào xuất hiện trong ảnh nào.
        # Giao diện thường không dùng (rỗng) nên cách tạo ảnh cũ không đổi.
        self.subject_refs = {}
        self._subject_img_cache = {}       # (đường dẫn, mtime, cỡ) -> PIL đã thu nhỏ, đỡ giải mã lại cho mỗi cảnh
        threading.Thread(target=self._worker_loop, daemon=True).start()

    # ------------------------------------------------------------ trạng thái
    def set_status(self, text):
        self.status = str(text)

    def set_progress(self, text):
        self.progress = str(text)

    def emit(self, kind, title, body="", **extra):
        """Sự kiện một lần cho giao diện: 'toast' | 'warn' | 'error' | 'quota' | 'split_done'."""
        with self._lock:
            self.events.append({"kind": kind, "title": title, "body": body, **extra})

    def snapshot(self):
        with self._lock:
            events, self.events = self.events, []
            queued_keys = [list(k) for k in self._queued_keys]
            cur_key = list(self._current_key) if self._current_key else None
        m = self.multi
        return {
            "busy": self.busy or bool(m),
            "multi": bool(m),
            "paused": not self.resume_event.is_set(),
            "status": self.status,
            "progress": self.progress,
            "pct": m.get("pct") if m else None,
            "lanes": list(m.get("lanes", [])) if m else [],
            "log": list(m.get("log", [])) if m else [],
            "queued": self.job_queue.qsize() + (len(m["waiting"]) if m else 0),
            "running": cur_key,
            "waiting": queued_keys + (list(m["waiting"]) if m else []),
            "logged_in": self.logged_in,
            "gemini_visible": self.gemini_visible,
            "rev": self.rev,
            "events": events,
        }

    # -------------------------------------------------------------- khởi động
    def startup_check(self, warnings):
        for w in warnings:
            self.emit("warn", "Cảnh báo bảo mật", w)
        time.sleep(6)
        ready = self.driver.wait_ready(timeout=40)
        if not ready.get("ok"):
            self.set_status("Chưa mở được trang Gemini. Bấm 'Mở Gemini' để kiểm tra.")
            return
        info = self.driver.check_login()
        self.logged_in = bool(info.get("logged_in"))
        try:
            import accounts
            accounts.write_login_state(self.logged_in)
        except Exception:  # noqa: BLE001
            pass
        if self.logged_in:
            self.hide_gemini()
            self.set_status("Đã đăng nhập Gemini. Chọn set rồi tick object để tạo ảnh.")
        else:
            self.show_gemini()
            self.set_status("Chưa đăng nhập — đăng nhập Google ở cửa sổ Gemini, xong bấm 'Ẩn Gemini'.")

    def hide_gemini(self):
        core.hide_gemini(self.window)
        self.gemini_visible = False

    def show_gemini(self):
        core.show_gemini(self.window)
        self.gemini_visible = True

    def toggle_gemini(self):
        if self.gemini_visible:
            self.hide_gemini()
        else:
            self.show_gemini()
        threading.Thread(target=self._health_check_worker, daemon=True).start()

    def _health_check_worker(self):
        """Trang Gemini còn phản hồi không; không thì nạp lại (chỗ DUY NHẤT còn
        được gọi load_url — mọi chỗ khác điều hướng bằng location.href)."""
        try:
            alive = self.driver.wait_ready(timeout=12)
            if alive.get("ok"):
                info = self.driver.check_login()
                self.logged_in = bool(info.get("logged_in"))
                self.set_status("Gemini vẫn chạy bình thường." if self.logged_in else
                                "Trang Gemini đang CHƯA ĐĂNG NHẬP — đăng nhập lại rồi ẩn đi.")
                return
            self.set_status("Gemini không phản hồi — đang nạp lại trang...")
            try:
                self.window.load_url(core_gemini_url())
            except Exception as exc:  # noqa: BLE001
                self.set_status(f"Không nạp lại được trang Gemini: {exc}")
                return
            time.sleep(2)
            again = self.driver.wait_ready(timeout=45)
            self.set_status("Đã nạp lại trang Gemini, hoạt động trở lại." if again.get("ok") else
                            "Nạp lại rồi mà Gemini vẫn không phản hồi — nên tắt và mở lại app.")
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Lỗi khi kiểm tra Gemini: {exc}")

    # ------------------------------------------------------------- hàng đợi
    def enqueue(self, set_id, obj_ids) -> str:
        """Xếp các object vào hàng đợi. Trả về '' nếu ok, ngược lại là lỗi."""
        s = self.store.get_set(set_id)
        if not s:
            return "Chưa chọn set."
        objs = [o for o in s["objects"] if o["id"] in set(obj_ids)]
        objs.sort(key=lambda o: s["objects"].index(o))     # giữ thứ tự trong set
        if not objs:
            return "Tick ít nhất 1 object."
        empty = [o["name"] for o in objs if not o["prompt"].strip()]
        if empty:
            return "Object chưa có prompt: " + ", ".join(empty[:5])
        ref = self._load_ref(s)
        self.cancel_flag.clear()
        with self._lock:
            for o in objs:
                self.job_queue.put(Job(s, o, ref, self._load_subjects(self.subject_refs.get(o["id"]))))
                self._queued_keys.append((s["id"], o["id"]))
        self.set_status(f"Đã xếp hàng {len(objs)} object.")
        return ""

    def enqueue_split(self, source, assets, background=True):
        job = splitter.SplitJob(source, assets, background)
        self.cancel_flag.clear()
        with self._lock:
            self.job_queue.put(job)
            self._queued_keys.append((job.set_id, job.obj_id))
        self.set_status(f"Đã xếp hàng: {job.label()}")

    def _requeue_if_quota(self, job, text) -> bool:
        if not looks_like_quota(text):
            return False
        with self._lock:
            self.job_queue.put(job)
            self._queued_keys.insert(0, (job.set_id, job.obj_id))
        self._on_quota_exhausted(text)
        return True

    def _load_ref(self, s):
        ref_path = self.store.resolve_style_ref(s) if hasattr(self.store, "resolve_style_ref") else s.get("style_ref")
        if not (s.get("use_ref") and ref_path):
            return None
        try:
            img = Image.open(ref_path)
            img.load()
            img = img.convert("RGB")
            img.thumbnail((REF_IMAGE_MAX_EDGE, REF_IMAGE_MAX_EDGE))
            return img
        except (OSError, ValueError):
            self.emit("warn", "Không đọc được ảnh style mẫu",
                      "Ảnh mẫu của set bị lỗi, các ảnh sẽ được tạo mà không đính kèm mẫu.")
            return None

    def _load_subjects(self, specs):
        """Đọc ảnh nhân vật/bối cảnh của một object (thu nhỏ, có nhớ đệm). Tối đa MAX_SUBJECT_IMAGES ảnh; ảnh hỏng thì bỏ qua và
        báo cảnh báo — vẫn vẽ tiếp với những ảnh còn lại. Chủ thể không còn ảnh nào thì bỏ hẳn."""
        out, total = [], 0
        for sp in specs or []:
            imgs = []
            for path in sp.get("images") or []:
                if total >= MAX_SUBJECT_IMAGES:
                    break
                try:
                    edge = 0 if sp.get("full") else SUBJECT_IMAGE_MAX_EDGE   # "full": true = đính ảnh nguyên cỡ, không thu nhỏ
                    key = (str(path), Path(path).stat().st_mtime_ns, edge)
                    img = self._subject_img_cache.get(key)
                    if img is None:
                        with Image.open(path) as raw:
                            img = raw.convert("RGB")
                        if edge:
                            img.thumbnail((edge, edge))
                        self._subject_img_cache[key] = img
                except (OSError, ValueError):
                    self.emit("warn", "Không đọc được ảnh tham khảo",
                              f"«{sp.get('label')}»: {Path(str(path)).name} bị lỗi, bỏ qua ảnh này.")
                    continue
                imgs.append(img)
                total += 1
            if imgs:
                out.append({"label": sp.get("label") or "subject", "kind": sp.get("kind") or "character",
                            "desc": sp.get("desc") or "", "images": imgs})
        return out

    def stop(self):
        self.cancel_flag.set()
        self.resume_event.set()
        while not self.job_queue.empty():
            try:
                self.job_queue.get_nowait()
                self.job_queue.task_done()
            except queue.Empty:
                break
        with self._lock:
            self._queued_keys.clear()
        self.set_status("Đã yêu cầu dừng sau khi xong ảnh hiện tại.")

    def resume(self):
        self._broken_streak, self.pause_reason = 0, None
        self.resume_event.set()
        self.cancel_flag.clear()
        self.set_status(f"Chạy tiếp — còn {self.job_queue.qsize()} mục trong hàng đợi.")

    def _on_quota_exhausted(self, reply):
        self.resume_event.clear()
        remaining = self.job_queue.qsize()
        self.emit("quota", "Hết hạn mức tạo ảnh",
                  f"Gemini báo đã hết hạn mức tạo ảnh:\n\n{(reply or '').strip()[:300]}\n\n"
                  f"Đã tạm dừng, còn {remaining} mục trong hàng đợi.\n\n"
                  "• Chờ hạn mức được đặt lại, rồi bấm 'Tiếp tục'\n"
                  "• Hoặc bấm 'Mở Gemini', đổi sang tài khoản Google khác, rồi bấm 'Tiếp tục'\n\n"
                  "Lưu ý: đăng xuất để dùng ẩn danh KHÔNG chạy được — Gemini chưa đăng "
                  "nhập không tạo được ảnh.")
        self.set_status(f"Hết hạn mức tạo ảnh — tạm dừng, còn {remaining} mục.")

    def _recover(self, job) -> bool:
        """Gemini đang lỗi: nghỉ rồi nạp lại trang. False = lỗi liên tục, đã trả việc về hàng đợi và tạm dừng."""
        self._broken_streak += 1
        if self._broken_streak > len(BROKEN_WAITS):
            self.pause_reason = (f"Gemini lỗi {self._broken_streak} lần liên tiếp (lỗi phía Gemini, không phải do prompt). "
                                 "Đã dừng tài khoản này, thử lại sau ít nhất 30 phút.")
            with self._lock:
                self.job_queue.put(job)
                self._queued_keys.insert(0, (job.set_id, job.obj_id))
            self.resume_event.clear()
            self.emit("quota", "Gemini đang lỗi liên tục", self.pause_reason)
            self.set_status(self.pause_reason)
            return False
        deadline = time.monotonic() + BROKEN_WAITS[self._broken_streak - 1]
        while time.monotonic() < deadline and not self.cancel_flag.is_set():
            self.set_progress(f"Gemini đang lỗi, nghỉ {int(deadline - time.monotonic()) + 1}s…")
            time.sleep(0.5)
        try:
            self.set_progress("Nạp lại Gemini…")
            self.driver.reload_page()
            time.sleep(3)
            self.driver.wait_ready(timeout=40)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Không nạp lại được Gemini: {exc}")
        return True

    def _worker_loop(self):
        while True:
            job = self.job_queue.get()
            while not self.resume_event.wait(timeout=1):
                if self.cancel_flag.is_set():
                    break
            key = (job.set_id, job.obj_id)
            with self._lock:
                if key in self._queued_keys:
                    self._queued_keys.remove(key)
                self._current_key = key
            try:
                self.busy = True
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001
                self.set_status(f"Lỗi: {exc}")
            finally:
                with self._lock:
                    self._current_key = None
                self.job_queue.task_done()
                if self.job_queue.empty():
                    self.busy = False
                    self.progress = ""
                    # Chỉ khi hết việc: tải ngầm phải ĐIỀU HƯỚNG trang sang chat cũ.
                    try:
                        self._retry_pending_full()
                    except Exception as exc:  # noqa: BLE001
                        self.set_status(f"Lỗi tải bản gốc ngầm: {exc}")

    # ------------------------------------------------------------ gọi Gemini
    def _pace(self):
        """Giãn nhịp giữa hai lần gửi để không lộ dấu hiệu máy móc. Ngủ từng lát
        để nút Dừng cắt được ngang chừng."""
        if not self.store.settings.get("pace_image", True):
            return
        remain = random.uniform(*PACE_IMAGE) - (time.monotonic() - self._last_image_call)
        deadline = time.monotonic() + max(remain, 0)
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or self.cancel_flag.is_set():
                break
            self.set_progress(f"Nghỉ {int(left) + 1}s trước prompt kế tiếp…")
            time.sleep(min(0.5, left))

    def _flow_driver(self):
        if self.flow_driver is None:
            from flow_driver import FlowDriver
            self.flow_driver = FlowDriver(self.window, log=self.set_status)
        return self.flow_driver

    def check_flow_credits(self) -> dict:
        """Kiểm tra tín dụng Google Flow của hồ sơ hiện tại và lưu vào flow_credit.json."""
        drv = self._flow_driver()
        self._on_flow = True
        info = drv.check_credits(ensure_open=True)
        if info.get("ok"):
            try:
                import accounts
                accounts.write_flow_credit(info)
            except Exception:  # noqa: BLE001
                pass
        return info

    def _ensure_gemini_page(self):
        if getattr(self, "_on_flow", False):
            self._on_flow = False
            try:
                self.driver.reload_page()
                time.sleep(2.0)
                self.driver.wait_ready(timeout=40)
            except Exception:  # noqa: BLE001
                pass

    def _ask_text(self, prompt, prefer_flash=False, images=None, **kwargs):
        """Hỏi chữ trong chat mới. prefer_flash: chọn mô hình Flash (không có thì Flash Lite) trước khi hỏi; kết quả chọn ở self.model_info
        (không chọn được thì vẫn hỏi bằng mô hình mặc định của tài khoản).
        images: danh sách đường dẫn ảnh ĐÍNH KÈM vào câu hỏi (dán vào ô soạn thảo trước khi gửi) — Gemini nhìn ảnh rồi trả lời chữ. Đính không
        được thì DỪNG (trả lỗi), không hỏi thiếu ảnh: câu trả lời sẽ sai mà không ai biết."""
        self._ensure_gemini_page()
        self.driver.new_chat()
        if prefer_flash:
            try:
                self.model_info = self.driver.select_model()
            except Exception as exc:  # noqa: BLE001 - chọn mô hình hỏng không được làm hỏng câu hỏi
                self.model_info = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if images:
            pics = []
            for path in images:
                try:
                    with Image.open(path) as raw:
                        im = raw.convert("RGB")
                    im.thumbnail((REF_IMAGE_MAX_EDGE, REF_IMAGE_MAX_EDGE))
                    pics.append(im)
                except (OSError, ValueError):
                    pass
            if not pics:
                return {"ok": False, "error": "ASK_IMAGE_UNREADABLE: không đọc được ảnh đính kèm câu hỏi"}
            attach = self._paste_ref_images(pics)
            if not attach.get("ok"):
                return {"ok": False, "error": f"ASK_IMAGE_ATTACH_FAILED: {attach.get('error')}"}
        return self.driver.ask_text(prompt, **kwargs)

    def _ask_image(self, prompt, label="", ref_image=None, extra_images=None, **kwargs):
        """Luôn mở chat mới trước khi vẽ. Có ảnh mẫu thì dán vào ô soạn thảo NGAY
        SAU khi chat mới sẵn sàng, TRƯỚC khi điền prompt. Đính thất bại thì DỪNG,
        không âm thầm vẽ thiếu ảnh mẫu: mất đồng bộ style là lỗi khó thấy nhất.
        `extra_images` (ảnh nhân vật/bối cảnh) được dán SAU ảnh style, đúng thứ tự mà prompt đã đánh số."""
        self._pace()
        self._ensure_gemini_page()
        try:
            chat = self.driver.new_chat()
            if not chat.get("ok"):
                self.set_status(f"{label}: không mở được chat mới ({chat.get('error')}).")
            imgs = ([ref_image] if ref_image is not None else []) + list(extra_images or [])
            if imgs:
                attach = self._paste_ref_images(imgs)
                if not attach.get("ok"):
                    return attach
            return self.driver.ask_image(prompt, **kwargs)
        finally:
            self._last_image_call = time.monotonic()

    def _paste_ref_images(self, images) -> dict:
        """Dán NHIỀU ảnh trong MỘT lần mượn cửa sổ Gemini: nhớ cửa sổ người dùng đang dùng, đưa Gemini lên trước ĐÚNG MỘT lần,
        dán lần lượt từng ảnh, rồi trả focus về cửa sổ người dùng (không kéo ImageSet lên trên đè các cửa sổ khác)."""
        prev = core.foreground_hwnd()
        raised = False
        try:
          with core.clipboard_lock():                            # clipboard chỉ có một: các ImageSet song song (mỗi tài khoản một tiến trình) dán lần lượt
            for img in images:
                if not core.set_clipboard_image(img):
                    return {"ok": False, "error": "CLIPBOARD_SET_FAILED"}
                focus = self.driver.focus_input()
                if not focus.get("ok"):
                    return focus
                if not core.gemini_hwnd():
                    return {"ok": False, "error": "NO_GEMINI_WINDOW"}
                if not self.driver.paste_cdp():                  # đường chính: phím gửi thẳng vào trang, không đụng cửa sổ nào khác
                    if not raised:                               # dự phòng (không có CDP): mượn foreground, và CHỈ dán khi Gemini thật sự đã foreground
                        core.raise_gemini_window()
                        raised = True
                        time.sleep(0.3)
                    if not core.send_ctrl_v():
                        return {"ok": False, "error": "GEMINI_NOT_FOREGROUND"}
                time.sleep(1.2)
            return {"ok": True}
        finally:
            if raised and not core.restore_foreground(prev):
                core.raise_window_by_title(MAIN_WINDOW_TITLE)

    def _make_safe_prompt(self, base: str):
        """Nhờ Gemini viết lại prompt bỏ danh từ riêng nhưng giữ chi tiết hình ảnh."""
        ask = ("Rewrite the following image prompt as a clearly ORIGINAL design. Remove all proper nouns "
               "(characters, films, books, games, brands, artists, places). If the subject resembles a well-known "
               "character or franchise, change the traits that identify it (colour scheme, silhouette, signature "
               "props). Keep the purpose, composition, background and format requirements. Output only the "
               "rewritten prompt, nothing else.\n\n" + base)
        self.set_progress("Bị từ chối, viết lại prompt bỏ tên riêng…")
        res = self._ask_text(ask, timeout=150, cancel=self.cancel_flag.is_set)
        if not res.get("ok"):
            return None
        text = re.sub(r"```[a-zA-Z]*", "", res.get("text", "")).replace("```", "")
        text = re.sub(r"\s+", " ", text).strip(" \"'`")
        return text[:1800] or None

    # --------------------------------------------------------------- chạy job
    def _run_job(self, job: Job):
        if self.cancel_flag.is_set():
            return
        if isinstance(job, splitter.SplitJob):
            return splitter.run(self, job)
        if job.media == MEDIA_VIDEO:
            return self._run_video_job(job)
        label = job.label()
        if self._refused.get(job.prompt, 0) >= MAX_REFUSALS:
            self._report_error(f"{label}: prompt đã bị chặn {MAX_REFUSALS} lần (giống tác phẩm có bản quyền), "
                               "không gửi nữa. Hãy sửa mô tả.", "REFUSED")
            return
        given = self.provided_stills.get(job.name) if job.media == MEDIA_GIF else None
        if given and Path(given).is_file():
            out_dir = self._out_dir(job)
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"{safe_name(job.name)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            shutil.copyfile(given, path)
            self.store.add_file(job.set_id, job.obj_id, path)
            gif = self._animate_and_save(job, path, "")
            if gif is not None:
                self.store.add_file(job.set_id, job.obj_id, gif)
                self.rev += 1
                self.set_status(f"Xong: {label}")
                self.set_progress("")
            return
        self.set_progress(f"Đang tạo ảnh: {label}")
        has_ref = job.ref_image is not None
        image_prompt = build_image_prompt(job.set_snapshot, job.prompt, has_ref, job.subjects)
        extra = job.subject_images()

        timeout = 300                      # luôn vẽ ẢNH TĨNH trước (GIF làm sau từ ảnh đã khử watermark, xem _animate_and_save)
        res = self._ask_image(image_prompt, label=label, timeout=timeout, media=MEDIA_IMAGE,
                              cancel=self.cancel_flag.is_set, ref_image=job.ref_image, extra_images=extra)

        # Gemini trả lời bằng CHỮ thay vì vẽ: từ chối bản quyền -> viết lại bỏ tên
        # riêng rồi thử lại; trục trặc nhất thời -> thử lại y nguyên.
        if (not res.get("ok") and res.get("error") == "NO_IMAGE_IN_RESPONSE"
                and not self.cancel_flag.is_set()):
            self._log_refusal(job, image_prompt, res.get("text"))
            if looks_like_quota(res.get("text")):
                with self._lock:
                    self.job_queue.put(job)
                    self._queued_keys.insert(0, (job.set_id, job.obj_id))
                self._on_quota_exhausted(res.get("text", ""))
                return
            if looks_like_refusal(res.get("text")):
                self._broken_streak = 0
                self._refused[job.prompt] = self._refused.get(job.prompt, 0) + 1
                safe = self._make_safe_prompt(job.prompt)
                if safe:
                    image_prompt = build_image_prompt(job.set_snapshot, safe, has_ref, job.subjects)
            elif looks_broken(res.get("text")):
                if not self._recover(job):
                    return
            else:
                self.set_progress(f"Không ra ảnh, thử lại: {label}")
            res = self._ask_image(image_prompt, label=label, timeout=timeout, media=MEDIA_IMAGE,
                                  cancel=self.cancel_flag.is_set, ref_image=job.ref_image, extra_images=extra)
            if not res.get("ok") and res.get("error") == "NO_IMAGE_IN_RESPONSE":
                self._log_refusal(job, image_prompt, res.get("text"))
                if looks_like_refusal(res.get("text")):
                    self._refused[job.prompt] = self._refused.get(job.prompt, 0) + 1
                elif looks_broken(res.get("text")):
                    self._broken_streak += 1

        if res.get("ok"):
            self._broken_streak = 0
        else:
            detail = (res.get("text") or "").strip()
            msg = f"{label}: tạo ảnh lỗi ({res.get('error')})"
            if detail:
                msg += f" — Gemini trả lời bằng chữ: {detail[:160]}"
            self._report_error(msg, res.get("error"))
            return

        self.set_progress(f"Đang lưu: {label}")
        path = self._save_result(job, res, image_prompt)
        if path is None:
            self.set_status(f"{label}: không đọc được ảnh trả về.")
            return
        self.store.add_file(job.set_id, job.obj_id, path)
        self.rev += 1
        if job.media == MEDIA_GIF:
            gif = self._animate_and_save(job, path, image_prompt)
            if gif is None:
                return
            self.store.add_file(job.set_id, job.obj_id, gif)       # GIF thêm SAU ảnh tĩnh -> là "ảnh mới nhất" của object
            self.rev += 1
        self.set_status(f"Xong: {label}")
        self.set_progress("")

    def _run_video_job(self, job: Job):
        """Tạo clip video .mp4 bằng Google Flow (Veo 3.1 - Lite / Omni 1.2 Flash), tải qua DownloadManager."""
        from flow_driver import is_flow_quota

        label = job.label()
        if self._refused.get(job.prompt, 0) >= MAX_REFUSALS:
            self._report_error(f"{label}: prompt đã bị chặn {MAX_REFUSALS} lần, không gửi nữa. Hãy sửa mô tả.", "REFUSED")
            return

        self._pace()
        video_prompt = build_video_prompt(job.set_snapshot, job.prompt)
        model = job.set_snapshot.get("video_model") or "veo"
        ratio = job.set_snapshot.get("ratio") or "16:9"

        given = self.provided_stills.get(job.name)
        imgs = []
        if given and Path(given).is_file():
            imgs = [Path(given)]
        else:
            if job.ref_image is not None:
                imgs.append(job.ref_image)
            imgs.extend(job.subject_images())
        mode = "ingredients" if len(imgs) >= 2 else "frames"

        drv = self._flow_driver()
        self._on_flow = True
        self.set_progress(f"Đang tạo clip Flow ({model}): {label}")
        try:
            res = drv.ask_video(
                video_prompt,
                model=model,
                ratio=ratio,
                mode=mode,
                images=imgs or None,
                timeout=VIDEO_TIMEOUT_S,
                cancel=self.cancel_flag.is_set,
                on_progress=lambda p: self.set_progress(f"{p} · {label}"),
            )
        finally:
            self._last_image_call = time.monotonic()

        if not res.get("ok"):
            err = res.get("error") or "FLOW_ERROR"
            detail = (res.get("text") or "").strip()
            if err == "FLOW_QUOTA" or is_flow_quota(detail):
                with self._lock:
                    self.job_queue.put(job)
                    self._queued_keys.insert(0, (job.set_id, job.obj_id))
                self._on_quota_exhausted(detail or "Google Flow báo đã hết tín dụng tạo video.")
                return
            if err == "FLOW_FAILED":
                self._refused[job.prompt] = self._refused.get(job.prompt, 0) + 1
            msg = f"{label}: tạo clip Flow lỗi ({err})"
            if detail:
                msg += f" — {detail[:180]}"
            self._report_error(msg, err)
            return

        out_dir = self._out_dir(job)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"{safe_name(job.name)}_{stamp}"

        self.set_progress(f"Đang tải clip .mp4: {label}")
        downloaded, click = self._fetch_flow_video(job, drv, out_dir, base)
        path = Path(downloaded) if downloaded else None
        if not path or not path.exists():
            self._log_download_failure(job, click)
            why = click.get("error") if not click.get("ok") else f"đã bấm tải {DOWNLOAD_TRIES} lần nhưng file .mp4 không về"
            self._report_error(f"{label}: Flow đã tạo clip nhưng không tải được .mp4 ({why}).", "NO_DOWNLOAD_BUTTON_VIDEO")
            return

        self._log_prompt(out_dir, job, path, video_prompt, res.get("project_url", ""))
        self.store.add_file(job.set_id, job.obj_id, path)
        self.rev += 1
        self.set_status(f"Xong clip: {label}")
        self.set_progress("")

    def _fetch_flow_video(self, job, drv, out_dir: Path, base: str):
        click = {}
        for attempt in range(1, DOWNLOAD_TRIES + 1):
            if self.cancel_flag.is_set():
                return None, click
            DOWNLOADS.expect(out_dir, base + ".mp4")
            click = drv.click_download(resolution="720p")
            if not click.get("ok"):
                if attempt < DOWNLOAD_TRIES:
                    time.sleep(2.5)
                    continue
                return None, click
            got = DOWNLOADS.wait(timeout=VIDEO_DOWNLOAD_WAIT)
            if got:
                return got, click
            if attempt < DOWNLOAD_TRIES:
                self.set_progress(f"Tải clip lần {attempt + 1}/{DOWNLOAD_TRIES}: {job.name}")
                time.sleep(3)
        return None, click

    def _out_dir(self, job):
        return get_output_dir() / safe_name(job.set_name)

    def _save_result(self, job: Job, res: dict, image_prompt: str):
        """Ưu tiên nhờ chính Gemini xuất file full-res; không được thì lưu ảnh lấy
        qua canvas (1024px) và xếp vào hàng tải ngầm."""
        out_dir = self._out_dir(job)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"{safe_name(job.name)}_{stamp}"

        try:
            raw = base64.b64decode(res["dataUrl"].split(",", 1)[1])
            image = Image.open(io.BytesIO(raw))
            image.load()
        except Exception:
            return None

        chat_path = self.driver.chat_path()
        downloaded, click = self._fetch_full_res(job, out_dir, base)

        if downloaded and Path(downloaded).exists():
            path = Path(downloaded)
        else:
            if not DOWNLOADS.attached:
                reason = "không móc được sự kiện tải file của trình duyệt"
            elif not click.get("ok"):
                reason = f"không bấm được nút tải ({click.get('error', '?')})"
            else:
                reason = (f"đã bấm nút tải {DOWNLOAD_TRIES} lần nhưng file không về "
                          f"sau {DOWNLOAD_WAIT * DOWNLOAD_TRIES}s")
            self._log_download_failure(job, click)
            path = out_dir / (base + ".png")
            path.write_bytes(raw)
            self.pending_full.append({
                "path": path, "chat": chat_path, "name": job.name, "reason": reason,
                "tries": 0, "set_id": job.set_id, "obj_id": job.obj_id,
            })
            self.set_status(f"{job.name}: đang lưu bản xem trước, sẽ tải bản gốc ngầm sau.")

        self._clean_watermark(path)
        if job.set_snapshot.get("transparent") and not any(p["path"] == path for p in self.pending_full):
            self._check_alpha(job, path)

        self._log_prompt(out_dir, job, path, image_prompt, chat_path)
        return path

    def _clean_watermark(self, path):
        if not self.store.settings.get("watermark", True):
            return
        try:
            core.remove_watermark(path)
        except ImportError:
            self.emit("warn", "Chưa khử được watermark",
                      "Thiếu thư viện numpy. Chạy: .venv\\Scripts\\python.exe -m pip install -r requirements.txt")

    def _check_alpha(self, job, path):
        """Gemini có khi vẽ ô caro GIẢ thay vì nền trong suốt: báo để người dùng biết."""
        try:
            with Image.open(path) as im:
                if im.mode == "P" and "transparency" in im.info:
                    im = im.convert("RGBA")
                elif im.mode == "LA":
                    im = im.convert("RGBA")
                real = "A" in im.getbands() and im.getchannel("A").getextrema()[0] == 0
        except (OSError, ValueError):
            return
        if not real:
            self.emit("warn", "Nền không trong suốt thật",
                      f"{job.name}: file không có pixel alpha = 0. Kiểm tra tài khoản này có đúng là Pro không.")

    MOTION_ASK = ("Study this image, then write an animation brief for turning it into a short seamless looping GIF. Output ONE paragraph, "
                  "English, max 50 words (2-3 short sentences), no preamble, no markdown, no questions. Describe ONLY gentle natural motion of elements that already "
                  "exist in the image (name each element and how it moves, e.g. water ripples, smoke rising, leaves swaying, a creature breathing). "
                  "Static camera; framing and every element's place stay the same; no new objects; no text or letters.")
    FALLBACK_MOTION = "Very gentle ambient motion of the existing elements (water, smoke, clouds, foliage, breathing creatures); static camera."

    def _write_motion(self, still_path):
        """Nhờ Gemini NHÌN ảnh tĩnh (đã khử watermark) rồi viết mô tả chuyển động. Hỏng -> mô tả chung (không dừng việc)."""
        for _ in range(2):
            res = self._ask_text(self.MOTION_ASK, images=[str(still_path)], timeout=150, cancel=self.cancel_flag.is_set)
            text = re.sub(r"\s+", " ", re.sub(r"```[a-zA-Z]*", "", (res.get("text") or ""))).strip(" \"'`")
            if res.get("ok") and len(text) > 20 and not re.search(r"encountered an error|try again|can't|cannot|unable to|high traffic|capacity|sorry", text, re.I):
                return text[:900]
            if self.cancel_flag.is_set():
                break
        return self.FALLBACK_MOTION

    def _gif_prompt(self, motion):
        # PHẢI mở đầu bằng "Create a GIF." — đo thật: "Animate this image into a GIF…" làm Gemini trả lời chữ "không tạo được GIF" dù đã chọn đúng công cụ GIF.
        return ("Create a GIF. Subject: the attached image, animated as a seamless loop. Keep the composition, framing, colours and art style "
                "identical to the image; static camera. Motion: " + motion + " The last frame must flow straight back into the first. "
                "No text, no letters, no logos, no watermark, no new objects.")

    def _ask_gif(self, still_path, prompt):
        """Chat MỚI -> chọn "+" > Tạo hình ảnh > Định dạng > GIF -> dán ảnh tĩnh SẠCH (đã khử watermark) -> gửi prompt -> chờ GIF."""
        self._pace()
        self._ensure_gemini_page()
        try:
            chat = self.driver.new_chat()
            if not chat.get("ok"):
                self.set_status(f"không mở được chat mới ({chat.get('error')}).")
            try:
                with Image.open(still_path) as raw:
                    pic = raw.convert("RGB")
            except (OSError, ValueError):
                return {"ok": False, "error": "STILL_UNREADABLE"}
            pic.thumbnail((REF_IMAGE_MAX_EDGE, REF_IMAGE_MAX_EDGE))
            attach = self._paste_ref_images([pic])
            if not attach.get("ok"):
                return attach
            tool = self.driver.select_gif_tool()               # thứ tự: dán ảnh -> chọn GIF (người dùng chỉ định); chọn GIF rồi mới dán ảnh thì Gemini trả lời bằng chữ 'không tạo được GIF'
            if not tool.get("ok"):
                return tool
            return self.driver.ask_image(prompt, timeout=GIF_TIMEOUT_S, media=MEDIA_GIF, cancel=self.cancel_flag.is_set)
        finally:
            self._last_image_call = time.monotonic()

    def _animate_and_save(self, job, still_path, image_prompt):
        """Luồng GIF: ảnh tĩnh đã lưu + khử watermark -> Gemini nhìn ảnh viết mô tả chuyển động (hoặc spec.motions) -> đưa ảnh sạch ngược lên
        Gemini ở chế độ GIF -> tải GIF -> khử watermark GIF. Lỗi -> None (đã báo); hết hạn mức -> xếp việc lại + dừng như ảnh thường."""
        label = job.label()
        motion = (self.motion_hints.get(job.name) or "").strip()
        if not motion:
            self.set_progress(f"Đang viết mô tả chuyển động: {label}")
            motion = self._write_motion(still_path)
        prompt = self._gif_prompt(motion)
        res = {}
        for attempt in range(1, GIF_TRIES + 1):             # Gemini hay trả chữ "không tạo được GIF"/"gặp lỗi" ngẫu nhiên: thử lại chat mới
            self.set_progress(f"Đang tạo ảnh động ({attempt}/{GIF_TRIES}): {label}")
            res = self._ask_gif(still_path, prompt)
            if res.get("ok") or self.cancel_flag.is_set() or looks_like_quota(res.get("text") or "") or res.get("error") not in ("NO_IMAGE_IN_RESPONSE", "TIMEOUT_IMAGE"):
                break
        if not res.get("ok"):
            text = (res.get("text") or "").strip()
            if looks_like_quota(text):
                with self._lock:
                    self.job_queue.put(job)
                    self._queued_keys.insert(0, (job.set_id, job.obj_id))
                self._on_quota_exhausted(text)
                return None
            msg = f"{label}: tạo ảnh động lỗi ({res.get('error')})"
            if text:
                msg += f" — Gemini trả lời: {text[:160]}"
            try:
                still_path.with_name(still_path.stem + "_gif_fail.txt").write_text(
                    "\n".join([str(res.get("error")), text, "", "PROMPT:", prompt]), encoding="utf-8")
            except OSError:
                pass
            self._report_error(msg, res.get("error"))
            return None
        gif = self._save_gif(job, still_path.parent, still_path.stem, prompt, self.driver.chat_path())
        if gif is None:
            self._report_error(f"{label}: Gemini đã tạo GIF nhưng không tải được file .gif về "
                               f"({getattr(self, '_last_gif_error', '?')}).", "NO_DOWNLOAD_BUTTON_GIF")
            return None
        self.set_status(f"Xong: {label}")
        self.set_progress("")
        return gif

    def _save_gif(self, job, out_dir, base, image_prompt, chat_path):
        """GIF chỉ lấy được qua nút "Tải ảnh GIF xuống" (bản xem trước là blob: không đọc lại được, canvas thì mất chuyển động).
        Tải không được -> None (object coi như còn thiếu, lượt sau tạo lại). Khử watermark GIF bằng bản tool biết GIF."""
        self._last_gif_error = ""
        downloaded, click = self._fetch_full_res(job, out_dir, base, ext=".gif", media=MEDIA_GIF)
        path = Path(downloaded) if downloaded else None
        if not path or not path.exists():
            self._log_download_failure(job, click)
            self._last_gif_error = (click.get("error") if not click.get("ok") else
                                    f"đã bấm nút tải {DOWNLOAD_TRIES} lần nhưng file không về")
            return None
        if path.suffix.lower() != ".gif":
            try:                                        # Gemini đổi định dạng (vd .webp động/.mp4) thì vẫn giữ, chỉ ghi nhận
                with Image.open(path) as im:
                    fmt = (im.format or "").lower()
            except (OSError, ValueError):
                fmt = "?"
            self.set_status(f"{job.name}: file tải về là {path.suffix or fmt}, không phải .gif — vẫn giữ nguyên.")
        if path.suffix.lower() == ".gif":
            self._clean_watermark(path)
        self._log_prompt(out_dir, job, path, image_prompt, chat_path)
        return path

    def _fetch_full_res(self, job, out_dir, base, ext=".png", media=MEDIA_IMAGE):
        """Bấm nút tải và chờ file về, THỬ LẠI vài lần: ảnh vừa tạo xong thì bản
        đầy đủ chưa chắc đã sẵn sàng phía Google."""
        click = {}
        for attempt in range(1, DOWNLOAD_TRIES + 1):
            if self.cancel_flag.is_set():
                return None, click
            DOWNLOADS.expect(out_dir, base + ext)
            click = self.driver.click_download(media=media)
            if not click.get("ok"):
                return None, click
            got = DOWNLOADS.wait(timeout=DOWNLOAD_WAIT)
            if got:
                return got, click
            if attempt < DOWNLOAD_TRIES:
                self.set_progress(f"Tải bản gốc lần {attempt + 1}/{DOWNLOAD_TRIES}: {job.name}")
                time.sleep(3)
        return None, click

    # ------------------------------------------------- tải ngầm bản gốc
    def _retry_pending_full(self):
        """Quay lại từng đoạn chat cũ tải nốt bản gốc thay cho ảnh 1024px. Chỉ chạy
        khi hàng đợi rỗng — điều hướng giữa chừng sẽ phá luồng đang chạy."""
        if not self.pending_full or self.cancel_flag.is_set() or not self.job_queue.empty():
            return
        if not self._bg_full_lock.acquire(blocking=False):
            timer = threading.Timer(BG_RETRY_DELAY_S, self._background_retry_tick)
            timer.daemon = True
            timer.start()
            return
        try:
            todo = list(self.pending_full)
            self.pending_full.clear()
            left = []
            for index, item in enumerate(todo, 1):
                if self.cancel_flag.is_set() or not self.job_queue.empty():
                    left.append(item)
                    continue
                self.set_progress(f"Tải bản gốc ngầm {index}/{len(todo)}: {item['name']}")
                if self._pull_full_res(item):
                    self.set_status(f"{item['name']}: đã thay bằng bản gốc.")
                else:
                    item["tries"] = item.get("tries", 0) + 1
                    left.append(item)
            self.set_progress("")

            again = [it for it in left if it.get("tries", 0) < BG_RETRY_MAX]
            gave_up = [it for it in left if it.get("tries", 0) >= BG_RETRY_MAX]
            self.pending_full = again
            for item in gave_up:
                self.emit("warn", "Chỉ có bản xem trước",
                          f"{item['name']}: không tải được bản gốc ({item['reason']}). "
                          f"Ảnh 1024px đã lưu ở {Path(item['path']).name}.")
            if again:
                self.set_status(f"{len(again)} ảnh chưa có bản gốc — sẽ thử lại ngầm.")
                timer = threading.Timer(BG_RETRY_DELAY_S, self._background_retry_tick)
                timer.daemon = True
                timer.start()
        finally:
            self._bg_full_lock.release()

    def _background_retry_tick(self):
        if self.cancel_flag.is_set() or not self.pending_full:
            return
        if not self.job_queue.empty():
            timer = threading.Timer(BG_RETRY_DELAY_S, self._background_retry_tick)
            timer.daemon = True
            timer.start()
            return
        self._retry_pending_full()

    def _pull_full_res(self, item) -> bool:
        chat = item.get("chat") or ""
        if not chat.startswith("/app/"):
            return False
        if not self.driver.open_chat(chat):
            return False
        target = Path(item["path"])
        DOWNLOADS.expect(target.parent, target.stem + ".png")
        click = self.driver.click_download(timeout=20)
        if not click.get("ok"):
            return False
        got = DOWNLOADS.wait(timeout=DOWNLOAD_WAIT)
        if not got or not Path(got).exists():
            return False
        new_path = Path(got)
        if target.exists() and new_path.stat().st_size <= target.stat().st_size:
            if new_path != target:
                new_path.unlink(missing_ok=True)
            return False                # không to hơn thì chẳng phải bản gốc
        if new_path != target:
            try:
                target.unlink(missing_ok=True)
                new_path.replace(target)
            except OSError:
                target = new_path
        self._clean_watermark(target)
        self.store.replace_file(item["set_id"], item["obj_id"], item["path"], target)
        self.rev += 1
        return True

    # ------------------------------------------------------------- log/lỗi
    def _report_error(self, message, error_code=None):
        self.set_status(message)
        if error_code and any(code in str(error_code) for code in SELECTOR_ERRORS):
            try:
                html = run_js(self.window, "document.documentElement.outerHTML", timeout=30)
                core.DEBUG_DUMP_PATH.write_text(html or "", encoding="utf-8")
                self.set_status(f"{message} — đã tự lưu DOM vào {core.DEBUG_DUMP_PATH.name}.")
            except Exception:
                pass
        self.emit("error", "Tạo ảnh lỗi", message)

    @staticmethod
    def _log_download_failure(job, click):
        try:
            out = get_output_dir()
            out.mkdir(parents=True, exist_ok=True)
            with (out / "_downloads.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now().isoformat(timespec='seconds')} | "
                         f"{job.set_name}/{job.name} | click={click} | "
                         f"móc được sự kiện tải={DOWNLOADS.attached}\n")
        except OSError:
            pass

    @staticmethod
    def _log_refusal(job, image_prompt, reply):
        try:
            out = get_output_dir()
            out.mkdir(parents=True, exist_ok=True)
            with (out / "_refusals.log").open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n"
                         f"{job.set_name} / {job.name}\n--- prompt ---\n{image_prompt}\n"
                         f"--- Gemini trả lời ---\n{(reply or '(không có chữ nào)').strip()}\n")
        except OSError:
            pass

    @staticmethod
    def _log_prompt(out_dir, job, path, image_prompt, chat=""):
        record = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "set": job.set_name, "name": job.name, "ratio": job.set_snapshot.get("ratio"),
            "file": path.name, "chat": chat, "style_ref": job.ref_image is not None,
            "prompt": image_prompt,
        }
        if job.subjects:
            record["subjects"] = [{"label": s["label"], "images": len(s["images"])} for s in job.subjects]
        try:
            with (out_dir / "_prompts.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass


def core_gemini_url():
    from gemini_driver import GEMINI_URL
    return GEMINI_URL
