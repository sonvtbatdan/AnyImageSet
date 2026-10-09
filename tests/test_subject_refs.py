"""Chạy:  python tests/test_subject_refs.py   (từ thư mục ImageSet, bằng .venv)

Ảnh tham khảo nhân vật/bối cảnh theo TỪNG object (chế độ batch): prompt đánh số ảnh đúng thứ tự dán, Engine dán style trước rồi
từng ảnh chủ thể, batch.py gắn đúng chủ thể cho đúng object. Dùng driver/clipboard GIẢ — không đụng Gemini thật, không
cướp focus."""

import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import batch as B  # noqa: E402
import core_gemini as core  # noqa: E402
import engine as E  # noqa: E402
import store as S  # noqa: E402

ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


tmp = Path(tempfile.mkdtemp(prefix="subj_refs_"))


def img(name, color, size=(64, 48)):
    p = tmp / name
    Image.new("RGB", size, color).save(p)
    return str(p)


horus = [img("horus1.png", (200, 0, 0)), img("horus2.png", (180, 0, 0))]
emperor = [img("emp1.png", (250, 220, 0))]
place = [img("w40k.png", (30, 30, 30), (2000, 1200))]
SUBJ = {
    "horus": {"label": "Horus Primarch", "kind": "character", "desc": "Towering warrior in black-green power armour", "images": horus},
    "emp": {"label": "Emperor of Mankind", "kind": "character", "desc": "", "images": emperor},
    "w40k": {"label": "Warhammer 40k", "kind": "setting", "desc": "Gothic grim-dark imperium", "images": place},
}

# ---------------------------------------------------------------- prompt
sd = {"style": "oil painting", "ratio": "16:9", "prefix": "", "suffix": ""}
base = E.build_image_prompt(sd, "A quiet hall", False)
check("Reference images" not in base, "không có chủ thể -> prompt y như cũ")
check(E.build_image_prompt(sd, "A quiet hall", True) == "\n".join(
    ["Generate an image.", "Subject: A quiet hall",
     "Art style (apply IDENTICALLY to every image of this set — same rendering, palette, line work, lighting and level of detail): oil painting",
     E.STYLE_REF_NOTE, "Aspect ratio 16:9."]), "chỉ có ảnh style -> prompt y như cũ (không đổi hành vi cũ)")

subs = [{**SUBJ["horus"]}, {**SUBJ["emp"]}, {**SUBJ["w40k"]}]
p = E.build_image_prompt(sd, "Horus kneels", True, subs)
check("image 1 = STYLE reference; images 2-3 = CHARACTER \"Horus Primarch\"; image 4 = CHARACTER \"Emperor of Mankind\"; image 5 = SETTING \"Warhammer 40k\"" in p,
      "đánh số: style=1, Horus=2-3, Emperor=4, bối cảnh=5")
check('"Horus Primarch": Towering warrior in black-green power armour.' in p and '"Warhammer 40k": Gothic grim-dark imperium.' in p
      and '"Emperor of Mankind":' not in p, "ghi chú nhận dạng chỉ cho chủ thể có mô tả")
check(p.rstrip().endswith("Aspect ratio 16:9."), "tỉ lệ vẫn ở cuối")
p2 = E.build_image_prompt(sd, "Horus kneels", False, subs[:1])
check("images 1-2 = CHARACTER \"Horus Primarch\"" in p2 and "STYLE reference;" not in p2.split("Reference images")[1].split("\n")[0],
      "không có ảnh style -> đánh số từ ảnh 1")

# ---------------------------------------------------------------- Engine
pasted, prompts_sent = [], []


class FakeDriver:
    def __init__(self, window, log=None):
        pass

    def new_chat(self):
        pasted.append("NEW_CHAT")
        return {"ok": True}

    cdp_ok = True                                   # False = giả lập backend không có DevTools → dùng đường dự phòng (phím OS)

    def focus_input(self):
        return {"ok": True}

    def paste_cdp(self):
        if FakeDriver.cdp_ok:
            pasted.append("CDP_PASTE")
        return FakeDriver.cdp_ok

    def ask_image(self, prompt, **kw):
        prompts_sent.append(prompt)
        return {"ok": False, "error": "NO_IMAGE_IN_RESPONSE", "text": ""}


core.set_clipboard_image = lambda im: (pasted.append(("IMG", im.size, im.getpixel((0, 0)))) or True)
core.gemini_hwnd = lambda: 1
core.raise_gemini_window = lambda: pasted.append("RAISE_GEMINI")
core.send_ctrl_v = lambda: (pasted.append("CTRL_V") or True)
core.raise_window_by_title = lambda t: pasted.append("RAISE_MAIN")      # KHÔNG được gọi khi trả focus về cửa sổ người dùng được
core.foreground_hwnd = lambda: 4242
restored = []
core.restore_foreground = lambda h: (restored.append(h) or True)
E.time.sleep = lambda s: None            # không chờ thật

def fresh_store(tag):
    """Store trỏ vào thư mục tạm — TUYỆT ĐỐI không đụng sets.json thật của ImageSet."""
    d = tmp / tag
    d.mkdir()
    S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = d / "sets.json", d / "settings.json", d / "refs"
    return S.Store()


store = fresh_store("a")
eng = E.Engine(store, None, FakeDriver)
eng.store.settings["pace_image"] = False

loaded = eng._load_subjects([{**v, "images": list(v["images"])} for v in SUBJ.values()])
check([s["label"] for s in loaded] == ["Horus Primarch", "Emperor of Mankind", "Warhammer 40k"] and [len(s["images"]) for s in loaded] == [2, 1, 1],
      "_load_subjects giữ thứ tự và số ảnh")
check(max(max(i.size) for s in loaded for i in s["images"]) <= E.SUBJECT_IMAGE_MAX_EDGE, "ảnh to bị thu nhỏ về ≤1024")
again = eng._load_subjects([SUBJ["w40k"]])
check(again[0]["images"][0] is loaded[2]["images"][0], "nhớ đệm: không giải mã lại ảnh")
many = eng._load_subjects([{"label": "X", "images": [horus[0]] * 6}, {"label": "Y", "images": [horus[1]] * 6}])
check(sum(len(s["images"]) for s in many) == E.MAX_SUBJECT_IMAGES, f"tối đa {E.MAX_SUBJECT_IMAGES} ảnh chủ thể cho một ảnh")
bad = eng._load_subjects([{"label": "Hỏng", "images": [str(tmp / "nope.png")]}, SUBJ["emp"]])
check([s["label"] for s in bad] == ["Emperor of Mankind"] and any(e["kind"] == "warn" for e in eng.snapshot()["events"]),
      "ảnh hỏng/mất: bỏ qua + cảnh báo, chủ thể khác vẫn dùng được")

style = Image.new("RGB", (32, 32), (0, 0, 255))
job = E.Job({"id": "s", "name": "set", **sd}, {"id": "o", "name": "scene_001", "prompt": "Horus kneels"}, style, loaded[:2])
pasted.clear()
eng._ask_image("PROMPT", label="t", ref_image=job.ref_image, extra_images=job.subject_images())
imgs = [x for x in pasted if isinstance(x, tuple)]
check([x[2] for x in imgs] == [(0, 0, 255), (200, 0, 0), (180, 0, 0), (250, 220, 0)],
      "thứ tự dán: ảnh style → Horus (2 ảnh) → Emperor")
check(pasted.count("CDP_PASTE") == 4 and pasted[0] == "NEW_CHAT", "mỗi ảnh một lần dán qua DevTools (CDP), chat mới trước tiên")
check("CTRL_V" not in pasted and "RAISE_GEMINI" not in pasted and "RAISE_MAIN" not in pasted and restored == [],
      "đường CDP KHÔNG đụng tới cửa sổ nào: không phím OS, không nâng/đổi focus cửa sổ")

# đường dự phòng (backend không có CDP): mượn foreground MỘT lần cho cả 4 ảnh rồi trả focus
FakeDriver.cdp_ok = False
pasted.clear()
eng._ask_image("PROMPT", label="t", ref_image=job.ref_image, extra_images=job.subject_images())
check(pasted.count("CTRL_V") == 4 and pasted[0] == "NEW_CHAT", "dự phòng: mỗi ảnh một lần Ctrl+V")
check(pasted.count("RAISE_GEMINI") == 1 and "RAISE_MAIN" not in pasted and restored == [4242],
      "dự phòng: 4 ảnh dán trong MỘT lần mượn cửa sổ Gemini, rồi trả focus về cửa sổ người dùng (không kéo ImageSet lên trên)")
real_send = core.send_ctrl_v
core.send_ctrl_v = lambda: False                                # Gemini không thành foreground → TUYỆT ĐỐI không dán nhầm app khác
pasted.clear()
res = eng._paste_ref_images(job.subject_images()[:1])
check(res == {"ok": False, "error": "GEMINI_NOT_FOREGROUND"}, f"dự phòng: Gemini không foreground → báo lỗi, không dán bừa: {res}")
core.send_ctrl_v = real_send
pasted.clear()
eng._ask_image("PROMPT", label="t")
check(not [x for x in pasted if isinstance(x, tuple)], "object không có ảnh nào -> không dán gì (như cũ)")

check(not pasted or "RAISE_GEMINI" not in pasted, "không có ảnh nào -> không động tới cửa sổ nào")
core.restore_foreground = lambda h: False                       # không trả được focus -> lùi về cách cũ (đưa ImageSet lên)
pasted.clear()
eng._ask_image("PROMPT", label="t", extra_images=job.subject_images()[:1])
check("RAISE_MAIN" in pasted, "dự phòng: không trả được focus thì lùi về raise cửa sổ ImageSet")
FakeDriver.cdp_ok = True

# ---------------------------------------------------------------- batch ghi file trạng thái khi bị khoá
import os  # noqa: E402
st_calls = {"n": 0}
real_replace = os.replace


def flaky_replace(a, b):
    st_calls["n"] += 1
    if st_calls["n"] <= 3:
        raise PermissionError(5, "Access is denied")
    return real_replace(a, b)


# ---------------------------------------------------------------- batch gắn chủ thể đúng object
store2 = fresh_store("b")
spec = {"set_name": "T", "status_path": str(tmp / "st.json"), "style": "x", "ratio": "16:9",
        "objects": [{"name": "scene_001", "prompt": "a", "refs": [SUBJ["horus"], SUBJ["w40k"]]},
                    {"name": "scene_002", "prompt": "b"},
                    {"name": "scene_003", "prompt": "c", "refs": [{"label": "Rỗng", "images": []}]},
                    {"name": "scene_004", "prompt": "d", "refs": [SUBJ["emp"]]}]}
eng2 = E.Engine(store2, None, FakeDriver)
runner = B.BatchRunner(store2, eng2, spec, sleep=lambda s: None, exit_fn=lambda c: None)
runner.prepare_set()
objs = {o["name"]: o["id"] for o in store2.get_set(runner.set_id)["objects"]}
check(set(eng2.subject_refs) == {objs["scene_001"], objs["scene_004"]}, "chỉ object có chủ thể (có ảnh) được gắn")
check([r["label"] for r in eng2.subject_refs[objs["scene_001"]]] == ["Horus Primarch", "Warhammer 40k"], "object 1: Horus + bối cảnh")

B.os.replace = flaky_replace
runner.write("running", "thử")
B.os.replace = real_replace
check(st_calls["n"] == 4 and (tmp / "st.json").exists(), "ghi trạng thái bị WinError 5 (file đang bị chương trình khác đọc) -> thử lại, KHÔNG sập batch")
B.os.replace = lambda a, b: (_ for _ in ()).throw(PermissionError(5, "Access is denied"))
B.time.sleep = lambda s: None
runner.write("running", "khoá mãi")
B.os.replace = real_replace
check(any("bị khoá" in x for x in runner.errors), "khoá kéo dài: bỏ qua một lần cập nhật, ghi cảnh báo, vẫn không ném lỗi")

queued = []
eng2.job_queue.put = lambda j: queued.append(j)
eng2._queued_keys = []
eng2.store.get_set(runner.set_id)
err = eng2.enqueue(runner.set_id, [objs["scene_001"], objs["scene_002"], objs["scene_004"]])
byname = {j.name: j for j in queued}
check(not err and [s["label"] for s in byname["scene_001"].subjects] == ["Horus Primarch", "Warhammer 40k"]
      and byname["scene_002"].subjects == [] and [s["label"] for s in byname["scene_004"].subjects] == ["Emperor of Mankind"],
      "enqueue: mỗi Job mang đúng chủ thể của nó")

print("\nTẤT CẢ ĐẠT" if ok else "\nCÓ LỖI")
sys.exit(0 if ok else 1)
