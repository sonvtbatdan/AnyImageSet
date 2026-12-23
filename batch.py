"""
Chế độ BATCH của ImageSet — để chương trình khác điều khiển, không cần bấm gì trong giao diện.

    run.bat --batch spec.json        (hoặc:  python main.py --batch spec.json)

App mở như bình thường (cửa sổ Gemini nền + giao diện), rồi BatchRunner tự: đợi đăng nhập Gemini → tạo/cập nhật
Set + Object từ spec → xếp hàng tạo ảnh cho object CHƯA CÓ ảnh → thấy thiếu thì tạo lại (vài vòng) → ghi trạng thái
ra `status_path` → tự thoát. Dùng lại nguyên Engine/Store có sẵn, không đổi cách tạo ảnh.

spec.json:
    set_name   tên Set (mặc định ảnh lưu ở output/<set_name>/<object>_<giờ>.png)
    style      khối phong cách chung; ratio ("16:9"…); prefix/suffix tuỳ chọn
    motions    {tên object: mô tả chuyển động} (chỉ format "gif"); bỏ trống thì Gemini tự nhìn ảnh tĩnh rồi viết
    format     "image" (mặc định: ảnh PNG) | "gif": vẽ ẢNH TĨNH trước (theo `ratio`, refs, style; lưu <object>_<giờ>.png, đã khử watermark),
               Gemini NHÌN ảnh đó viết mô tả chuyển động (hoặc dùng `motions`), rồi ảnh sạch được đưa ngược lên chat mới ở chế độ
               "+" > Tạo hình ảnh > Định dạng GIF với prompt "tạo GIF lặp liền mạch" (~35s, ~640x360); tải <object>_<giờ>.gif cạnh ảnh tĩnh
               và khử watermark GIF. status.files trỏ tới .gif (chỉ có ảnh tĩnh thì object vẫn tính là THIẾU). Thiếu trường = "image".
    style_ref  đường dẫn ảnh style mẫu (tuỳ chọn; thiếu thì Set không dùng ảnh mẫu)
    objects    [{"name","prompt","refs"}]  (thứ tự = thứ tự cảnh). `refs` (tuỳ chọn) = các nhân vật/bối cảnh XUẤT HIỆN trong ảnh này:
               [{"label","kind":"character"|"setting","desc","images":[đường dẫn ảnh tham khảo]}]. Engine dán các ảnh đó
               (sau ảnh style) và ghi vào prompt "image 2-3 = CHARACTER <label>" để Gemini vẽ đúng chủ thể.
    stills     {tên object: đường dẫn ảnh tĩnh CÓ SẴN} (format "gif"): không vẽ ảnh tĩnh, dùng đúng ảnh này (chép vào output) rồi tạo GIF
    redo       [tên object] buộc tạo lại dù đã có ảnh (vd đổi prompt)
    status_path   file JSON ghi trạng thái (bắt buộc)
    raw        true = gửi nguyên văn prompt của object (không "Generate an image", không khối style/ratio/ghi chú ảnh tham chiếu); ảnh refs vẫn đính kèm
    transparent true = xin PNG nền trong suốt thật (cần tài khoản Pro)
    tier       "free" (mặc định) | "plus" | "pro": hạng tài khoản thấp nhất được dùng khi chạy nhiều tài khoản (gif/transparent tự đòi "pro")
    watermark  false = KHÔNG xoá watermark Gemini cho lượt batch này (chỉ đổi trong bộ nhớ, không ghi settings.json)
    retries    số vòng tạo lại phần thiếu (mặc định 2)
    login_timeout_s   chờ bạn đăng nhập Gemini (mặc định 600)
    exit_when_done    thoát app khi xong (mặc định true)
    output_dir        thư mục GỐC lưu ảnh (mặc định: cài đặt của hồ sơ) — bộ điều phối nhiều tài khoản (multi.py) đặt chung cho mọi luồng
    accounts          [id tài khoản]: từ 2 tài khoản trở lên thì `main.py --batch` chạy multi.py (nhiều luồng, mỗi tài khoản một ImageSet)
    queue_dir, lane_id   CHẾ ĐỘ KÉO VIỆC (do multi.py đặt cho từng luồng): thay vì tự tạo hết `objects`, luồng này lần lượt LẤY từng object từ hàng đợi
                      chung `queue_dir` (xem workqueue.py) cho tới khi hết — luồng nhanh làm nhiều hơn; hết hạn mức thì trả phiếu lại, thoát mã 3
    ready_timeout_s / settle_s   chờ sẵn sàng tối đa (mặc định 180s) / đợi ổn định sau khi sẵn sàng (mặc định 4s)
    prefer_flash      (chế độ hỏi chữ) true = trước MỖI câu hỏi chọn mô hình Flash (không có Flash thì Flash Lite) ở nút chọn mô hình của Gemini; không
                      chọn được thì hỏi bằng mô hình mặc định. Mô hình đã chọn nằm ở status.model {ok, chosen, why, current, options}.
    probe             "models" = CHỈ đọc danh sách mô hình (mở menu rồi đóng), không hỏi/tạo gì; kết quả ở status.probe. Dùng để chẩn đoán giao diện Gemini.
    split             CHẾ ĐỘ TÁCH ASSET (thay cho `objects`): {"source": ảnh tổng, "assets": [tên], "background": bool}; kết quả ở `<ảnh>_assets/`,
                      status.files = {tên tệp: đường dẫn}. Dùng một tài khoản (chạy kèm --profile).
    asks              CHẾ ĐỘ HỎI CHỮ (thay cho `objects`, không tạo ảnh): [{"name","prompt","images"?}] — mỗi câu hỏi mở một chat mới trên Gemini, lấy câu trả lời
                      CHỮ, ghi vào `<answers_dir>/<name>.txt` (mặc định: cạnh status_path, thư mục `<tên status>_answers`). Không cần `set_name`.
                      `images` (tuỳ chọn) = [đường dẫn ảnh] ĐÍNH KÈM câu hỏi (dán vào ô soạn thảo trước khi gửi) để Gemini nhìn ảnh rồi trả lời;
                      đính không được thì câu đó lỗi, KHÔNG hỏi thiếu ảnh. (ASK_IMAGES: AnyVideo dò chuỗi này để biết bản ImageSet có hỗ trợ.)
                      `ask_timeout_s` (mặc định 600) = chờ tối đa cho MỖI câu hỏi. status.files = {name: đường dẫn file trả lời}.

status_path (ghi nguyên tử, cập nhật ~1s/lần):
    {"state", "message", "total", "done", "missing", "files": {tên: đường dẫn ảnh mới nhất},
     "errors": [...], "round", "current", "updated", "pid"}
    state: starting | waiting_ready | waiting_login | running | done | partial | quota | error
Mã thoát: 0 done · 2 partial (còn object chưa có ảnh) · 3 quota (hết hạn mức Gemini) · 1 lỗi khác.
Hết hạn mức thì app THOÁT (không treo chờ); chạy lại batch sau — object đã có ảnh được bỏ qua.
"""

import json
import os
import threading
import time
from pathlib import Path

POLL_S = 1.0
IDLE_CONFIRM = 3              # số lần thăm dò liên tiếp thấy rảnh mới coi là xong 1 vòng
PENDING_FULL_WAIT_S = 120     # chờ tối đa bấy nhiêu giây cho việc tải ngầm bản gốc rồi vẫn thoát
LOGIN_POLL_S = 5.0
READY_TIMEOUT_S = 180         # tối đa chờ ImageSet + Gemini nạp xong (máy bận thì trang nạp rất chậm)
RELOAD_AFTER_S = 50.0         # trang Gemini không sẵn sàng liền chừng này giây thì nạp lại trang (tối đa MAX_RELOADS lần trong READY_TIMEOUT_S)
MAX_RELOADS = 2
SETTLE_S = 4.0               # sau khi sẵn sàng còn đợi chừng này giây cho CPU/JS của trang yên rồi mới gửi yêu cầu đầu tiên

# Do main.py gắn vào sự kiện `loaded` của 2 cửa sổ. None/không đặt (vd khi test) = coi như đã sẵn sàng.
READY = {"ui": threading.Event(), "gemini": threading.Event()}


class BatchRunner:
    def __init__(self, store, engine, spec, out_dir_for_set=None, sleep=time.sleep, exit_fn=os._exit):
        self.store = store
        self.engine = engine
        self.spec = spec
        self.sleep = sleep
        self.exit_fn = exit_fn
        self.status_path = Path(spec["status_path"])
        if "watermark" in spec:
            store.settings["watermark"] = bool(spec["watermark"])
        if spec.get("output_dir"):
            from core_gemini import set_output_dir
            set_output_dir(spec["output_dir"])
        self.out_dir_for_set = out_dir_for_set or self._default_out_dir
        self.set_id = None
        self.asks = [a for a in spec.get("asks", []) if (a.get("prompt") or "").strip()]
        self.names = [x["name"].strip() for x in (self.asks or spec.get("objects", []))]
        self.answers = {}                  # chế độ hỏi chữ: {tên: đường dẫn file trả lời}
        self.errors = []
        self.round = 0
        self.state = "starting"
        self.message = ""
        self._wrap_emit()

    # --------------------------------------------------------------- tiện ích
    @staticmethod
    def _default_out_dir(set_name):
        from core_gemini import get_output_dir, safe_name
        return get_output_dir() / safe_name(set_name)

    def _wrap_emit(self):
        """Ghi lại thông báo lỗi/cảnh báo của Engine (giao diện vẫn nhận bình thường)."""
        orig = self.engine.emit

        def emit(kind, title, body="", **extra):
            if kind in ("error", "warn", "quota"):
                self.errors.append(f"{title}: {str(body)[:200]}")
                del self.errors[:-8]
            if kind == "split_done":
                self.split_folder = extra.get("path")
            orig(kind, title, body, **extra)
        self.engine.emit = emit

    def _set(self):
        return self.store.get_set(self.set_id) if self.set_id else None

    def _file_of(self, obj):
        """File MỚI NHẤT còn tồn tại trên đĩa của object (hoặc None)."""
        files = [Path(f) for f in obj.get("files", []) if Path(f).exists()]
        fmt = self.spec.get("format")
        if fmt == "gif":                                     # GIF: ảnh tĩnh trung gian không tính là xong
            files = [f for f in files if f.suffix.lower() == ".gif"]
        elif fmt == "video":                                 # Video Veo/Flow: chỉ tính file .mp4
            files = [f for f in files if f.suffix.lower() == ".mp4"]
        return max(files, key=lambda p: p.stat().st_mtime) if files else None

    def _by_name(self):
        s = self._set()
        return {o["name"].strip(): o for o in s["objects"]} if s else {}

    def _snapshot(self):
        objs = self._by_name()
        files = {}
        for n in self.names:
            o = objs.get(n)
            f = self._file_of(o) if o else None
            if f:
                files[n] = str(f)
        missing = [n for n in self.names if n not in files]
        return files, missing

    def write(self, state=None, message=None, **extra):
        self.state = state or self.state
        if message is not None:
            self.message = message
        if self.asks:
            files = {n: p for n, p in self.answers.items() if Path(p).exists()}
            missing = [n for n in self.names if n not in files]
        else:
            files, missing = self._snapshot() if self.set_id else ({}, list(self.names))
        cur = self.engine._current_key
        cur_name = None
        if cur:
            o = self.store.get_object(cur[0], cur[1])
            cur_name = o["name"] if o else None
        data = {"state": self.state, "message": self.message, "total": len(self.names),
                "done": len(files), "missing": missing, "files": files, "errors": list(self.errors),
                "round": self.round, "current": cur_name, "updated": time.time(), "pid": os.getpid(),
                "model": getattr(self.engine, "model_info", None),
                "probe": getattr(self, "probe_info", None),
                **extra}
        tmp = self.status_path.with_name(self.status_path.name + ".tmp")
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        # Windows: chương trình điều khiển đang mở file trạng thái để đọc thì os.replace báo WinError 5 (Access denied) trong tích tắc.
        # Thử lại vài lần; vẫn không được thì BỎ QUA lần cập nhật này (~1s sau có lần kế) chứ không để lỗi làm sập cả batch.
        for attempt in range(25):
            try:
                os.replace(tmp, self.status_path)
                return
            except PermissionError:
                time.sleep(0.04)
        self.errors.append("Không ghi được file trạng thái (bị khoá), bỏ qua một lần cập nhật.")
        del self.errors[:-8]

    def finish(self, state, message, code):
        self.write(state, message)
        self.sleep(1.0)
        self.exit_fn(code)

    # ---------------------------------------------------------------- các bước
    def wait_ready(self) -> bool:
        """Chỉ gửi yêu cầu tạo ảnh khi app THỰC SỰ sẵn sàng: (1) cửa sổ giao diện + cửa sổ Gemini đều đã nạp xong trang,
        (2) trang Gemini có ô nhập và phản hồi JS 2 lần liên tiếp, (3) đã yên thêm SETTLE_S giây. Gửi ngay lúc app đang
        mở/đang nạp Gemini (nhất là khi máy bận) làm cả 2 cửa sổ 'not responding'."""
        timeout = float(self.spec.get("ready_timeout_s", READY_TIMEOUT_S))
        settle = float(self.spec.get("settle_s", SETTLE_S))
        deadline = time.monotonic() + timeout
        self.write("waiting_ready", "Đang chờ AnyImageSet và Gemini mở/tải xong rồi mới gửi yêu cầu tạo ảnh…")
        for key in ("ui", "gemini"):
            ev = READY.get(key)
            while ev is not None and not ev.is_set():
                if time.monotonic() > deadline:
                    return False
                self.sleep(0.5)
                self.write()
        good = 0
        stuck_since = time.monotonic()
        reloads = 0
        while good < 2:
            if time.monotonic() > deadline:
                return False
            try:
                ok = bool(self.engine.driver.wait_ready(timeout=10).get("ok"))
            except Exception:  # noqa: BLE001 - JsTimeout/lỗi tạm: coi như chưa sẵn sàng, thử lại
                ok = False
            if ok:
                good += 1
                stuck_since = time.monotonic()
                self.sleep(1.0)
            else:
                good = 0
                if time.monotonic() - stuck_since > RELOAD_AFTER_S and reloads < MAX_RELOADS:
                    # trang treo/kẹt thì chờ thêm cũng vô ích: nạp lại (bằng location.href, KHÔNG load_url — xem gemini_driver.new_chat)
                    reloads += 1
                    stuck_since = time.monotonic()
                    self.write("waiting_ready", f"Trang Gemini không phản hồi quá {RELOAD_AFTER_S:g}s → nạp lại trang (lần {reloads}/{MAX_RELOADS})…")
                    try:
                        self.engine.driver.reload_page()
                    except Exception:  # noqa: BLE001
                        pass
                    self.sleep(3.0)
                    continue
                self.write("waiting_ready", "Trang Gemini chưa sẵn sàng (đang tải hoặc máy đang bận), chờ thêm…")
                self.sleep(2.0)
        self.write("waiting_ready", f"Đã sẵn sàng, đợi thêm {settle:g}s cho ổn định rồi mới gửi yêu cầu…")
        self.sleep(settle)
        return True

    def wait_login(self):
        """Gemini chưa đăng nhập thì để cửa sổ Gemini hiện ra và đợi bạn đăng nhập (tự ẩn khi xong)."""
        if self.engine.logged_in:
            return True
        timeout = float(self.spec.get("login_timeout_s", 600))
        self.write("waiting_login", "Chưa đăng nhập Gemini — hãy đăng nhập Google ở cửa sổ 'Gemini (nền)'. "
                                    "App sẽ tự chạy tiếp ngay khi đăng nhập xong.")
        try:
            self.engine.show_gemini()
        except Exception:  # noqa: BLE001
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                info = self.engine.driver.check_login()
            except Exception:  # noqa: BLE001
                info = {}
            if info.get("logged_in"):
                self.engine.logged_in = True
                _write_login(True)
                try:
                    self.engine.hide_gemini()
                except Exception:  # noqa: BLE001
                    pass
                return True
            self.sleep(LOGIN_POLL_S)
            self.write()
        return False

    def prepare_set(self):
        spec = self.spec
        name = spec["set_name"].strip()
        found = next((s for s in self.store.sets if s["name"].casefold() == name.casefold()), None)
        s = found or self.store.create_set(name)
        self.set_id = s["id"]
        self.store.update_set(self.set_id, style=spec.get("style", ""), ratio=spec.get("ratio", "16:9"),
                              prefix=spec.get("prefix", ""), suffix=spec.get("suffix", ""),
                              format=spec.get("format") or "image",
                              video_model=spec.get("video_model") or "veo",
                              raw=bool(spec.get("raw")),
                              transparent=bool(spec.get("transparent")),
                              use_ref=bool(spec.get("style_ref")))
        if spec.get("style_ref"):
            err = self.store.set_style_ref(self.set_id, spec["style_ref"])
            if err:
                self.errors.append(f"Ảnh style mẫu: {err}")
        else:
            self.store.clear_style_ref(self.set_id)
        res = self.store.import_objects(self.set_id, spec["objects"], on_duplicate="overwrite")
        self.engine.motion_hints = dict(spec.get("motions") or {})
        self.engine.provided_stills = dict(spec.get("stills") or {})
        self.attach_subject_refs()
        return res

    def attach_subject_refs(self):
        """Ảnh tham khảo nhân vật/bối cảnh của TỪNG object (spec: objects[].refs) -> engine.subject_refs theo id object. Engine dán
        các ảnh đó (sau ảnh style) và ghi chú thứ tự ảnh vào prompt. Object không có `refs` thì vẽ như cũ."""
        by_name = self._by_name()
        refs = {}
        for it in self.spec.get("objects", []):
            lst = [r for r in (it.get("refs") or []) if r.get("images")]
            o = by_name.get((it.get("name") or "").strip())
            if lst and o:
                refs[o["id"]] = lst
        self.engine.subject_refs = refs
        return refs

    def todo_ids(self, names=None):
        objs = self._by_name()
        redo = {n.strip() for n in self.spec.get("redo", []) if round_zero(self.round)}
        ids = []
        for n in (names if names is not None else self.names):
            o = objs.get(n)
            if o is None:
                continue
            if self._file_of(o) is None or n in redo:
                ids.append(o["id"])
        return ids

    def run_round(self, ids):
        """Xếp ids vào Engine rồi đợi hàng đợi cạn. Trả về 'ok' | 'quota' | 'stopped'."""
        err = self.engine.enqueue(self.set_id, ids)
        if err:
            raise RuntimeError(err)
        idle = 0
        pending_since = None
        while True:
            self.sleep(POLL_S)
            if not self.engine.resume_event.is_set():       # Engine tự tạm dừng = hết hạn mức
                return "quota"
            e = self.engine
            busy = (not e.job_queue.empty()) or e.busy or e._current_key is not None
            if busy:
                idle, pending_since = 0, None
                self.write("running", f"Vòng {self.round}: đang tạo ảnh ({e.status})")
                continue
            if e.pending_full:                               # còn tải ngầm bản gốc: chờ có hạn
                pending_since = pending_since or time.monotonic()
                if time.monotonic() - pending_since < PENDING_FULL_WAIT_S:
                    self.write("running", f"Vòng {self.round}: đang tải bản gốc ngầm ({len(e.pending_full)} ảnh)")
                    continue
            idle += 1
            if idle >= IDLE_CONFIRM:
                return "ok"

    def _new_file(self, obj, since):
        """File của object được tạo từ `since` (giây) trở đi (mới nhất), hoặc None."""
        fmt = self.spec.get("format")
        want_ext = ".gif" if fmt == "gif" else (".mp4" if fmt == "video" else None)
        files = [Path(f) for f in (obj or {}).get("files", [])
                 if Path(f).exists() and Path(f).stat().st_mtime >= since - 0.05
                 and (want_ext is None or Path(f).suffix.lower() == want_ext)]
        return max(files, key=lambda p: p.stat().st_mtime) if files else None

    def run_pull(self):
        """Kéo việc từ hàng đợi chung: lấy phiếu → tạo ảnh object đó (luôn tạo MỚI) → ghi done/fail → lấy phiếu tiếp; hết việc thì thoát.
        Hết hạn mức: trả phiếu đang làm về hàng đợi cho luồng khác rồi thoát mã 3."""
        import workqueue as WQ
        q = WQ.WorkQueue(self.spec["queue_dir"])
        lane = str(self.spec.get("lane_id") or "main")
        made = 0
        self.round = 1
        self.write("running", "Sẵn sàng nhận việc từ hàng đợi chung…")
        while not q.is_closed():
            t = q.claim(lane)
            if t is None:
                if q.resolved() or q.stuck(lane):
                    break
                self.write("running", f"Chờ việc từ hàng đợi chung… (đã tạo {made})")
                self.sleep(2.0)
                continue
            if t.get("obj"):                                  # phiếu thêm giữa chừng (cảnh sửa/vẽ lại): nạp prompt + ảnh tham khảo mới trước khi vẽ
                self.store.import_objects(self.set_id, [t["obj"]], on_duplicate="overwrite")
                self.spec["objects"] = [o for o in self.spec["objects"] if (o.get("name") or "").strip() != t["name"]] + [t["obj"]]
                self.attach_subject_refs()
            obj = self._by_name().get(t["name"])
            if obj is None:
                q.fail(t, "không có object này trong Set")
                continue
            t0 = time.time()
            self.write("running", f"Đang tạo {t['name']} (đã tạo {made})")
            try:
                outcome = self.run_round([obj["id"]])        # run_round tự xếp hàng — KHÔNG enqueue trước ở đây (sẽ vẽ trùng 2 lần)
            except RuntimeError as exc:
                q.fail(t, str(exc))
                continue
            if outcome != "ok":
                q.release(t)
                if outcome == "quota":
                    why = getattr(self.engine, "pause_reason", None) or "Gemini báo hết hạn mức tạo ảnh"
                    return self.finish("quota", f"{why} (đã tạo {made}) — phiếu '{t['name']}' đã trả lại cho luồng khác.", 3)
                return self.finish("error", "Bị dừng giữa chừng.", 1)
            f = self._new_file(self._by_name().get(t["name"]), t0)
            if f:
                q.done(t, f)
                made += 1
            else:
                q.fail(t, "Gemini không trả ảnh cho object này")
        return self.finish("done", f"Hàng đợi đã hết — luồng này tạo {made} ảnh.", 0)

    def answers_dir(self) -> Path:
        d = self.spec.get("answers_dir")
        return Path(d) if d else self.status_path.with_name(self.status_path.stem + "_answers")

    def run_asks(self):
        """Chế độ hỏi chữ: lần lượt gửi từng câu hỏi vào MỘT chat mới của Gemini rồi ghi câu trả lời ra file. Mỗi câu thử lại tối đa
        `ask_retries` (mặc định 1) lần khi lỗi tạm; hết hạn mức -> thoát mã 3; câu nào vẫn lỗi -> partial (mã 2)."""
        from engine import looks_like_quota
        d = self.answers_dir()
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.txt"):                       # câu trả lời của lượt trước không được lẫn vào lượt này
            old.unlink(missing_ok=True)
        timeout = float(self.spec.get("ask_timeout_s", 600))
        tries = 1 + int(self.spec.get("ask_retries", 1))
        failed = []
        for i, a in enumerate(self.asks, 1):
            name = a["name"].strip()
            text, err = "", ""
            for attempt in range(1, tries + 1):
                self.round = attempt
                self.write("running", f"Hỏi Gemini {i}/{len(self.asks)}: {name}" + (f" (lần {attempt})" if attempt > 1 else ""))
                try:
                    extra = {"prefer_flash": True} if self.spec.get("prefer_flash") else {}
                    if a.get("images"):
                        extra["images"] = [str(x) for x in a["images"]]
                    res = self.engine._ask_text(a["prompt"], timeout=timeout, **extra) or {}
                except Exception as exc:  # noqa: BLE001 - JsTimeout/lỗi tạm
                    res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                text = (res.get("text") or "").strip()
                if res.get("ok") and text:
                    err = ""
                    break
                err = str(res.get("error") or "Gemini trả lời rỗng")
                if looks_like_quota(text):
                    self.errors.append(f"{name}: {text[:200]}")
                    return self.finish("quota", f"Gemini báo hết hạn mức (đã trả lời {len(self.answers)}/{len(self.asks)} câu): {text[:160]}", 3)
                self.errors.append(f"{name}: {err}"[:240])
                del self.errors[:-8]
                self.sleep(2.0)
            if err:
                failed.append(name)
                continue
            path = d / f"{name}.txt"
            path.write_text(text, encoding="utf-8")
            self.answers[name] = str(path)
            self.write("running", f"Đã có câu trả lời {len(self.answers)}/{len(self.asks)}")
        if not failed:
            return self.finish("done", f"Đã có đủ {len(self.answers)}/{len(self.asks)} câu trả lời.", 0)
        return self.finish("partial", f"Còn thiếu {len(failed)} câu trả lời: " + ", ".join(failed[:8]), 2)

    def run_split(self):
        """Chế độ TÁCH ASSET: spec.split = {"source": ảnh tổng, "assets": [tên...], "background": bool}. Kết quả ở thư mục
        `<ảnh>_assets` cạnh ảnh gốc; status.files = {tên tệp: đường dẫn}, status.folder. Thiếu ảnh -> partial (mã 2)."""
        sp = self.spec["split"]
        assets = [str(a).strip() for a in sp.get("assets", []) if str(a).strip()]
        expected = len(assets) + bool(sp.get("background"))
        self.names = assets
        self.split_folder = None
        self.engine.enqueue_split(sp["source"], assets, bool(sp.get("background")))
        idle = 0
        while idle < IDLE_CONFIRM:
            self.sleep(POLL_S)
            if not self.engine.resume_event.is_set():
                return self.finish("quota", "Gemini báo hết hạn mức.", 3)
            e = self.engine
            busy = (not e.job_queue.empty()) or e.busy or e._current_key is not None
            idle = 0 if busy else idle + 1
            if busy:
                self.write("running", f"Đang tách asset ({e.status})")
        folder = Path(self.split_folder) if self.split_folder else None
        src = Path(sp["source"]).name
        files = {f.name: str(f) for f in sorted(folder.iterdir())
                 if f.is_file() and f.name != src and not f.name.startswith("_")} if folder and folder.exists() else {}
        self.answers = files
        self.asks = [{"name": n} for n in files]          # để write() báo files theo self.answers
        self.names = list(files) + [f"thiếu {i}" for i in range(max(0, expected - len(files)))]
        if not files:
            return self.finish("error", "Gemini không trả ảnh asset nào." + (f" {self.errors[-1]}" if self.errors else ""), 1)
        if len(files) < expected:
            return self.finish("partial", f"Tách được {len(files)}/{expected} ảnh.", 2)
        return self.finish("done", f"Tách xong {len(files)} ảnh.", 0)

    def run(self):
        try:
            self.write("starting", "Đang khởi động Gemini…")
            if not self.wait_ready():
                return self.finish("error", "Quá thời gian chờ AnyImageSet/Gemini sẵn sàng (máy quá bận hoặc Gemini không tải được).", 1)
            if not self.wait_login():
                return self.finish("error", "Quá thời gian chờ đăng nhập Gemini.", 1)
            if self.spec.get("probe") == "select":                # thử CHỌN Flash (không hỏi gì), rồi đọc lại nút để xác nhận
                info = self.engine.driver.select_model()
                after = self.engine.driver.list_models()
                self.probe_info = {"select": info, "after": after.get("current")}
                return self.finish("done" if info.get("ok") else "error", f"Chọn mô hình: {info.get('chosen') or info.get('error')} → nút hiện: {after.get('current')}", 0 if info.get("ok") else 1)
            if self.spec.get("probe") == "models":                # chỉ đọc danh sách mô hình của nút chọn mô hình, không gửi câu hỏi nào
                info = self.engine.driver.list_models()
                self.probe_info = info
                self.write("done" if info.get("ok") else "error", "Đã đọc danh sách mô hình." if info.get("ok") else f"Không đọc được: {info.get('error')}",
                           probe=info)
                return self.finish("done" if info.get("ok") else "error", self.message, 0 if info.get("ok") else 1)
            if self.asks:
                return self.run_asks()
            if self.spec.get("split"):
                return self.run_split()
            if self.spec.get("probe") == "ui":                    # chẩn đoán: chat mới, lần lượt bấm spec.steps [[regex, scope], …], dump giao diện sau mỗi bước (không gửi gì)
                d = self.engine.driver
                d.new_chat()
                if self.spec.get("images"):                       # đính ảnh trước khi dò (giống luồng GIF thật)
                    from PIL import Image
                    self.engine._paste_ref_images([Image.open(x).convert("RGB") for x in self.spec["images"]])
                    self.sleep(3)
                log = [{"step": "start", **d.ui_dump()}]
                self.probe_info = log
                for st in self.spec.get("steps", []):
                    pat, scope, real = ((st + [self.spec.get("real")])[:3] if isinstance(st, list) else [st, "any", self.spec.get("real")])
                    res = d.ui_click(pat, scope, real=bool(real))
                    self.sleep(1.5)
                    log.append({"step": pat, "click": res, **d.ui_dump()})
                self.write("done", "Xong dò giao diện.", probe=log)
                return self.finish("done", self.message, 0)
            if self.spec.get("probe") == "gifclick":            # chẩn đoán: mở lại chat cũ, bấm "Tạo ảnh động", ghi diễn biến mỗi vài giây
                import gemini_driver as G
                d = self.engine.driver
                opened = d.open_chat(self.spec["chat"])
                log = [{"opened": opened}]
                self.probe_info = log
                click = d._js(G.CLICK_ANIMATE_JS, timeout=30)
                log.append({"click": click})
                t0 = time.time()
                while time.time() - t0 < float(self.spec.get("probe_wait_s", 150)):
                    self.sleep(5.0)
                    snap = d._js(G.PROBE_AFTER_ANIMATE_JS, timeout=30)
                    snap["t"] = round(time.time() - t0)
                    log.append(snap)
                    self.write("running", f"gifclick t={snap['t']}s", probe=log)
                    if snap.get("gifReady"):
                        break
                self.write("done", "Xong chẩn đoán bấm Tạo ảnh động.", probe=log)
                return self.finish("done", self.message, 0)
            res = self.prepare_set()
            self.write("running", f"Đã nạp {len(self.names)} cảnh vào Set '{self.spec['set_name']}' "
                                  f"(thêm {res['added']}, cập nhật {res['updated']}).")
            if self.spec.get("probe") == "gifdiag":               # chẩn đoán bước GIF: từng bước dán/chọn/gửi rồi ghi trạng thái trang mỗi 10s
                import gemini_driver as G
                from PIL import Image
                d = self.engine.driver
                log = []
                self.probe_info = log
                def snap(tag):
                    st = d._js(G.PROBE_AFTER_ANIMATE_JS, timeout=30)
                    st["tag"] = tag
                    st["composer"] = [f"{x['tag']}|{x['aria']}|{x['text']}" for x in d.ui_dump().get("composer", []) if x["r"][0] > 330]
                    st["responses"] = d.count_responses()
                    log.append(st)
                    self.write("running", f"gifdiag {tag}", probe=log)
                d.new_chat()
                if self.spec.get("mode"):
                    log.append({"mode_open": d.ui_click("Mở công cụ chọn chế độ", "composer", real=True)})
                    self.sleep(1.2)
                    log.append({"mode_pick": d.ui_click(self.spec["mode"], "composer", real=True)})
                    self.sleep(1.5)
                with Image.open(self.spec["still"]) as raw:
                    pic = raw.convert("RGB")
                pic.thumbnail((1280, 1280))
                log.append({"paste": self.engine._paste_ref_images([pic])})
                self.sleep(2.0)
                snap("after_paste")
                log.append({"tool": d.select_gif_tool()})
                snap("after_tool")
                prev = d.count_responses()
                log.append({"send": d.send(self.spec.get("gif_prompt") or "Animate this exact image into a short seamless looping GIF. Static camera; gentle motion of water and smoke; no text.")})
                for i in range(int(self.spec.get("probe_wait_s", 150)) // 10):
                    self.sleep(10.0)
                    snap(f"t{(i + 1) * 10}")
                    if log[-1].get("gifReady") or (log[-1].get("busy") == "false" and log[-1].get("text")):
                        break
                self.write("done", "Xong gifdiag.", probe=log)
                return self.finish("done", self.message, 0)
            if self.spec.get("probe") == "gifonly":               # chạy RIÊNG bước GIF cho ảnh tĩnh có sẵn spec["still"] (không vẽ lại ảnh tĩnh)
                import engine as E
                obj = self._by_name()[self.names[0]]
                gif = self.engine._animate_and_save(E.Job(self._set(), obj), Path(self.spec["still"]), "")
                self.probe_info = {"gif": str(gif) if gif else None}
                return self.finish("done" if gif else "error", f"GIF: {gif}", 0 if gif else 1)
            if self.spec.get("probe") == "gifbtn":                # chẩn đoán: tạo 1 ảnh tĩnh rồi liệt kê các nút/nhãn quanh ảnh (tìm nút GIF)
                self.run_round(self.todo_ids(None))
                import gemini_driver as G
                info = self.engine.driver._js(G.PROBE_GIF_BUTTON_JS, timeout=40)
                self.probe_info = info
                self.write("done", "Đã đọc các nút quanh ảnh.", probe=info)
                return self.finish("done", self.message, 0)
            if self.spec.get("queue_dir"):
                return self.run_pull()
            retries = int(self.spec.get("retries", 2))
            names = None
            for self.round in range(1, retries + 2):
                ids = self.todo_ids(names)
                if not ids:
                    break
                self.write("running", f"Vòng {self.round}: tạo {len(ids)} ảnh…")
                outcome = self.run_round(ids)
                if outcome == "quota":
                    return self.finish("quota", getattr(self.engine, "pause_reason", None) or "Gemini báo hết hạn mức tạo ảnh. Chạy lại khi hạn mức đặt lại "
                                                "(hoặc đổi tài khoản Google) — ảnh đã có được giữ.", 3)
                names = [n for n in self.names if n not in self._snapshot()[0]]   # vòng sau chỉ phần thiếu
                if not names:
                    break
            files, missing = self._snapshot()
            if not missing:
                return self.finish("done", f"Đã có đủ {len(files)}/{len(self.names)} ảnh.", 0)
            return self.finish("partial", f"Còn thiếu {len(missing)} ảnh sau {self.round} vòng: "
                                          + ", ".join(missing[:8]) + (" …" if len(missing) > 8 else ""), 2)
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - mọi lỗi lạ phải thành trạng thái đọc được
            self.errors.append(f"{type(exc).__name__}: {exc}")
            return self.finish("error", f"Lỗi: {exc}", 1)


def _write_login(ok: bool):
    try:
        import accounts
        accounts.write_login_state(ok)
    except Exception:  # noqa: BLE001 - ghi trạng thái chỉ để hiển thị, không được làm hỏng batch
        pass


def round_zero(round_no):
    """`redo` chỉ áp dụng ở vòng đầu (các vòng sau chỉ tạo phần còn thiếu, tránh vẽ lại liên tục)."""
    return round_no <= 1


def load_spec(path):
    spec = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for key in (("status_path",) if spec.get("probe") in ("models", "select", "gifclick", "ui") else ("status_path", "asks") if spec.get("asks") else ("status_path", "split") if spec.get("split") else ("set_name", "status_path", "objects")):
        if not spec.get(key):
            raise ValueError(f"spec thiếu '{key}'")
    return spec


def start_in_thread(store, engine, spec_path):
    """Chạy BatchRunner trên luồng riêng (gọi từ run_control_panel sau khi Engine khởi động xong)."""
    spec = load_spec(spec_path)
    runner = BatchRunner(store, engine, spec)
    threading.Thread(target=runner.run, daemon=True, name="batch").start()
    return runner
