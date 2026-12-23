"""Chạy:  python tests/test_video_flow.py   (từ thư mục ImageSet, bằng .venv)

Kiểm tra luồng Video Veo / Google Flow:
  - Phân tích hộp credit Google Flow (PRO/Free, tiếng Việt & tiếng Anh, số có dấu chấm/phẩy)
  - Quy đổi tỉ lệ 16:9 / 9:16 và phân loại lỗi hết tín dụng
  - Store hỗ trợ format="video" + video_model=("veo"|"omni")
  - Accounts lưu/đọc flow_credit.json, đưa vào summary(), required_tier mặc định Pro cho video
  - Engine._run_video_job chạy bằng FlowDriver giả: tạo .mp4 qua DownloadManager, đính ảnh style/still,
    xếp lại việc + dừng khi hết tín dụng (FLOW_QUOTA), báo lỗi khi tải .mp4 thất bại
  - BatchRunner & MultiRunner nhận diện đúng file .mp4 cho format="video"
Không đụng Gemini/Flow thật."""

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import accounts as ACC  # noqa: E402
import batch as B  # noqa: E402
import core_gemini as core  # noqa: E402
import engine as E  # noqa: E402
import flow_driver as F  # noqa: E402
import multi as M  # noqa: E402
import store as S  # noqa: E402

ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


tmp = Path(tempfile.mkdtemp(prefix="flow_vid_"))

# ---------------------------------------------------------------- 1. parse_credit_popup & helpers
vi_pro = (
    "close\nSơn Vũ Tùng\nsonvt.tzone@gmail.com\nPRO\nChuyển đổi tài khoản\n"
    "movie_filter_auto\n1.020 tín dụng Google Flow\nĐặt lại lúc 13:40 vào 29 thg 12\nNâng cấp"
)
p1 = F.parse_credit_popup(vi_pro)
check(p1["credits"] == 1020 and p1["plan"] == "pro" and p1["email"] == "sonvt.tzone@gmail.com" and "29 thg 12" in p1["reset"],
      f"parse_credit_popup PRO tiếng Việt ({p1})")

vi_free = "Vũ Sơn\njacksonvu.1989@gmail.com\n50 tín dụng Google Flow\nSố tín dụng được làm mới hằng ngày vào lúc 14:34"
p2 = F.parse_credit_popup(vi_free)
check(p2["credits"] == 50 and p2["plan"] == "free" and p2["email"] == "jacksonvu.1989@gmail.com" and "14:34" in p2["reset"],
      f"parse_credit_popup Free tiếng Việt ({p2})")

en_ultra = "Jane Doe\njane@example.com\nULTRA\n12,500 Google Flow credits\nResets at 09:00 on Jan 15"
p3 = F.parse_credit_popup(en_ultra)
check(p3["credits"] == 12500 and p3["plan"] == "ultra" and "Jan 15" in p3["reset"],
      f"parse_credit_popup ULTRA tiếng Anh ({p3})")

check(F.flow_ratio("9:16") == "9:16" and F.flow_ratio("3:4") == "9:16" and F.flow_ratio("16:9") == "16:9" and F.flow_ratio("1:1") == "16:9",
      "flow_ratio quy đổi đúng 16:9 / 9:16")
check(F.is_flow_quota("Không đủ tín dụng để tạo video") and F.is_flow_quota("Out of credits") and not F.is_flow_quota("Video ready"),
      "is_flow_quota nhận diện hết tín dụng")

# ---------------------------------------------------------------- 2. build_video_prompt & store
vid_set = {"style": "cinematic neon noir", "ratio": "16:9", "prefix": "Slow tracking shot of", "suffix": "smooth motion", "format": "video", "video_model": "veo"}
vp = E.build_video_prompt(vid_set, "a rainy cyberpunk alley")
check("Generate an image" not in vp and "Aspect ratio" not in vp and "Slow tracking shot of a rainy cyberpunk alley smooth motion" in vp and "cinematic neon noir" in vp,
      f"build_video_prompt sạch, không chèn lệnh ảnh ({vp[:80]})")
check(E.build_video_prompt({**vid_set, "raw": True}, "raw motion prompt") == "raw motion prompt",
      "build_video_prompt tôn trọng raw=True")

# Store
S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = tmp / "sets.json", tmp / "settings.json", tmp / "refs"
store = S.Store()
s = store.create_set("Clips")
check(s["format"] == "image" and s.get("video_model") == "veo", "set mới giữ mặc định image + video_model=veo")
store.update_set(s["id"], format="video", video_model="omni", ratio="9:16")
s = store.get_set(s["id"])
check(s["format"] == "video" and s["video_model"] == "omni", "update_set chấp nhận format=video & video_model=omni")
store.update_set(s["id"], format="avi", video_model="invalid")
s = store.get_set(s["id"])
check(s["format"] == "video" and s["video_model"] == "omni", "update_set bỏ qua format/video_model lạ")

# ---------------------------------------------------------------- 3. accounts tier & flow_credit
check(ACC.required_tier({"format": "video"}) == "pro", "required_tier(format=video) mặc định yêu cầu Pro")
check(ACC.required_tier({"format": "video", "tier": "free"}) == "free", "required_tier(format=video, tier=free) tôn trọng ghi đè Free")
orig_data_dir = ACC.data_dir
ACC.data_dir = lambda aid: tmp / "prof" / aid
ACC.write_flow_credit({"credits": 1050, "plan": "pro", "reset": "07:19 2/1", "email": "x@gmail.com"}, acc_id="a5")
fc = ACC.flow_credit("a5")
check(fc is not None and fc["credits"] == 1050 and fc["plan"] == "pro", f"write_flow_credit/flow_credit lưu và đọc đúng ({fc})")
ACC.data_dir = orig_data_dir

# ---------------------------------------------------------------- 4. Engine._run_video_job (FakeFlowDriver)
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 128
flow_calls = []


class FakeGemini:
    def __init__(self, window, log=None):
        pass


class FakeFlowDriver:
    mode_result = "ok"
    dl_ok = True

    def ask_video(self, prompt, **kw):
        flow_calls.append(("ask_video", prompt, kw))
        if FakeFlowDriver.mode_result == "quota":
            return {"ok": False, "error": "FLOW_QUOTA", "text": "Không đủ tín dụng"}
        return {"ok": True, "project_url": "https://flow.google.com/project/fake-1", "model": kw.get("model")}

    def click_download(self, resolution="720p", timeout=25.0):
        flow_calls.append(("download", resolution))
        if not FakeFlowDriver.dl_ok:
            return {"ok": False, "error": "NO_VIDEO_MENU"}
        target = core.DOWNLOADS.target_dir / core.DOWNLOADS.target_name
        target.write_bytes(MP4_BYTES)
        core.DOWNLOADS.result_path = target
        core.DOWNLOADS.done.set()
        return {"ok": True}


E.time.sleep = lambda _s: None
E.get_output_dir = lambda: tmp / "out"
eng = E.Engine(store, None, FakeGemini)
eng.store.settings["pace_image"] = False
eng.flow_driver = FakeFlowDriver()

store.update_set(s["id"], format="video", video_model="veo", ratio="16:9")
store.import_objects(s["id"], [{"name": "scene_001", "prompt": "misty forest sunrise"}], on_duplicate="overwrite")
obj = store.get_set(s["id"])["objects"][0]
still_img = tmp / "start.png"
Image.new("RGB", (64, 36), (10, 80, 120)).save(still_img)
eng.provided_stills = {"scene_001": str(still_img)}

job = E.Job(store.get_set(s["id"]), obj)
check(job.media == "video" and job.set_snapshot.get("video_model") == "veo", "Job video mang media=video & video_model=veo")
eng._run_job(job)

files = store.get_object(s["id"], obj["id"])["files"]
check(len(files) == 1 and files[0].endswith(".mp4") and Path(files[0]).read_bytes() == MP4_BYTES,
      f"lưu đúng file .mp4 tải từ Flow ({[Path(f).name for f in files]})")
ask_call = next((c for c in flow_calls if c[0] == "ask_video"), None)
check(ask_call is not None and ask_call[2]["model"] == "veo" and ask_call[2]["ratio"] == "16:9" and len(ask_call[2]["images"]) == 1,
      "ask_video truyền đúng model, ratio và ảnh khung hình đầu")

# Quota -> requeue + pause
FakeFlowDriver.mode_result = "quota"
eng._run_job(E.Job(store.get_set(s["id"]), obj))
check(not eng.resume_event.is_set() and not eng.job_queue.empty(), "FLOW_QUOTA -> tạm dừng engine và trả việc về hàng đợi")
eng.resume()
eng.stop()
eng.cancel_flag.clear()
FakeFlowDriver.mode_result = "ok"

# Download fail -> error event, no .mp4 added
store.get_object(s["id"], obj["id"])["files"] = []
FakeFlowDriver.dl_ok = False
eng._run_job(E.Job(store.get_set(s["id"]), obj))
check(store.get_object(s["id"], obj["id"])["files"] == []
      and any(e["kind"] == "error" and ".mp4" in e.get("body", "") for e in eng.snapshot()["events"]),
      "tải .mp4 hỏng -> không thêm file, phát sự kiện lỗi rõ ràng")
FakeFlowDriver.dl_ok = True

# ---------------------------------------------------------------- 5. Batch & Multi nhận .mp4
mp4_path = tmp / "out" / "Clips" / "scene_001_20261223_150000.mp4"
png_path = tmp / "out" / "Clips" / "scene_001_20261223_150001.png"
mp4_path.parent.mkdir(parents=True, exist_ok=True)
mp4_path.write_bytes(MP4_BYTES)
png_path.write_bytes(b"fake")

br = B.BatchRunner(store, eng, {"set_name": "Clips", "format": "video", "status_path": str(tmp / "st.json"),
                                "objects": [{"name": "scene_001", "prompt": "x"}]})
check(br._file_of({"files": [str(png_path)]}) is None, "BatchRunner(video): bỏ qua .png trung gian")
check(br._file_of({"files": [str(png_path), str(mp4_path)]}) == mp4_path, "BatchRunner(video): nhận đúng .mp4")

mr = M.MultiRunner({"set_name": "Clips", "format": "video", "status_path": str(tmp / "mst.json"),
                    "output_dir": str(tmp / "out"), "objects": [{"name": "scene_001", "prompt": "x"}]}, [])
have = mr._existing_files()
check(have.get("scene_001") == str(mp4_path), f"MultiRunner._existing_files(video) nhận đúng .mp4 ({have})")

print("\nTẤT CẢ ĐẠT" if ok else "\nCÓ LỖI")
sys.exit(0 if ok else 1)
