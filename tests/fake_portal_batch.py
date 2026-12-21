"""Giả `main.py --batch spec`: vẽ ảnh nền tím cho mỗi object rồi ghi status như batch thật (test cổng web, không cần Gemini)."""
import json, sys, time
from pathlib import Path
from PIL import Image, ImageDraw

spec = json.loads(Path(sys.argv[sys.argv.index("--batch") + 1]).read_text(encoding="utf-8"))
out = Path(spec.get("output_dir") or Path(spec["status_path"]).parent / "out") / "fake"
out.mkdir(parents=True, exist_ok=True)
names = [o["name"] for o in spec.get("objects", [])] or spec["split"]["assets"]
files = {}
for i, n in enumerate(names):
    im = Image.new("RGB", (1024, 1024), (255, 0, 255))
    ImageDraw.Draw(im).ellipse((200, 200, 824, 824), fill=(30 + 60 * i, 140, 200))
    ext = ".gif" if spec.get("format") == "gif" else ".png"
    p = out / f"{n}_1{ext}"
    im.save(p)
    files[n] = str(p)
    Path(spec["status_path"]).write_text(json.dumps({"state": "running", "message": f"Đang tạo {n}", "done": i, "total": len(names), "files": files}), encoding="utf-8")
    time.sleep(1)
Path(spec["status_path"]).write_text(json.dumps({"state": "done", "message": "xong", "done": len(names), "total": len(names), "files": files}), encoding="utf-8")
