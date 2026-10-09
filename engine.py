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
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

import core_gemini as core
from core_gemini import DOWNLOADS, get_output_dir, safe_name
from gemini_driver import run_js

DOWNLOAD_TRIES, DOWNLOAD_WAIT = 3, 25
FULL_RES_MIN_EDGE = 1024
BG_RETRY_DELAY_S = 90
BG_RETRY_MAX = 6
PACE_IMAGE = (25.0, 70.0)
REF_IMAGE_MAX_EDGE = 1280
MAIN_WINDOW_TITLE = "ImageSet" + core.PROFILE_TAG

SELECTOR_ERRORS = ("NO_INPUT_FOUND", "NO_SEND_BUTTON", "NO_DOWNLOAD_BUTTON", "NO_RESPONSE")

STYLE_REF_NOTE = ("An image is attached as the STYLE REFERENCE for this whole set. "
                  "Reproduce its art style exactly — rendering technique, colour palette, "
                  "line quality, shading, lighting and level of detail. Use it for style "
                  "ONLY: do not copy its subject, pose or composition.")

# Gemini thỉnh thoảng từ chối vẽ vì "interests of third-party content providers".
# Việc này KHÔNG ổn định: cùng một prompt lúc chặn lúc không.
REFUSAL_HINTS = (
    "can't generate", "cannot generate", "unable to create", "third-party",
    "không thể tạo", "chính sách", "policy", "guidelines",
)
# Hết hạn mức trong ngày: thử lại bao nhiêu lần cũng vô ích, phải dừng cả loạt.
QUOTA_HINTS = (
    "limit resets", "check your usage", "usage limit", "reached your limit",
    "hạn mức", "giới hạn", "đặt lại",
)


def looks_like_refusal(text):
    low = (text or "").lower()
    return any(h in low for h in REFUSAL_HINTS)


def looks_like_quota(text):
    low = (text or "").lower()
    return any(h in low for h in QUOTA_HINTS)


SUBJECT_KIND_EN = {"character": "CHARACTER", "setting": "SETTING"}
MAX_SUBJECT_IMAGES = 8             # tổng ảnh nhân vật/bối cảnh đính cho MỘT ảnh (Gemini nhận ≤10 ảnh/prompt, chừa chỗ cho ảnh style)
SUBJECT_IMAGE_MAX_EDGE = 1024      # ảnh tham khảo chủ thể thu nhỏ về cỡ này trước khi dán (dán nhiều ảnh nên giữ nhẹ)

SUBJECT_REF_RULE = ("For each CHARACTER / SETTING reference: draw that exact subject so it is clearly recognisable from its "
                    "reference images — same face, build, armour or clothing, colours, markings and silhouette (a vehicle: same "
                    "shape, livery and design details; a place: same architecture, landmarks, palette and atmosphere). Render it "
                    "in the art style above, in the pose, action and composition described under Subject. Never copy a "
                    "CHARACTER reference's own pose, framing or background; a SETTING reference is the environment to recreate.")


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
    head = "Reference images are attached in this order: " + ("image 1 = STYLE reference; " if first_index > 1 else "") + "; ".join(order) + "."
    out = [head, SUBJECT_REF_RULE]
    if notes:
        out.append("Reference notes — " + " ".join(f"{n}." if not n.endswith(".") else n for n in notes))
    return "\n".join(out)


def build_image_prompt(set_data: dict, obj_prompt: str, has_ref: bool, subjects=None) -> str:
    """Prompt cuối gửi Gemini. Dùng chung cho cả 'xem trước prompt' ở giao diện. `subjects` (tuỳ chọn, chỉ batch dùng):
    nhân vật/bối cảnh có ảnh tham khảo đính kèm sau ảnh style — xem subject_ref_block."""
    style = (set_data.get("style") or "").strip()
    parts = ["Generate an image."]
    subject = " ".join(p for p in (set_data.get("prefix", "").strip(),
                                   obj_prompt.strip(),
                                   set_data.get("suffix", "").strip()) if p)
    parts.append(f"Subject: {subject}")
    if style:
        parts.append("Art style (apply IDENTICALLY to every image of this set — same "
                     f"rendering, palette, line work, lighting and level of detail): {style}")
    if has_ref:
        parts.append(STYLE_REF_NOTE)
    block = subject_ref_block(subjects, 2 if has_ref else 1)
    if block:
        parts.append(block)
    parts.append(f"Aspect ratio {set_data.get('ratio') or '1:1'}.")
    return "\n".join(parts)


class Job:
    def __init__(self, set_data, obj, ref_image=None, subjects=None):
        self.set_id = set_data["id"]
        self.set_name = set_data["name"]
        self.obj_id = obj["id"]
        self.name = obj["name"]
        self.prompt = obj["prompt"]
        # Đóng băng lúc xếp việc: đổi style giữa chừng không ảnh hưởng việc đã xếp.
        self.set_snapshot = {k: set_data.get(k, "") for k in
                             ("id", "name", "style", "ratio", "prefix", "suffix")}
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
        self._last_image_call = 0.0
        self._lock = threading.Lock()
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

    def emit(self, kind, title, body=""):
        """Sự kiện một lần cho giao diện: 'toast' | 'warn' | 'error' | 'quota'."""
        with self._lock:
            self.events.append({"kind": kind, "title": title, "body": body})

    def snapshot(self):
        with self._lock:
            events, self.events = self.events, []
        m = self.multi
        return {
            "busy": self.busy or bool(m),
            "multi": bool(m),
            "paused": not self.resume_event.is_set(),
            "status": self.status,
            "progress": self.progress,
            "queued": self.job_queue.qsize() + (len(m["waiting"]) if m else 0),
            "running": list(self._current_key) if self._current_key else None,
            "waiting": [list(k) for k in self._queued_keys] + (list(m["waiting"]) if m else []),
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
        for o in objs:
            self.job_queue.put(Job(s, o, ref, self._load_subjects(self.subject_refs.get(o["id"]))))
            self._queued_keys.append((s["id"], o["id"]))
        self.set_status(f"Đã xếp hàng {len(objs)} object.")
        return ""

    def _load_ref(self, s):
        if not (s.get("use_ref") and s.get("style_ref")):
            return None
        try:
            img = Image.open(s["style_ref"])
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
                    key = (str(path), Path(path).stat().st_mtime_ns, SUBJECT_IMAGE_MAX_EDGE)
                    img = self._subject_img_cache.get(key)
                    if img is None:
                        with Image.open(path) as raw:
                            img = raw.convert("RGB")
                        img.thumbnail((SUBJECT_IMAGE_MAX_EDGE, SUBJECT_IMAGE_MAX_EDGE))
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
        self._queued_keys.clear()
        self.set_status("Đã yêu cầu dừng sau khi xong ảnh hiện tại.")

    def resume(self):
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

    def _worker_loop(self):
        while True:
            job = self.job_queue.get()
            while not self.resume_event.wait(timeout=1):
                if self.cancel_flag.is_set():
                    break
            key = (job.set_id, job.obj_id)
            if key in self._queued_keys:
                self._queued_keys.remove(key)
            self._current_key = key
            try:
                self.busy = True
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001
                self.set_status(f"Lỗi: {exc}")
            finally:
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

    def _ask_text(self, prompt, **kwargs):
        self.driver.new_chat()
        return self.driver.ask_text(prompt, **kwargs)

    def _ask_image(self, prompt, label="", ref_image=None, extra_images=None, **kwargs):
        """Luôn mở chat mới trước khi vẽ. Có ảnh mẫu thì dán vào ô soạn thảo NGAY
        SAU khi chat mới sẵn sàng, TRƯỚC khi điền prompt. Đính thất bại thì DỪNG,
        không âm thầm vẽ thiếu ảnh mẫu: mất đồng bộ style là lỗi khó thấy nhất.
        `extra_images` (ảnh nhân vật/bối cảnh) được dán SAU ảnh style, đúng thứ tự mà prompt đã đánh số."""
        self._pace()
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

    def _paste_ref_image(self, image) -> dict:
        """Đưa ảnh lên clipboard Windows rồi bắn Ctrl+V THẬT vào đúng lúc cửa sổ
        Gemini có OS focus (input[type=file] của Gemini không dò được bằng JS).
        Cửa sổ Gemini đang ở alpha=0 nên đưa lên foreground không hiện ra."""
        if not core.set_clipboard_image(image):
            return {"ok": False, "error": "CLIPBOARD_SET_FAILED"}
        focus = self.driver.focus_input()
        if not focus.get("ok"):
            return focus
        if not core.gemini_hwnd():
            return {"ok": False, "error": "NO_GEMINI_WINDOW"}
        if not self.driver.paste_cdp():                          # xem _paste_ref_images
            core.raise_gemini_window()
            time.sleep(0.3)
            sent = core.send_ctrl_v()
            time.sleep(0.3)
            core.raise_window_by_title(MAIN_WINDOW_TITLE)
            if not sent:
                return {"ok": False, "error": "GEMINI_NOT_FOREGROUND"}
        time.sleep(1.2)
        return {"ok": True}

    def _make_safe_prompt(self, base: str):
        """Nhờ Gemini viết lại prompt bỏ danh từ riêng nhưng giữ chi tiết hình ảnh."""
        ask = ("Rewrite the following image prompt so that it contains NO proper nouns: "
               "no character names, no book, game or franchise titles, no place names. "
               "Keep every visual detail exactly as it is. Output only the rewritten "
               "prompt, nothing else.\n\n" + base)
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
        label = job.label()
        self.set_progress(f"Đang tạo ảnh: {label}")
        has_ref = job.ref_image is not None
        image_prompt = build_image_prompt(job.set_snapshot, job.prompt, has_ref, job.subjects)
        extra = job.subject_images()

        res = self._ask_image(image_prompt, label=label, timeout=300,
                              cancel=self.cancel_flag.is_set, ref_image=job.ref_image, extra_images=extra)

        # Gemini trả lời bằng CHỮ thay vì vẽ: từ chối bản quyền -> viết lại bỏ tên
        # riêng rồi thử lại; trục trặc nhất thời -> thử lại y nguyên.
        if (not res.get("ok") and res.get("error") == "NO_IMAGE_IN_RESPONSE"
                and not self.cancel_flag.is_set()):
            self._log_refusal(job, image_prompt, res.get("text"))
            if looks_like_quota(res.get("text")):
                self.job_queue.put(job)
                self._queued_keys.insert(0, (job.set_id, job.obj_id))
                self._on_quota_exhausted(res.get("text", ""))
                return
            if looks_like_refusal(res.get("text")):
                safe = self._make_safe_prompt(job.prompt)
                if safe:
                    image_prompt = build_image_prompt(job.set_snapshot, safe, has_ref, job.subjects)
            else:
                self.set_progress(f"Không ra ảnh, thử lại: {label}")
            res = self._ask_image(image_prompt, label=label, timeout=300,
                                  cancel=self.cancel_flag.is_set, ref_image=job.ref_image, extra_images=extra)
            if not res.get("ok") and res.get("error") == "NO_IMAGE_IN_RESPONSE":
                self._log_refusal(job, image_prompt, res.get("text"))

        if not res.get("ok"):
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
        self.set_status(f"Xong: {label}")
        self.set_progress("")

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

        if self.store.settings.get("watermark", True):
            core.remove_watermark(path)

        self._log_prompt(out_dir, job, path, image_prompt, chat_path)
        return path

    def _fetch_full_res(self, job, out_dir, base):
        """Bấm nút tải và chờ file về, THỬ LẠI vài lần: ảnh vừa tạo xong thì bản
        đầy đủ chưa chắc đã sẵn sàng phía Google."""
        click = {}
        for attempt in range(1, DOWNLOAD_TRIES + 1):
            if self.cancel_flag.is_set():
                return None, click
            DOWNLOADS.expect(out_dir, base + ".png")
            click = self.driver.click_download()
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
        if not self.pending_full or self.cancel_flag.is_set():
            return
        if not self.job_queue.empty():
            return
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
        if new_path.stat().st_size <= target.stat().st_size:
            return False                # không to hơn thì chẳng phải bản gốc
        if new_path != target:
            try:
                target.unlink(missing_ok=True)
                new_path.replace(target)
            except OSError:
                target = new_path
        if self.store.settings.get("watermark", True):
            core.remove_watermark(target)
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
