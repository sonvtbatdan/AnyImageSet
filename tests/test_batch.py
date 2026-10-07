"""Chạy:  python tests/test_batch.py   (từ thư mục ImageSet, bằng .venv)

Kiểm tra batch.py với Engine GIẢ (không cần Gemini): tạo Set/Object từ spec, tạo ảnh, tự tạo lại phần thiếu,
hết hạn mức -> thoát mã 3 rồi chạy lại chỉ tạo phần thiếu, chờ đăng nhập, redo, file trạng thái."""

import json
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import batch as B  # noqa: E402
import store as S  # noqa: E402

ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


class Exit(SystemExit):
    pass


def exit_fn(code):
    raise Exit(code)


class FakeEngine:
    """Mô phỏng đúng phần giao diện của Engine mà BatchRunner dùng."""

    def __init__(self, store, out_dir, fail_times=None, quota_after=None, logged_in=True, login_after=None, ready_after=0.0):
        self.store = store
        self.out_dir = out_dir
        self.fail_times = fail_times or {}
        self.quota_after = quota_after
        self.logged_in = logged_in
        self._login_ready_at = time.monotonic() + login_after if login_after is not None else None
        self.job_queue = queue.Queue()
        self.busy = False
        self._current_key = None
        self.pending_full = []
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.status = "ok"
        self.attempts = {}
        self.generated = 0
        self.emitted = []
        self.shown = self.hidden = 0
        self._ready_at = time.monotonic() + ready_after
        self.ready_calls = []
        self.enqueue_at = None
        self.driver = SimpleNamespace(check_login=self._check_login, wait_ready=self._wait_ready)
        threading.Thread(target=self._worker, daemon=True).start()

    def _wait_ready(self, timeout=40):
        ok = time.monotonic() >= self._ready_at
        self.ready_calls.append(ok)
        return {"ok": ok}

    def _check_login(self):
        return {"logged_in": self._login_ready_at is not None and time.monotonic() >= self._login_ready_at}

    def emit(self, kind, title, body=""):
        self.emitted.append((kind, title, body))

    def show_gemini(self):
        self.shown += 1

    def hide_gemini(self):
        self.hidden += 1

    def enqueue(self, set_id, obj_ids):
        self.enqueue_at = self.enqueue_at or time.monotonic()
        s = self.store.get_set(set_id)
        objs = [o for o in s["objects"] if o["id"] in set(obj_ids)]
        if not objs:
            return "Tick ít nhất 1 object."
        for o in objs:
            self.job_queue.put((set_id, o["id"], o["name"]))
        return ""

    def _worker(self):
        while True:
            job = self.job_queue.get()
            while not self.resume_event.wait(timeout=0.05):
                pass
            set_id, obj_id, name = job
            self._current_key = (set_id, obj_id)
            self.busy = True
            try:
                time.sleep(0.03)
                self.attempts[name] = self.attempts.get(name, 0) + 1
                if self.quota_after is not None and self.generated >= self.quota_after:
                    self.job_queue.put(job)             # Engine thật xếp lại job rồi tạm dừng
                    self.resume_event.clear()
                    self.emit("quota", "Hết hạn mức tạo ảnh", "limit resets tomorrow")
                    continue
                if self.attempts[name] <= self.fail_times.get(name, 0):
                    self.emit("error", "Tạo ảnh lỗi", f"{name}: NO_IMAGE_IN_RESPONSE")
                    continue
                self.out_dir.mkdir(parents=True, exist_ok=True)
                path = self.out_dir / f"{name}_{self.attempts[name]}_{time.time_ns()}.png"
                Image.new("RGB", (32, 18), (10, 20, 30)).save(path)
                self.store.add_file(set_id, obj_id, path)
                self.generated += 1
            finally:
                self._current_key = None
                if self.job_queue.empty():
                    self.busy = False


def fresh_store():
    tmp = Path(tempfile.mkdtemp(prefix="imageset_batch_"))
    S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = tmp / "sets.json", tmp / "settings.json", tmp / "refs"
    return S.Store(), tmp


def make_spec(tmp, n=5, **kw):
    spec = {"set_name": "Dự án thử", "style": "painterly noir", "ratio": "16:9",
            "objects": [{"name": f"scene_{i:03d}", "prompt": f"cảnh số {i}: a stone fort at night"} for i in range(1, n + 1)],
            "status_path": str(tmp / "status.json"), "retries": 2}
    spec.update(kw)
    return spec


def status(tmp):
    return json.loads((tmp / "status.json").read_text(encoding="utf-8"))


B.READY["ui"].set(); B.READY["gemini"].set()


def run(store, engine, spec, tmp):
    spec.setdefault("settle_s", 0.0)
    r = B.BatchRunner(store, engine, spec, out_dir_for_set=lambda n: tmp / "out", sleep=lambda s: time.sleep(min(s, 0.02)),
                      exit_fn=exit_fn)
    try:
        r.run()
    except Exit as e:
        return r, e.code
    return r, None


# (1) mọi thứ suôn sẻ
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out")
r, code = run(store, eng, make_spec(tmp), tmp)
st = status(tmp)
check(code == 0 and st["state"] == "done" and st["done"] == 5 and st["missing"] == [], f"suôn sẻ: mã {code}, {st['done']}/{st['total']}, {st['message']}")
s = store.sets[0]
check(s["name"] == "Dự án thử" and s["ratio"] == "16:9" and s["style"] == "painterly noir" and not s["use_ref"], "Set tạo đúng style/tỉ lệ 16:9, không dùng ảnh mẫu")
check([o["name"] for o in s["objects"]] == [f"scene_{i:03d}" for i in range(1, 6)], "Object đúng thứ tự cảnh")
check(set(st["files"]) == {f"scene_{i:03d}" for i in range(1, 6)} and all(Path(p).exists() for p in st["files"].values()), "status.files trỏ tới ảnh có thật")
check(st["pid"] and st["updated"], "status có pid + thời điểm cập nhật")

# (2) 1 ảnh lỗi lần đầu -> vòng 2 tạo lại
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", fail_times={"scene_002": 1})
r, code = run(store, eng, make_spec(tmp, n=3), tmp)
st = status(tmp)
check(code == 0 and st["done"] == 3 and eng.attempts["scene_002"] == 2 and eng.attempts["scene_001"] == 1, f"tự tạo lại ảnh thiếu: thử scene_002 {eng.attempts['scene_002']} lần, scene_001 chỉ {eng.attempts['scene_001']} lần")
check(st["round"] == 2, f"mất {st['round']} vòng")

# (3) 1 ảnh luôn lỗi -> partial sau đủ vòng
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", fail_times={"scene_003": 99})
r, code = run(store, eng, make_spec(tmp, n=4, retries=2), tmp)
st = status(tmp)
check(code == 2 and st["state"] == "partial" and st["missing"] == ["scene_003"], f"luôn lỗi: partial, thiếu {st['missing']}")
check(eng.attempts["scene_003"] == 3 and any("NO_IMAGE" in e for e in st["errors"]), f"đã thử {eng.attempts['scene_003']} lần (1 + 2 lần tạo lại) và ghi lỗi vào status")

# (4) hết hạn mức -> thoát mã 3, chạy lại chỉ tạo phần thiếu
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", quota_after=2)
r, code = run(store, eng, make_spec(tmp, n=5), tmp)
st = status(tmp)
check(code == 3 and st["state"] == "quota" and st["done"] == 2, f"hết hạn mức: mã {code}, giữ {st['done']} ảnh đã có")
eng2 = FakeEngine(store, tmp / "out")
r, code = run(store, eng2, make_spec(tmp, n=5), tmp)
st = status(tmp)
check(code == 0 and st["done"] == 5 and eng2.generated == 3, f"chạy lại: chỉ tạo {eng2.generated} ảnh còn thiếu (không vẽ lại 2 ảnh đã có)")
check(len(store.sets) == 1, "dùng lại đúng Set cũ, không tạo Set trùng")

# (5) redo buộc tạo lại
eng3 = FakeEngine(store, tmp / "out")
r, code = run(store, eng3, make_spec(tmp, n=5, redo=["scene_002"]), tmp)
check(code == 0 and eng3.generated == 1 and list(eng3.attempts) == ["scene_002"], f"redo: chỉ vẽ lại scene_002 ({list(eng3.attempts)})")
check(len(store.sets[0]["objects"][1]["files"]) == 2, "ảnh cũ được giữ, ảnh mới thêm vào (status.files lấy ảnh mới nhất)")

# (6) chờ đăng nhập
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", logged_in=False, login_after=0.3)
r, code = run(store, eng, make_spec(tmp, n=2), tmp)
check(code == 0 and eng.shown == 1 and eng.hidden == 1, f"chờ đăng nhập: hiện cửa sổ Gemini 1 lần, tự ẩn sau khi đăng nhập ({eng.shown}/{eng.hidden})")
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", logged_in=False, login_after=None)
r, code = run(store, eng, make_spec(tmp, n=2, login_timeout_s=0.2), tmp)
check(code == 1 and status(tmp)["state"] == "error" and "đăng nhập" in status(tmp)["message"], "quá hạn chờ đăng nhập -> error, mã 1")


# (8) ảnh style mẫu: spec có style_ref -> Set dùng ảnh mẫu (chép vào refs/), bỏ đi thì Set thôi dùng
store, tmp = fresh_store()
ref_src = tmp / "mau.png"
Image.new("RGB", (2000, 1000), (200, 30, 30)).save(ref_src)
eng = FakeEngine(store, tmp / "out")
r, code = run(store, eng, make_spec(tmp, n=2, style_ref=str(ref_src)), tmp)
s0 = store.sets[0]
check(code == 0 and s0["use_ref"] is True and Path(s0["style_ref"]).exists() and Path(s0["style_ref"]).parent == S.REFS_DIR,
      f"có style_ref: Set dùng ảnh mẫu, đã chép vào refs/ ({Path(s0['style_ref']).name})")
with Image.open(s0["style_ref"]) as im:
    check(max(im.size) <= S.REF_MAX_EDGE, f"ảnh mẫu được thu nhỏ ({im.size})")
eng = FakeEngine(store, tmp / "out")
r, code = run(store, eng, make_spec(tmp, n=2, redo=["scene_001"]), tmp)
check(not store.sets[0]["use_ref"] and not store.sets[0]["style_ref"], "spec không có style_ref: Set thôi dùng ảnh mẫu")
r, code = run(store, FakeEngine(store, tmp / "out"), make_spec(tmp, n=2, style_ref=str(tmp / "khong_co.png")), tmp)
check(any("style mẫu" in e.lower() or "Ảnh style mẫu" in e for e in status(tmp)["errors"]) and code == 0, "ảnh mẫu hỏng/không có: ghi lỗi vào status nhưng vẫn tạo ảnh")

# (9) CHỜ SẴN SÀNG: không gửi yêu cầu tạo ảnh khi cửa sổ chưa nạp xong / trang Gemini chưa sẵn sàng
import threading as _th
store, tmp = fresh_store()
B.READY["ui"].clear(); B.READY["gemini"].clear()
eng = FakeEngine(store, tmp / "out", ready_after=0.6)
t_ui = time.monotonic()
def late():
    time.sleep(0.5); B.READY["ui"].set(); time.sleep(0.4); B.READY["gemini"].set()
_th.Thread(target=late, daemon=True).start()
stamp = {}
real_run = B.BatchRunner.run
r, code = run(store, eng, make_spec(tmp, n=2, settle_s=0.0), tmp)
check(code == 0 and eng.enqueue_at is not None, "batch vẫn chạy xong khi phải chờ sẵn sàng")
check(eng.enqueue_at - t_ui >= 0.85, f"chỉ gửi yêu cầu SAU khi cả 2 cửa sổ nạp xong (gửi sau {eng.enqueue_at - t_ui:.2f}s, 2 cửa sổ xong lúc 0.90s)")
check(len(eng.ready_calls) >= 2 and eng.ready_calls[-2:] == [True, True], f"trang Gemini phải phản hồi 2 lần liên tiếp mới coi là sẵn sàng ({eng.ready_calls})")

# trang Gemini chưa sẵn sàng một lúc: chờ (không gửi), rồi mới gửi
store, tmp = fresh_store()
B.READY["ui"].set(); B.READY["gemini"].set()
eng = FakeEngine(store, tmp / "out", ready_after=1.5)
t0 = time.monotonic()
r, code = run(store, eng, make_spec(tmp, n=1, settle_s=0.0), tmp)
check(code == 0 and eng.enqueue_at - t0 >= 1.4 and eng.ready_calls[:1] == [False], f"Gemini chưa sẵn sàng: chờ {eng.enqueue_at - t0:.1f}s mới gửi (đã hỏi {len(eng.ready_calls)} lần)")

# không bao giờ sẵn sàng -> báo lỗi rõ, KHÔNG gửi gì
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", ready_after=999)
r, code = run(store, eng, make_spec(tmp, n=1, ready_timeout_s=1.2, settle_s=0.0), tmp)
check(code == 1 and eng.enqueue_at is None and "sẵn sàng" in status(tmp)["message"], f"quá hạn chờ: lỗi rõ, không gửi yêu cầu nào ({status(tmp)['message'][:60]})")

# cửa sổ không bao giờ nạp xong
store, tmp = fresh_store()
B.READY["ui"].clear()
eng = FakeEngine(store, tmp / "out")
r, code = run(store, eng, make_spec(tmp, n=1, ready_timeout_s=1.0, settle_s=0.0), tmp)
check(code == 1 and eng.enqueue_at is None, "cửa sổ giao diện không nạp xong: lỗi, không gửi")
B.READY["ui"].set()

# trạng thái trung gian hiện cho Hub
store, tmp = fresh_store()
eng = FakeEngine(store, tmp / "out", ready_after=1.2)
seen = []
orig_write = B.BatchRunner.write
def spy(self, state=None, message=None, **kw):
    if state:
        seen.append(state)
    return orig_write(self, state, message, **kw)
B.BatchRunner.write = spy
run(store, eng, make_spec(tmp, n=1, settle_s=0.0), tmp)
B.BatchRunner.write = orig_write
check("waiting_ready" in seen and seen.index("waiting_ready") < seen.index("running"), f"Hub thấy trạng thái 'waiting_ready' trước 'running': {seen[:5]}")

# (7) spec hợp lệ/không
for bad in ({}, {"set_name": "x", "status_path": "y"}):
    try:
        p = Path(tempfile.mkdtemp()) / "s.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        B.load_spec(p)
        check(False, f"spec thiếu trường phải bị từ chối: {bad}")
    except ValueError as e:
        check("thiếu" in str(e), f"spec thiếu trường bị từ chối: {e}")

print("\nKẾT QUẢ:", "TẤT CẢ ĐẠT" if ok else "CÓ LỖI")
sys.exit(0 if ok else 1)
