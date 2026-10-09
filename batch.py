"""
Chế độ BATCH của ImageSet — để chương trình khác điều khiển, không cần bấm gì trong giao diện.

    run.bat --batch spec.json        (hoặc:  python main.py --batch spec.json)

App mở như bình thường (cửa sổ Gemini nền + giao diện), rồi BatchRunner tự: đợi đăng nhập Gemini → tạo/cập nhật
Set + Object từ spec → xếp hàng tạo ảnh cho object CHƯA CÓ ảnh → thấy thiếu thì tạo lại (vài vòng) → ghi trạng thái
ra `status_path` → tự thoát. Dùng lại nguyên Engine/Store có sẵn, không đổi cách tạo ảnh.

spec.json:
    set_name   tên Set (mặc định ảnh lưu ở output/<set_name>/<object>_<giờ>.png)
    style      khối phong cách chung; ratio ("16:9"…); prefix/suffix tuỳ chọn
    style_ref  đường dẫn ảnh style mẫu (tuỳ chọn; thiếu thì Set không dùng ảnh mẫu)
    objects    [{"name","prompt","refs"}]  (thứ tự = thứ tự cảnh). `refs` (tuỳ chọn) = các nhân vật/bối cảnh XUẤT HIỆN trong ảnh này:
               [{"label","kind":"character"|"setting","desc","images":[đường dẫn ảnh tham khảo]}]. Engine dán các ảnh đó
               (sau ảnh style) và ghi vào prompt "image 2-3 = CHARACTER <label>" để Gemini vẽ đúng chủ thể.
    redo       [tên object] buộc tạo lại dù đã có ảnh (vd đổi prompt)
    status_path   file JSON ghi trạng thái (bắt buộc)
    retries    số vòng tạo lại phần thiếu (mặc định 2)
    login_timeout_s   chờ bạn đăng nhập Gemini (mặc định 600)
    exit_when_done    thoát app khi xong (mặc định true)
    output_dir        thư mục GỐC lưu ảnh (mặc định: cài đặt của hồ sơ) — bộ điều phối nhiều tài khoản (multi.py) đặt chung cho mọi luồng
    accounts          [id tài khoản]: từ 2 tài khoản trở lên thì `main.py --batch` chạy multi.py (nhiều luồng, mỗi tài khoản một ImageSet)
    queue_dir, lane_id   CHẾ ĐỘ KÉO VIỆC (do multi.py đặt cho từng luồng): thay vì tự tạo hết `objects`, luồng này lần lượt LẤY từng object từ hàng đợi
                      chung `queue_dir` (xem workqueue.py) cho tới khi hết — luồng nhanh làm nhiều hơn; hết hạn mức thì trả phiếu lại, thoát mã 3
    ready_timeout_s / settle_s   chờ sẵn sàng tối đa (mặc định 180s) / đợi ổn định sau khi sẵn sàng (mặc định 4s)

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
SETTLE_S = 4.0                # sau khi sẵn sàng còn đợi chừng này giây cho CPU/JS của trang yên rồi mới gửi yêu cầu đầu tiên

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
        if spec.get("output_dir"):
            from core_gemini import set_output_dir
            set_output_dir(spec["output_dir"])
        self.out_dir_for_set = out_dir_for_set or self._default_out_dir
        self.set_id = None
        self.names = [o["name"].strip() for o in spec.get("objects", [])]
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

        def emit(kind, title, body=""):
            if kind in ("error", "warn", "quota"):
                self.errors.append(f"{title}: {str(body)[:200]}")
                del self.errors[:-8]
            orig(kind, title, body)
        self.engine.emit = emit

    def _set(self):
        return self.store.get_set(self.set_id) if self.set_id else None

    def _file_of(self, obj):
        """Ảnh MỚI NHẤT còn tồn tại trên đĩa của object (hoặc None)."""
        files = [Path(f) for f in obj.get("files", []) if Path(f).exists()]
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
        files, missing = self._snapshot() if self.set_id else ({}, list(self.names))
        cur = self.engine._current_key
        cur_name = None
        if cur:
            o = self.store.get_object(cur[0], cur[1])
            cur_name = o["name"] if o else None
        data = {"state": self.state, "message": self.message, "total": len(self.names),
                "done": len(files), "missing": missing, "files": files, "errors": list(self.errors),
                "round": self.round, "current": cur_name, "updated": time.time(), "pid": os.getpid(),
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
        self.write("waiting_ready", "Đang chờ ImageSet và Gemini mở/tải xong rồi mới gửi yêu cầu tạo ảnh…")
        for key in ("ui", "gemini"):
            ev = READY.get(key)
            while ev is not None and not ev.is_set():
                if time.monotonic() > deadline:
                    return False
                self.sleep(0.5)
                self.write()
        good = 0
        while good < 2:
            if time.monotonic() > deadline:
                return False
            try:
                ok = bool(self.engine.driver.wait_ready(timeout=10).get("ok"))
            except Exception:  # noqa: BLE001 - JsTimeout/lỗi tạm: coi như chưa sẵn sàng, thử lại
                ok = False
            if ok:
                good += 1
                self.sleep(1.0)
            else:
                good = 0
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
                              use_ref=bool(spec.get("style_ref")))
        if spec.get("style_ref"):
            err = self.store.set_style_ref(self.set_id, spec["style_ref"])
            if err:
                self.errors.append(f"Ảnh style mẫu: {err}")
        else:
            self.store.clear_style_ref(self.set_id)
        res = self.store.import_objects(self.set_id, spec["objects"], on_duplicate="overwrite")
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
        """Ảnh của object được tạo từ `since` (giây) trở đi (mới nhất), hoặc None."""
        files = [Path(f) for f in (obj or {}).get("files", []) if Path(f).exists() and Path(f).stat().st_mtime >= since - 0.05]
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
            err = self.engine.enqueue(self.set_id, [obj["id"]])
            if err:
                q.fail(t, err)
                continue
            self.write("running", f"Đang tạo {t['name']} (đã tạo {made})")
            outcome = self.run_round([obj["id"]])
            if outcome != "ok":
                q.release(t)
                if outcome == "quota":
                    return self.finish("quota", f"Gemini báo hết hạn mức tạo ảnh (đã tạo {made}) — phiếu '{t['name']}' đã trả lại cho luồng khác.", 3)
                return self.finish("error", "Bị dừng giữa chừng.", 1)
            f = self._new_file(self._by_name().get(t["name"]), t0)
            if f:
                q.done(t, f)
                made += 1
            else:
                q.fail(t, "Gemini không trả ảnh cho object này")
        return self.finish("done", f"Hàng đợi đã hết — luồng này tạo {made} ảnh.", 0)

    def run(self):
        try:
            self.write("starting", "Đang khởi động Gemini…")
            if not self.wait_ready():
                return self.finish("error", "Quá thời gian chờ ImageSet/Gemini sẵn sàng (máy quá bận hoặc Gemini không tải được).", 1)
            if not self.wait_login():
                return self.finish("error", "Quá thời gian chờ đăng nhập Gemini.", 1)
            res = self.prepare_set()
            self.write("running", f"Đã nạp {len(self.names)} cảnh vào Set '{self.spec['set_name']}' "
                                  f"(thêm {res['added']}, cập nhật {res['updated']}).")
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
                    return self.finish("quota", "Gemini báo hết hạn mức tạo ảnh. Chạy lại khi hạn mức đặt lại "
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
    for key in ("set_name", "status_path", "objects"):
        if not spec.get(key):
            raise ValueError(f"spec thiếu '{key}'")
    return spec


def start_in_thread(store, engine, spec_path):
    """Chạy BatchRunner trên luồng riêng (gọi từ run_control_panel sau khi Engine khởi động xong)."""
    spec = load_spec(spec_path)
    runner = BatchRunner(store, engine, spec)
    threading.Thread(target=runner.run, daemon=True, name="batch").start()
    return runner
