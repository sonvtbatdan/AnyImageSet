"""Chạy:  python tests/test_gif.py   (từ thư mục ImageSet, bằng .venv)

Set định dạng GIF: vẽ ẢNH TĨNH trước (prompt ảnh bình thường, khử watermark), Gemini nhìn ảnh viết mô tả chuyển động, rồi ảnh sạch được đưa ngược lên chat mới ở chế độ GIF (driver.select_gif_tool),
tải .gif nguyên bytes cạnh ảnh tĩnh, KHÔNG xoá watermark GIF, tải/tạo không được thì KHÔNG lưu bản canvas (GIF còn thiếu). Kiểm tra cả các đoạn JS sinh ra cho GIF và đuôi file của
DownloadManager. Driver GIẢ — không đụng Gemini thật."""

import base64
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import core_gemini as core  # noqa: E402
import engine as E  # noqa: E402
import gemini_driver as G  # noqa: E402
import store as S  # noqa: E402

ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


tmp = Path(tempfile.mkdtemp(prefix="gif_"))


def gif_bytes():
    frames = [Image.new("RGB", (64, 36), (i * 60, 0, 255 - i * 60)) for i in range(4)]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], loop=0, duration=100)
    return buf.getvalue()


def png_data_url():
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (255, 0, 0)).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------- prompt
gif_set = {"style": "pixel art", "ratio": "1:1", "prefix": "", "suffix": "", "format": "gif"}
p = E.build_image_prompt(gif_set, "a campfire", False)
check(p.startswith("Generate an image") and "Create a GIF" not in p, "set GIF -> prompt vẽ ẢNH TĨNH (GIF làm bằng nút 'Tạo ảnh động')")
check(p.endswith("Aspect ratio 1:1."), "set GIF giữ dòng tỉ lệ cho ảnh tĩnh")
img_set = dict(gif_set, format="image")
check(E.build_image_prompt(img_set, "a campfire", False).startswith("Generate an image.")
      and E.build_image_prompt({k: v for k, v in img_set.items() if k != "format"}, "x", False).endswith("Aspect ratio 1:1."),
      "set ảnh (hoặc set cũ không có 'format') -> prompt y như cũ")
check(E.set_format({"format": "lạ"}) == "image", "format lạ -> coi như ảnh")

# ---------------------------------------------------------------- JS
for media in ("image", "gif"):
    for name in ("SCROLL_DOWNLOAD_JS", "DOWNLOAD_RECT_JS", "CLICK_DOWNLOAD_JS"):
        js = G._dl_js(getattr(G, name), media)
        check("__DL_FIND__" not in js and "__IS_IMAGE__" not in js, f"{name}[{media}] đã thay hết chỗ giữ")
check("download-generated-image-button" in G._dl_js(G.DOWNLOAD_RECT_JS, "image")
      and "generated-video" not in G._dl_js(G.DOWNLOAD_RECT_JS, "image"), "ảnh tĩnh vẫn dùng đúng nút tải cũ")
check("generated-video" in G.count_download_js("gif") and 'fonticonname="download"' in G.count_download_js("gif"),
      "GIF: nút tải nằm trong <generated-video>")
check(G.COUNT_DOWNLOAD_JS == G.count_download_js("image"), "COUNT_DOWNLOAD_JS giữ nguyên nghĩa cũ")
check('"generated-video img"' in G.grab_image_js(0, "gif") and '"generated-image img"' in G.grab_image_js(0, "image"),
      "grab_image_js chọn đúng thẻ theo loại")
check("info.gifs" in G.STATE_JS, "STATE_JS đếm GIF đã nạp")


# ---------------------------------------------------------------- _wait theo loại
class StateDriver(G.GeminiDriver):
    def __init__(self, states):
        super().__init__(None)
        self.states = list(states)

    def state(self):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


G.time.sleep = lambda s: None
busy = {"count": 1, "busy": "true", "images": 0, "gifs": 0, "text": ""}
done_gif = {"count": 1, "busy": "false", "images": 0, "gifs": 1, "text": "Your GIF is ready!"}
r = StateDriver([busy, busy, done_gif])._wait(0, 30, want_image=True, media="gif")
check(r.get("ok"), "_wait(gif): xong khi có GIF trong <generated-video>")
r = StateDriver([busy, done_gif])._wait(0, 30, want_image=True, media="image")
check(not r.get("ok") and r.get("error") == "NO_IMAGE_IN_RESPONSE",
      "_wait(image) KHÔNG nhận nhầm GIF là ảnh (hành vi cũ giữ nguyên)")

# ---------------------------------------------------------------- DownloadManager: đuôi file
dm = core.DownloadManager()


class FakeArgs:
    def __init__(self, suggested):
        self.ResultFilePath = suggested
        self.Handled = False
        self.DownloadOperation = _Op()


class _Event:
    def __iadd__(self, f):
        return self


class _Op:
    State = "Completed"

    def __init__(self):
        self.ResultFilePath = ""
        self.StateChanged = _Event()


for suggested, want in (("C:\\Downloads\\Gemini_Generated.gif", ".gif"), ("", ".gif"), ("x.png", ".png")):
    dm.expect(tmp, "cf_1.gif")
    a = FakeArgs(suggested)
    dm._on_download_wv2(None, a)
    check(Path(a.ResultFilePath).suffix == want and Path(a.ResultFilePath).stem == "cf_1",
          f"tên gợi ý {suggested or '(rỗng)'!r} -> lưu {Path(a.ResultFilePath).name}")

# ---------------------------------------------------------------- Engine
calls = []
GIF = gif_bytes()


class FakeDriver:
    download_ok = True

    def __init__(self, window, log=None):
        pass

    def new_chat(self):
        return {"ok": True}

    def chat_path(self):
        return "/app/abc"

    def ask_image(self, prompt, **kw):
        calls.append(("ask", prompt, kw.get("media"), kw.get("timeout")))
        return {"ok": True, "w": 64, "h": 36, "dataUrl": png_data_url(), "media": kw.get("media")}

    tool_ok = True

    def select_gif_tool(self):
        calls.append(("tool",))
        return {"ok": True} if FakeDriver.tool_ok else {"ok": False, "error": "GIF_TOOL_STEP_FAILED: ^GIF$ (NO_MATCH)"}

    def click_download(self, timeout=25, media="image"):
        calls.append(("click", media))
        if not FakeDriver.download_ok:
            return {"ok": False, "error": "NO_DOWNLOAD_BUTTON_IN_TIME"}
        target = core.DOWNLOADS.target_dir / core.DOWNLOADS.target_name
        target.write_bytes(GIF if target.suffix == ".gif" else base64.b64decode(png_data_url().split(",", 1)[1]))
        core.DOWNLOADS.result_path = target
        core.DOWNLOADS.done.set()
        return {"ok": True}


wm = []
core.remove_watermark = lambda path: wm.append(Path(path)) or False
E.time.sleep = lambda s: None


def fresh_store(tag):
    d = tmp / tag
    d.mkdir()
    S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = d / "sets.json", d / "settings.json", d / "refs"
    return S.Store()


store = fresh_store("a")
E.get_output_dir = lambda: tmp / "out"
eng = E.Engine(store, None, FakeDriver)
eng.store.settings["pace_image"] = False
eng.store.settings["watermark"] = True
eng._paste_ref_images = lambda imgs: calls.append(("paste", len(imgs))) or {"ok": True}
eng._ask_text = lambda prompt, **kw: calls.append(("motion", kw.get("images"))) or {"ok": True, "text": "Water ripples gently and smoke rises from the volcano."}

s = store.create_set("Lửa")
check(s.get("format") == "image", "set mới mặc định là ảnh")
store.update_set(s["id"], format="gif")
check(store.get_set(s["id"])["format"] == "gif", "update_set nhận 'format'")
store.update_set(s["id"], format="mp4")
check(store.get_set(s["id"])["format"] == "gif", "update_set bỏ qua format không hợp lệ")
store.import_objects(s["id"], [{"name": "campfire", "prompt": "a campfire"}], on_duplicate="overwrite")
obj = store.get_set(s["id"])["objects"][0]

job = E.Job(store.get_set(s["id"]), obj)
check(job.media == "gif" and job.set_snapshot.get("format") == "gif", "Job mang media=gif")
eng._run_job(job)
files = store.get_object(s["id"], obj["id"])["files"]
check(len(files) == 2 and files[0].endswith(".png") and files[1].endswith(".gif") and Path(files[0]).stem == Path(files[1]).stem,
      f"lưu ảnh tĩnh rồi GIF cùng tên ({[Path(f).name for f in files]})")
check(files and Path(files[-1]).read_bytes() == GIF, "giữ nguyên bytes GIF tải về (không đi qua canvas/PNG)")
with Image.open(files[-1]) as im:
    check(getattr(im, "n_frames", 1) == 4, "GIF còn đủ 4 khung")
ask = [c for c in calls if c[0] == "ask"]
check(len(ask) == 2, "2 lần gửi: ảnh tĩnh rồi GIF")
check(ask[0][2] == "image" and ask[0][3] == 300 and ask[0][1].startswith("Generate an image"), "vẽ ảnh tĩnh trước (media=image)")
check(ask[1][2] == "gif" and ask[1][3] == E.GIF_TIMEOUT_S and "seamless" in ask[1][1] and "Water ripples" in ask[1][1],
      "lần 2 = prompt GIF lặp liền mạch kèm mô tả chuyển động do Gemini viết")
check([c[0] for c in calls if c[0] in ("ask", "click", "motion", "tool", "paste")] == ["ask", "click", "motion", "paste", "tool", "ask", "click"],
      "thứ tự: vẽ tĩnh -> tải tĩnh -> mô tả chuyển động -> dán ảnh sạch -> chọn công cụ GIF -> gửi -> tải GIF")
check([c for c in calls if c[0] == "motion"][0][1] and Path([c for c in calls if c[0] == "motion"][0][1][0]).suffix == ".png", "mô tả chuyển động nhìn ảnh tĩnh .png")
check(len(wm) == 2 and [w.suffix for w in wm] == [".png", ".gif"], "khử watermark cả ảnh tĩnh lẫn GIF")
check(eng.pending_full == [], "GIF không vào hàng tải ngầm bản gốc")

# tải GIF hỏng -> không thêm file .gif nào, báo lỗi
n_before = len(files)
store.get_object(s["id"], obj["id"])["files"] = []        # coi như object chưa có gì
orig_click = FakeDriver.click_download


def click_dl(self, timeout=25, media="image"):
    if media == "gif":
        calls.append(("click", media))
        return {"ok": False, "error": "NO_DOWNLOAD_BUTTON_IN_TIME"}
    return orig_click(self, timeout, media)


FakeDriver.click_download = click_dl
calls.clear()
eng._run_job(E.Job(store.get_set(s["id"]), obj))
files = store.get_object(s["id"], obj["id"])["files"]
check(len(files) == 1 and files[0].endswith(".png"), "tải GIF hỏng -> chỉ còn ảnh tĩnh, không có bản canvas .gif")
check(any(e["kind"] == "error" and "GIF" in e.get("body", "") for e in eng.snapshot()["events"]), "có báo lỗi rõ ràng cho GIF")
check(calls.count(("click", "gif")) >= 1, "có thử bấm nút tải GIF")
FakeDriver.click_download = orig_click

# không chọn được công cụ GIF -> báo lỗi, không có .gif
store.get_object(s["id"], obj["id"])["files"] = []
FakeDriver.tool_ok = False
calls.clear()
eng._run_job(E.Job(store.get_set(s["id"]), obj))
files = store.get_object(s["id"], obj["id"])["files"]
check(len(files) == 1 and files[0].endswith(".png") and ("click", "gif") not in calls, "không chọn được công cụ GIF -> chỉ ảnh tĩnh, không tải GIF")
check(any(e["kind"] == "error" and "GIF_TOOL_STEP_FAILED" in e.get("body", "") for e in eng.snapshot()["events"]), "báo lỗi GIF_TOOL_STEP_FAILED")
FakeDriver.tool_ok = True

# spec.motions có sẵn -> không hỏi Gemini viết mô tả
store.get_object(s["id"], obj["id"])["files"] = []
eng.motion_hints = {"campfire": "Flames flicker."}
calls.clear()
eng._run_job(E.Job(store.get_set(s["id"]), obj))
check(not [c for c in calls if c[0] == "motion"] and any(c[0] == "ask" and "Flames flicker." in c[1] for c in calls), "motions trong spec được dùng thay cho Gemini tự viết")
eng.motion_hints = {}

# set ảnh tĩnh vẫn chạy như cũ
FakeDriver.download_ok = True
s2 = store.create_set("Ảnh")
store.import_objects(s2["id"], [{"name": "x", "prompt": "x"}], on_duplicate="overwrite")
o2 = store.get_set(s2["id"])["objects"][0]
calls.clear()
wm.clear()
eng._run_job(E.Job(store.get_set(s2["id"]), o2))
f2 = store.get_object(s2["id"], o2["id"])["files"]
check(f2 and f2[0].endswith(".png") and ("click", "image") in calls and len(wm) == 1, "set ảnh: vẫn .png, nút tải ảnh, có xoá watermark")

print("\nTẤT CẢ ĐẠT" if ok else "\nCÓ LỖI")
sys.exit(0 if ok else 1)
