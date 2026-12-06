"""Chạy:  python tests/test_batch_ask.py   (từ thư mục ImageSet, bằng .venv)

Chế độ hỏi chữ của batch (spec.asks) với Engine GIẢ: ghi câu trả lời ra file, thử lại câu lỗi, hết hạn mức -> mã 3."""

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batch as B  # noqa: E402

ok = True
B.READY["ui"].set()
B.READY["gemini"].set()


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


class Exit(SystemExit):
    pass


def exit_fn(code):
    raise Exit(code)


class FakeEngine:
    def __init__(self, replies):
        self.replies, self.calls, self.emitted = replies, [], []
        self.logged_in = True
        self._current_key = None
        self.driver = SimpleNamespace(wait_ready=lambda timeout=10: {"ok": True}, check_login=lambda: {"logged_in": True})

    def emit(self, kind, title, body=""):
        self.emitted.append((kind, title, body))

    def _ask_text(self, prompt, **kw):
        self.calls.append(prompt)
        r = self.replies.get(prompt)
        r = r.pop(0) if isinstance(r, list) else r
        return r or {"ok": True, "text": "trả lời cho " + prompt}


def run(replies, asks, **kw):
    tmp = Path(tempfile.mkdtemp(prefix="imageset_ask_"))
    spec = {"status_path": str(tmp / "status.json"), "asks": asks, "settle_s": 0, **kw}
    (tmp / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    eng = FakeEngine(replies)
    store = SimpleNamespace(settings={}, sets=[])
    r = B.BatchRunner(store, eng, B.load_spec(tmp / "spec.json"), sleep=lambda s: None, exit_fn=exit_fn)
    code = None
    try:
        r.run()
    except Exit as e:
        code = e.code
    return code, json.loads((tmp / "status.json").read_text(encoding="utf-8")), eng, tmp


asks = [{"name": "a", "prompt": "hỏi A"}, {"name": "b", "prompt": "hỏi B"}]
code, st, eng, tmp = run({}, asks)
check(code == 0 and st["state"] == "done", f"đủ câu trả lời -> done, mã 0 ({code}, {st['state']})")
check(st["done"] == 2 and st["total"] == 2 and not st["missing"], "status đếm đúng 2/2")
check(Path(st["files"]["a"]).read_text(encoding="utf-8") == "trả lời cho hỏi A", "file trả lời của a đúng nội dung")

code, st, eng, tmp = run({"hỏi A": [{"ok": False, "error": "TIMEOUT_TEXT"}, {"ok": True, "text": "lần 2"}]}, asks)
check(code == 0 and Path(st["files"]["a"]).read_text(encoding="utf-8") == "lần 2" and eng.calls.count("hỏi A") == 2,
      "lỗi tạm -> thử lại 1 lần rồi được")

code, st, eng, tmp = run({"hỏi A": {"ok": False, "error": "TIMEOUT_TEXT"}}, asks)
check(code == 2 and st["state"] == "partial" and st["missing"] == ["a"] and "b" in st["files"], "câu lỗi mãi -> partial, mã 2, câu khác vẫn có")

code, st, eng, tmp = run({"hỏi B": {"ok": False, "error": "X", "text": "You've reached your limit, try again tomorrow"}}, asks)
check(code == 3 and st["state"] == "quota" and "a" in st["files"], f"hết hạn mức -> quota, mã 3 ({code}, {st['state']})")

try:
    B.load_spec(Path(tmp / "spec.json"))
    check(True, "load_spec nhận spec chỉ có asks (không cần set_name/objects)")
except ValueError as e:
    check(False, f"load_spec: {e}")

# ---- chọn mô hình Flash cho chế độ hỏi chữ
class KwEngine(FakeEngine):
    def _ask_text(self, prompt, **kw):
        self.kw = kw
        return super()._ask_text(prompt)


tmp2 = Path(tempfile.mkdtemp(prefix="imageset_ask_"))
(tmp2 / "spec.json").write_text(json.dumps({"status_path": str(tmp2 / "s.json"), "asks": asks, "settle_s": 0, "prefer_flash": True}), encoding="utf-8")
eng2 = KwEngine({})
eng2.model_info = {"ok": True, "chosen": "3.8 Flash", "why": "flash"}
r2 = B.BatchRunner(SimpleNamespace(settings={}, sets=[]), eng2, B.load_spec(tmp2 / "spec.json"), sleep=lambda s: None, exit_fn=exit_fn)
try:
    r2.run()
except Exit:
    pass
st2 = json.loads((tmp2 / "s.json").read_text(encoding="utf-8"))
check(eng2.kw.get("prefer_flash") is True and st2["model"]["chosen"] == "3.8 Flash", "spec.prefer_flash -> _ask_text(prefer_flash=True), status.model ghi mô hình đã chọn")
check(not hasattr(FakeEngine({}), "kw") and json.loads((tmp / "status.json").read_text(encoding="utf-8")).get("model") is None, "không prefer_flash: không chọn mô hình, status.model rỗng")

import gemini_driver as GD  # noqa: E402
cm = GD.choose_model
check(cm(["3.5 Flash-Lite Câu trả lời nhanh nhất", "3.8 Flash Trợ giúp toàn diện", "3.1 Pro Suy luận nâng cao", "4 Argon Nhiệm vụ phức tạp", "Cấp độ tư duy"])[0] == 1,
      "menu thật: chọn '3.8 Flash', không chọn Flash-Lite")
check(cm(["Tự động Các mô hình Gemini 3", "3.1 Pro Suy luận nâng cao", "4 Argon Nhiệm vụ phức tạp"])[0] is None, "menu không có Flash/Lite (tài khoản a4/a5) -> None, giữ mặc định")
check(cm(["Flash-Lite", "Pro"]) == (0, "flash-lite"), "chỉ có Flash-Lite -> dùng Flash-Lite")
check(cm(["Nhanh", "Tư duy", "Pro"]) == (0, "fast"), "giao diện 'Nhanh/Tư duy/Pro' -> Nhanh (= Flash)")
check(cm(["Fast", "Thinking", "Pro"])[1] == "fast", "giao diện 'Fast/Thinking/Pro' -> Fast")

# ---- câu hỏi KÈM ẢNH: spec.asks[].images -> _ask_text(images=[...]); không có images thì không truyền gì
class ImgEngine(FakeEngine):
    def _ask_text(self, prompt, **kw):
        self.kws = getattr(self, "kws", []) + [kw]
        return super()._ask_text(prompt)


tmp3 = Path(tempfile.mkdtemp(prefix="imageset_ask_"))
asks_img = [{"name": "a", "prompt": "hỏi A", "images": [str(tmp3 / "x.jpg")]}, {"name": "b", "prompt": "hỏi B"}]
(tmp3 / "spec.json").write_text(json.dumps({"status_path": str(tmp3 / "s.json"), "asks": asks_img, "settle_s": 0}), encoding="utf-8")
eng3 = ImgEngine({})
r3 = B.BatchRunner(SimpleNamespace(settings={}, sets=[]), eng3, B.load_spec(tmp3 / "spec.json"), sleep=lambda s: None, exit_fn=exit_fn)
try:
    r3.run()
except Exit:
    pass
check(eng3.kws[0].get("images") == [str(tmp3 / "x.jpg")] and "images" not in eng3.kws[1], "asks[].images được chuyển cho _ask_text; câu không có ảnh thì không truyền")

# ---- Engine._ask_text thật với driver giả: ảnh hỏng -> lỗi rõ, KHÔNG hỏi thiếu ảnh; ảnh tốt -> dán rồi mới hỏi
import engine as E  # noqa: E402
from PIL import Image  # noqa: E402

class FakeDriver:
    def __init__(self): self.log = []
    def new_chat(self): self.log.append("new_chat"); return {"ok": True}
    def ask_text(self, prompt, **kw): self.log.append("ask"); return {"ok": True, "text": "đã hỏi"}

eng4 = E.Engine.__new__(E.Engine)
eng4.driver = FakeDriver()
eng4._paste_ref_images = lambda imgs: (eng4.driver.log.append(f"paste{len(imgs)}") or {"ok": True})
res = eng4._ask_text("q", images=[str(tmp3 / "khong_co.jpg")])
check(res.get("ok") is False and "ASK_IMAGE_UNREADABLE" in res["error"] and "ask" not in eng4.driver.log, "ảnh không đọc được -> lỗi, không hỏi")
Image.new("RGB", (2000, 1000), (10, 20, 30)).save(tmp3 / "ok.jpg")
eng4.driver.log.clear()
res = eng4._ask_text("q", images=[str(tmp3 / "ok.jpg")])
check(res.get("ok") and eng4.driver.log == ["new_chat", "paste1", "ask"], f"ảnh tốt: mở chat -> dán -> hỏi ({eng4.driver.log})")
eng4._paste_ref_images = lambda imgs: {"ok": False, "error": "CLIPBOARD_SET_FAILED"}
eng4.driver.log.clear()
res = eng4._ask_text("q", images=[str(tmp3 / "ok.jpg")])
check(res.get("ok") is False and "ASK_IMAGE_ATTACH_FAILED" in res["error"] and "ask" not in eng4.driver.log, "dán thất bại -> lỗi, không hỏi")

# ---- khoá clipboard liên tiến trình: vào/ra không lỗi, vào lại được sau khi nhả
import core_gemini as CG  # noqa: E402
with CG.clipboard_lock(timeout=2) as lk1:
    got1 = lk1.h is not None
with CG.clipboard_lock(timeout=2) as lk2:
    got2 = lk2.h is not None
check(got1 and got2, "clipboard_lock: giữ được, nhả rồi giữ lại được")

sys.exit(0 if ok else 1)
