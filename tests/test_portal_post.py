"""Hậu xử lý cổng web (không cần Gemini/mạng): thứ tự theo prompt, tách nền + cắt gọn, cắt nền tím, chia zip, chọn tài khoản theo loại ảnh."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PIL import Image, ImageDraw

import portal_agent as pa

d = Path(tempfile.mkdtemp(prefix="pt_"))


def rgba(p, box):
    im = Image.new("RGBA", (800, 600), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse(box, fill=(200, 50, 50, 255))
    im.save(p)


rgba(d / "a.png", (100, 50, 300, 250))
rgba(d / "b.png", (400, 300, 700, 560))
job = {"id": "T1", "mode": "asset", "params": {"prompts": ["x", "y"]}, "title": "Nhóm 1"}
spec = {"objects": [{"name": "Fox"}, {"name": "Tree"}]}
files, noalpha = pa.collect(job, spec, {"files": {"Tree": str(d / "b.png"), "Fox": str(d / "a.png")}}, d)
assert [(f[0], f[2], f[3]) for f in files] == [("01 Fox.png", 1, "main"), ("02 Tree.png", 2, "main")] and not noalpha
assert Image.open(files[0][1]).size == (201, 201) and Image.open(files[1][1]).size == (301, 261)   # chỉ cắt, không resize

im = Image.new("RGB", (800, 600), (255, 0, 255))
ImageDraw.Draw(im).rectangle((100, 100, 500, 400), fill=(30, 140, 200))
im.save(d / "m.png")
job.update(mode="magenta", params={"cut": True})
files, _ = pa.collect(job, spec, {"files": {"Fox": str(d / "m.png")}}, d)
assert [f[3] for f in files] == ["main", "cut"] and Image.open(files[0][1]).size == (800, 600) and Image.open(files[1][1]).size == (401, 301)

job.update(mode="split", params={"assets": ["Red fox", "Pine tree"]})
rgba(d / "s1.png", (10, 10, 200, 200))
Image.new("RGB", (800, 600), (9, 9, 9)).save(d / "bg.png")
files, _ = pa.collect(job, {"objects": []}, {"files": {"Nền (đã bỏ asset)": str(d / "bg.png"), "Red fox": str(d / "s1.png")}}, d)
assert [(f[2]) for f in files] == [1, 3] and Image.open(files[0][1]).size == (191, 191) and Image.open(files[1][1]).size == (800, 600)

pa.ZIP_MAX = 24 * 1024 * 1024
parts = pa.zip_parts({"id": "T1", "title": ""}, [{"name": f"{i}.png", "size": 10 << 20, "path": d / "a.png"} for i in range(5)])
assert len(parts) == 3 and parts[0][0].endswith("(1).zip")

for mode in ("scene", "asset", "magenta", "gif", "split"):
    assert pa.ACC.MAIN_ID in pa.lanes_for(mode) or pa.ACC.get(pa.ACC.MAIN_ID)["tier"] == "free"
assert pa.ACC.MAIN_ID not in pa.lanes_for("draft") or pa.ACC.get(pa.ACC.MAIN_ID)["tier"] == "free"
print("OK test_portal_post")
