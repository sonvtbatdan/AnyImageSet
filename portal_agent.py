"""Cổng web: nhận đơn từ AnyImageSet Web (Cloudflare Worker, xem portal/API.md), tạo ảnh bằng chế độ batch
(tài khoản Pro, chạy ẩn), đẩy kết quả lên. Chạy: `main.py --portal-agent` (pythonw/exe, không cửa sổ).
Chỉ gọi RA ngoài (không mở cổng nào). Cấu hình: portal.json {url, agent_token}. Log: .portal/agent.log."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

import accounts as ACC
from core_gemini import APP_DIR, NO_WINDOW, safe_name

CFG = APP_DIR / "portal.json"
WORK = APP_DIR / ".portal"
PID = WORK / "agent.pid"
LOG = WORK / "agent.log"
MAIN_PY = Path(__file__).resolve().parent / "main.py"
POLL_S = 10
KEEP_S = 3 * 86400
THUMB = 512
ZIP_MAX = 24 * 1024 * 1024
MAGENTA = ("Background: one solid flat pure magenta colour #FF00FF (RGB 255,0,255) filling the whole background, "
           "no gradient, no texture, no floor, no cast shadow on the background; do not use magenta or pink inside the subject.")


def log(msg):
    WORK.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    if LOG.stat().st_size > 2_000_000:
        LOG.replace(LOG.with_suffix(".old.log"))


class Api:
    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def call(self, method, path, data=None, ctype="application/json", timeout=120):
        body = json.dumps(data).encode() if ctype == "application/json" and data is not None else data
        req = urllib.request.Request(self.url + path, data=body, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": ctype, "User-Agent": "AnyImageSet-agent"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw) if r.headers.get_content_type() == "application/json" else raw

    def file_path(self, kind, job_id, name):
        return f"/api/agent/{kind}/{job_id}/{urllib.parse.quote(name)}"


# Loại ảnh → hạng tài khoản được dùng (tài khoản chính cũng được dùng như mọi tài khoản khác, theo hạng).
TIER_FOR = {"draft": ("free",), "scene": ("plus", "pro"), "magenta": ("plus", "pro")}      # còn lại (asset, gif, split) = pro
NEED_TIER = {"draft": "free", "scene": "plus", "magenta": "plus"}


def lanes_for(mode):
    accts = ACC.enabled()
    ids = [a["id"] for a in accts if a["tier"] in TIER_FOR.get(mode, ("pro",))]
    if not ids and mode == "draft":                       # chưa có tài khoản thường nào → dùng tạm tài khoản VIP
        ids = [a["id"] for a in ACC.eligible(accts, "free")]
    return ids or [a["id"] for a in ACC.eligible(accts, "pro")] or [ACC.MAIN_ID]


def pro_lanes():
    return lanes_for("asset")


def split_name(line, i, used):
    m = re.match(r"^([^:]{1,40}):\s*(.+)$", line)
    name, prompt = (m.group(1).strip(), m.group(2).strip()) if m else (f"Ảnh {i:02d}", line)
    base, n = safe_name(name) or f"Anh {i:02d}", 2
    name = base
    while name.lower() in used:
        name, n = f"{base} ({n})", n + 1
    used.add(name.lower())
    return name, prompt


def build_spec(job, jdir, inp):
    p, mode = job["params"], job["mode"]
    spec = {"status_path": str(jdir / "status.json"), "retries": 1, "exit_when_done": True, "tier": NEED_TIER.get(mode, "pro"),
            "watermark": True}                                    # trang web luôn khử watermark, bất kể cài đặt của chủ máy
    if mode == "split":
        spec["split"] = {"source": str(inp), "assets": p["assets"], "background": p["background"]}
        return spec
    used, objects = set(), []
    for i, line in enumerate(p["prompts"], 1):
        name, prompt = split_name(line, i, used)
        objects.append({"name": name, "prompt": prompt})
    spec.update(set_name=f"Web {job['id']}", objects=objects, ratio=p.get("ratio") or "1:1", style=p.get("style", ""),
                output_dir=str(jdir / "out"))
    if mode == "asset":
        spec["transparent"] = True
    if mode == "magenta":
        spec["suffix"] = MAGENTA
    if mode == "gif":
        spec["format"] = "gif"
        if inp:
            spec["stills"] = {o["name"]: str(inp) for o in objects}
            spec["motions"] = {o["name"]: o["prompt"] for o in objects}
    elif inp:
        spec["style_ref"] = str(inp)
    return spec


def run_batch(api, job, spec, jdir):
    lanes = lanes_for(job["mode"])
    override = os.environ.get("PORTAL_BATCH_CMD")          # JSON list thay cho `python main.py` (chỉ dùng trong test)
    cmd = json.loads(override) if override else [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(MAIN_PY)]
    if spec.get("split") or len(lanes) < 2:
        prof = ACC.profile_of(lanes[0])
        extra = ["--profile", prof] if prof else []
    else:
        spec["accounts"] = lanes
        extra = []
    sp = jdir / "spec.json"
    sp.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
    proc = subprocess.Popen(cmd + ["--batch", str(sp), "--background"] + extra, cwd=str(APP_DIR),
                            creationflags=NO_WINDOW, close_fds=True)
    log(f"{job['id']}: chạy batch pid={proc.pid} làn={spec.get('accounts') or extra}")
    total = job["progress"]["total"] or 1
    deadline = time.monotonic() + max(900, (420 if job["mode"] == "gif" else 240) * total)
    last = 0.0
    status = {}
    while proc.poll() is None:
        time.sleep(3)
        try:
            status = json.loads(Path(spec["status_path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if time.monotonic() - last > 10:
            last = time.monotonic()
            msg = status.get("message") or "Đang khởi động Gemini…"
            try:
                api.call("POST", f"/api/agent/progress/{job['id']}",
                         {"message": msg[:280], "done": status.get("done", 0), "total": status.get("total") or total})
            except (OSError, ValueError) as exc:
                log(f"{job['id']}: không báo tiến độ được: {exc}")
        if time.monotonic() > deadline:
            log(f"{job['id']}: quá giờ, dừng batch")
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
            proc.wait(30)
            status["message"] = "Quá thời gian chờ Gemini"
    try:
        status = json.loads(Path(spec["status_path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return proc.returncode, status


def order_keys(job, spec):
    """Tên đối tượng theo thứ tự prompt người dùng gửi (chế độ split: theo danh sách asset)."""
    if job["mode"] == "split":
        return [safe_name(a)[:60].strip(" .") or "asset" for a in job["params"]["assets"]]
    return [o["name"] for o in spec["objects"]]


def split_index(name, assets, n_assets):
    """idx (từ 1) của tệp do tách sprite trả về: nền = cuối; asset khớp theo tên hoặc `asset_NN`."""
    stem = Path(name).stem
    if stem.casefold().startswith("nền"):
        return n_assets + 1
    m = re.match(r"^asset_(\d+)$", stem)
    if m:
        return int(m.group(1))
    low = [a.casefold() for a in assets]
    base = re.sub(r" \d+$", "", stem).casefold()
    return low.index(stem.casefold()) + 1 if stem.casefold() in low else (low.index(base) + 1 if base in low else n_assets + 2)


def collect(job, spec, status, jdir):
    """[(tên hiển thị, đường dẫn, idx, kind)] đã xử lý (khử watermark do app lo; ở đây: tách nền + cắt gọn), sắp theo prompt."""
    mode = job["mode"]
    keys = order_keys(job, spec)
    fin = jdir / "final"
    fin.mkdir(exist_ok=True)
    raw = []                                                       # (idx, tên gốc, đường dẫn)
    for name, path in (status.get("files") or {}).items():
        path = Path(path)
        if not path.exists():
            continue
        if mode == "split":
            idx = split_index(name, keys, len(keys))
        else:
            idx = keys.index(name) + 1 if name in keys else len(keys) + 1
        stem = Path(name).stem if Path(name).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif") else name
        raw.append((idx, safe_name(stem), path))
    raw.sort(key=lambda r: (r[0], r[1]))
    out, noalpha = [], []
    import postproc
    for idx, stem, path in raw:
        base = f"{idx:02d} {stem}"
        is_bg = mode == "split" and idx == len(keys) + 1
        is_img = path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        if is_img and (mode == "asset" or (mode == "split" and not is_bg)):
            try:
                dst, ok, cut = postproc.make_asset(path, fin / (base + ".png"))
            except (OSError, ValueError) as exc:
                log(f"{job['id']}: xử lý asset lỗi {stem}: {exc}")
                dst, ok = fin / (base + path.suffix.lower()), False
                shutil.copy2(path, dst)
            if not ok:
                noalpha.append(stem)
            out.append((dst.name, dst, idx, "main"))
            continue
        dst = fin / (base + path.suffix.lower())
        shutil.copy2(path, dst)
        out.append((dst.name, dst, idx, "main"))
        if mode == "magenta" and job["params"].get("cut") and is_img:
            import magenta_cut
            tmp, cdst = fin / (base + ".cut.tmp.png"), fin / (base + " (trong suốt).png")
            try:
                pink = magenta_cut.cut(path, tmp)
                postproc.trim(tmp, cdst)
                out.append((cdst.name, cdst, idx, "cut"))
                if pink:
                    log(f"{job['id']}: {cdst.name} còn {pink} điểm hồng")
            except (OSError, ValueError) as exc:
                log(f"{job['id']}: cắt nền lỗi {stem}: {exc}")
            finally:
                tmp.unlink(missing_ok=True)
    out.sort(key=lambda f: (f[2], f[3] == "cut", f[0]))
    return out, noalpha


def thumb(path, tdir):
    """Bản xem trước nhỏ (BẢN SAO .webp); ảnh gốc không đụng tới."""
    if path.suffix.lower() == ".gif":
        return None
    try:
        with Image.open(path) as im:
            im = im.convert("RGBA")
            im.thumbnail((THUMB, THUMB))
            dst = tdir / (path.stem + ".thumb.webp")
            im.save(dst, "WEBP", quality=80)
            return dst
    except (OSError, ValueError):
        return None


def zip_parts(job, done):
    """Gom ảnh thành các tệp zip ≤ ZIP_MAX (đúng thứ tự prompt). Trả [(tên zip, bytes)]."""
    title = safe_name(job.get("title") or "")[:40] if job.get("title") else ""
    stem = f"AnyImageSet {title} {job['id']}".replace("  ", " ")
    parts, cur, size = [], [], 0
    for f in done:
        if cur and size + f["size"] > ZIP_MAX:
            parts.append(cur)
            cur, size = [], 0
        cur.append(f)
        size += f["size"]
    if cur:
        parts.append(cur)
    out = []
    for n, grp in enumerate(parts, 1):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for f in grp:
                z.write(f["path"], f["name"])
        out.append((f"{stem}.zip" if len(parts) == 1 else f"{stem} ({n}).zip", buf.getvalue()))
    return out


def upload_all(api, job, files, jdir):
    tdir = jdir / "thumbs"
    tdir.mkdir(exist_ok=True)
    done, full = [], False
    for name, path, idx, kind in files:
        try:
            api.call("PUT", api.file_path("out", job["id"], name), path.read_bytes(), "application/octet-stream", timeout=600)
            t = thumb(path, tdir)
            tname = None
            if t:
                tname = Path(name).stem + ".thumb.webp"
                api.call("PUT", api.file_path("out", job["id"], tname), t.read_bytes(), "application/octet-stream")
            done.append({"name": name, "size": path.stat().st_size, "thumb": tname, "idx": idx, "kind": kind, "path": path})
        except urllib.error.HTTPError as exc:
            log(f"{job['id']}: tải lên lỗi {name}: {exc.code}")
            if exc.code in (507, 413):
                full = True
                break
    zips = []
    if len(done) > 1 and not full:
        for zname, data in zip_parts(job, done):
            try:
                api.call("PUT", api.file_path("out", job["id"], zname), data, "application/octet-stream", timeout=600)
                zips.append(zname)
            except urllib.error.HTTPError as exc:
                log(f"{job['id']}: tải zip lỗi {zname}: {exc.code}")
                if exc.code in (507, 413):
                    full = True
                break
    return [{k: f[k] for k in ("name", "size", "thumb", "idx", "kind")} for f in done], zips, full


def process(api, job):
    jid = job["id"]
    jdir = WORK / jid
    jdir.mkdir(parents=True, exist_ok=True)
    inp = None
    if job["params"].get("image"):
        inp = jdir / job["params"]["image"]
        inp.write_bytes(api.call("GET", api.file_path("in", jid, job["params"]["image"]), ctype="application/octet-stream"))
    spec = build_spec(job, jdir, inp)
    code, status = run_batch(api, job, spec, jdir)
    files, noalpha = collect(job, spec, status, jdir)
    uploaded, zips, full = upload_all(api, job, files, jdir)
    want = status.get("total") or job["progress"]["total"]
    got = len([f for f in uploaded if f["kind"] == "main"])
    if not uploaded:
        st = "error"
        msg = "Hết hạn mức Gemini, thử đặt lại sau vài giờ." if code == 3 else \
              f"Không tạo được ảnh. {status.get('message') or ''} {'; '.join((status.get('errors') or [])[-1:])}".strip()
    elif full:
        st, msg = "partial", f"Kho ảnh đầy, chỉ đưa lên được {got} ảnh."
    elif got < want:
        st, msg = "partial", f"Tạo được {got}/{want} ảnh." + (" Gemini hết hạn mức giữa chừng." if code == 3 else "")
    else:
        st, msg = "done", f"Xong {got} ảnh."
    if noalpha:
        msg += f" {len(noalpha)} ảnh chưa tách được nền trong suốt: {', '.join(noalpha[:5])}."
    api.call("POST", f"/api/agent/finish/{jid}", {"status": st, "message": msg[:480], "files": uploaded, "zips": zips})
    log(f"{jid}: {st} — {msg}")


def prune():
    now = time.time()
    for d in WORK.iterdir() if WORK.exists() else []:
        if d.is_dir() and now - d.stat().st_mtime > KEEP_S:
            shutil.rmtree(d, ignore_errors=True)


def alive(pid):
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
        return str(pid) in out
    except OSError:
        return False


def main():
    WORK.mkdir(exist_ok=True)
    if PID.exists():
        try:
            old = int(PID.read_text())
            if old != os.getpid() and alive(old):
                return 0
        except ValueError:
            pass
    PID.write_text(str(os.getpid()))
    cfg = json.loads(CFG.read_text(encoding="utf-8"))
    api = Api(cfg["url"], cfg["agent_token"])
    log(f"Bắt đầu, máy chủ {cfg['url']}, làn Pro: {pro_lanes()}")
    requeued = False
    while True:
        try:
            if not requeued:
                api.call("POST", "/api/agent/requeue", {})
                requeued = True
                prune()
            job = api.call("POST", "/api/agent/claim", {}).get("job")
            if job:
                log(f"{job['id']}: nhận đơn {job['mode']} của {job['owner']} ({job['progress']['total']} ảnh)")
                try:
                    process(api, job)
                except Exception as exc:  # noqa: BLE001 - một đơn hỏng không được làm chết bộ nhận đơn
                    log(f"{job['id']}: lỗi {type(exc).__name__}: {exc}")
                    try:
                        api.call("POST", f"/api/agent/finish/{job['id']}", {"status": "error", "message": "Lỗi máy tạo ảnh, thử đặt lại.", "files": []})
                    except Exception:  # noqa: BLE001
                        pass
                continue
        except (OSError, ValueError) as exc:
            log(f"Không kết nối được máy chủ: {exc}")
        time.sleep(POLL_S)


# ------------------------------------------------------------------ điều khiển (gọi từ giao diện AnyImageSet)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "AnyImageSetWeb"


def agent_cmd():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--portal-agent"]
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return [str(pyw if pyw.exists() else exe), str(MAIN_PY), "--portal-agent"]


def running_pid():
    try:
        pid = int(PID.read_text())
        return pid if alive(pid) else None
    except (OSError, ValueError):
        return None


def autostart():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def state():
    cfg = {}
    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {"configured": bool(cfg.get("url") and cfg.get("agent_token")), "url": cfg.get("url", ""),
            "invite": cfg.get("invite_codes", ""), "running": bool(running_pid()), "autostart": autostart(),
            "lanes": pro_lanes()}


def turn(on: bool):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(agent_cmd()))
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass
    pid = running_pid()
    if on and not pid:
        subprocess.Popen(agent_cmd(), cwd=str(APP_DIR), creationflags=NO_WINDOW | subprocess.DETACHED_PROCESS, close_fds=True)
    elif not on and pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        PID.unlink(missing_ok=True)
    return state()


if __name__ == "__main__":
    sys.exit(main())
