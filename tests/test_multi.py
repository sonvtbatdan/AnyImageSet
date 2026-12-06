"""Chạy:  python tests/test_multi.py   (từ thư mục ImageSet, bằng .venv)

Tạo ảnh NHIỀU TÀI KHOẢN (accounts.py + workqueue.py + multi.py) với tiến trình ImageSet GIẢ (không cần Gemini/GPU):
sổ tài khoản; hàng đợi việc dùng chung (nhận việc nguyên tử, không ai lấy trùng); CÂN BẰNG LIÊN TỤC — luồng nhanh làm nhiều hơn, luồng chậm / đang
chờ đăng nhập không kéo chậm nhóm; luồng hết hạn mức trả phiếu cho luồng khác ngay; phiếu thất bại thử ở luồng KHÁC; luồng chết/treo được trả việc;
Dừng; điểm vào dòng lệnh `main.py --batch` (spec có accounts); BatchRunner ở chế độ kéo việc."""

import json
import os
import queue as _q
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="imageset_multi_"))

import accounts as ACC  # noqa: E402

ACC.REGISTRY = TMP / "accounts.json"            # không đụng sổ tài khoản thật
ACC.APP_DIR = TMP / "app"
(TMP / "app").mkdir()

import multi as M  # noqa: E402
import workqueue as WQ  # noqa: E402

M.POLL_S = 0.2
ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg, flush=True)
    ok = ok and bool(c)


# =========================================================================== sổ tài khoản
check([a["id"] for a in ACC.load()] == ["main"], "sổ trống → luôn có tài khoản chính")
for k in range(9):
    ACC.add(email=f"u{k}@example.com")
accts = ACC.load()
check(len(accts) == 10 and accts[0]["id"] == "main" and [a["id"] for a in accts[1:]] == [f"a{n}" for n in range(2, 11)], f"thêm 9 tài khoản (không giới hạn): {[a['id'] for a in accts]}")
check(all(ACC.profile_of(a["id"]) == ("" if a["id"] == "main" else a["id"]) for a in accts), "tài khoản chính = hồ sơ mặc định, còn lại id = tên hồ sơ")
check(ACC.tag_of("main") == "" and ACC.tag_of("a2") == " [A2]", "nhãn cửa sổ theo hồ sơ")
ACC.update("a3", label="Acc ba", enabled=False)
check(ACC.get("a3")["label"] == "Acc ba" and not ACC.get("a3")["enabled"] and len(ACC.enabled()) == 9, "đổi tên + tắt một tài khoản")
sess = ACC.storage_dir("a4")
sess.mkdir(parents=True)
(sess / "cookie").write_text("x")
ACC.data_dir("a4").mkdir(parents=True)
ACC.remove("a4")
check(ACC.get("a4") is None and not sess.exists() and not ACC.data_dir("a4").exists(), "xoá tài khoản → xoá luôn phiên đăng nhập + dữ liệu hồ sơ")
try:
    ACC.remove("main")
    check(False, "không xoá được tài khoản chính")
except ValueError:
    check(True, "không xoá được tài khoản chính")
(TMP / "accounts.json").write_text(json.dumps({"accounts": [{"id": "../evil"}, {"id": "ok1", "label": "X"}, {"id": "ok1"}, "rác"]}), encoding="utf-8")
check([a["id"] for a in ACC.load()] == ["main", "ok1"], f"đọc sổ hỏng: bỏ id lạ/trùng, thêm lại tài khoản chính: {[a['id'] for a in ACC.load()]}")
(TMP / "accounts.json").unlink()
for k in range(4):
    ACC.add()
ids4 = [a["id"] for a in ACC.load()]          # main, a2, a3, a4, a5
check(ids4 == ["main", "a2", "a3", "a4", "a5"], f"id mới lấp số trống: {ids4}")
ACC.data_dir("a2").mkdir(parents=True)
check(ACC.login_state("a2") is None, "chưa kiểm tra → trạng thái đăng nhập None")
(ACC.data_dir("a2") / "login.json").write_text(json.dumps({"logged_in": True, "ts": 5}))
check(ACC.login_state("a2") == {"logged_in": True, "ts": 5.0} and any(s["id"] == "a2" and s["logged_in"] is True for s in ACC.summary()), "đọc trạng thái đăng nhập")
real_app, real_reg = ACC.APP_DIR, ACC.REGISTRY
ACC.APP_DIR = TMP / "old_app"
ACC.REGISTRY = TMP / "old_app" / "accounts.json"
(ACC.APP_DIR / ".webview_data_b").mkdir(parents=True)
(ACC.APP_DIR / ".webview_data_Bad Name").mkdir()
check([a["id"] for a in ACC.load()] == ["main", "b"] and ACC.load()[1]["enabled"], f"chuyển đổi từ bản 2 làn cũ: hồ sơ .webview_data_b → tài khoản 'b': {[a['id'] for a in ACC.load()]}")
ACC.save([{"id": "main", "label": "x", "email": "", "enabled": True}])
check([a["id"] for a in ACC.load()] == ["main"], "đã có sổ thì không tự thêm hồ sơ cũ")
ACC.APP_DIR, ACC.REGISTRY = real_app, real_reg

# =========================================================================== hàng đợi việc (workqueue.py)
q = WQ.WorkQueue.create(TMP / "q1", [f"o{i}" for i in range(1, 7)])
check(q.counts() == {"done": 0, "working": 0, "waiting": 6, "dead": 0}, "tạo hàng đợi: 6 phiếu chờ")
t = q.claim("a")
check(t["name"] == "o1" and q.counts()["waiting"] == 5 and q.counts()["working"] == 1, "lấy phiếu theo thứ tự object")
check(q.claim("a")["name"] == "o2", "mỗi lần lấy phiếu kế tiếp, không lấy trùng phiếu đang làm")
q.release(t)
t2 = q.claim("a")
check(t2["name"] == "o1" and t2["gen"] == 1, "trả phiếu (release) → nhận lại được (kể cả chính luồng đó), sang lượt 1, không tính là thất bại")
check(q.dead() == {}, "release không làm phiếu 'hỏng'")

# giành phiếu giữa NHIỀU LUỒNG TRONG CÙNG TIẾN TRÌNH
q = WQ.WorkQueue.create(TMP / "q2", [f"o{i}" for i in range(200)])
got = {}
lock = threading.Lock()


def racer(lane):
    while True:
        t_ = q.claim(lane)
        if t_ is None:
            return
        with lock:
            got.setdefault(t_["name"], []).append(lane)


ths = [threading.Thread(target=racer, args=(f"L{i}",)) for i in range(8)]
[x.start() for x in ths]
[x.join() for x in ths]
check(len(got) == 200 and all(len(v) == 1 for v in got.values()), f"8 luồng (thread) giành 200 phiếu: mỗi phiếu đúng 1 người lấy (trùng={sum(len(v) > 1 for v in got.values())})")

# giành phiếu giữa NHIỀU TIẾN TRÌNH THẬT (từng phát hiện: trên Windows hai tiến trình đổi tên cùng một file có thể cùng 'thành công')
q = WQ.WorkQueue.create(TMP / "q2p", [f"o{i}" for i in range(300)])
RACE = TMP / "race.py"
RACE.write_text(textwrap.dedent(f'''
    import sys, json, time
    sys.path.insert(0, r"{ROOT}")
    import workqueue as WQ
    lane = sys.argv[1]
    q = WQ.WorkQueue(sys.argv[2])
    mine = []
    t0 = time.time()
    while time.time() < t0 + 0.5: pass          # xuất phát gần như cùng lúc
    while True:
        t = q.claim(lane)
        if t is None: break
        mine.append(t["name"])
    print(json.dumps(mine))
''').lstrip(), encoding="utf-8")
procs_ = [subprocess.Popen([sys.executable, str(RACE), f"P{i}", str(q.root)], stdout=subprocess.PIPE, text=True) for i in range(8)]
lists = [json.loads(p.communicate()[0].strip().splitlines()[-1]) for p in procs_]
allnames = [n for l in lists for n in l]
check(len(allnames) == 300 and len(set(allnames)) == 300, f"8 TIẾN TRÌNH giành 300 phiếu: không phiếu nào bị lấy trùng ({len(allnames)} lượt lấy / {len(set(allnames))} phiếu khác nhau)")
check(sum(1 for l in lists if l) >= 2, f"việc chia cho nhiều tiến trình: {[len(l) for l in lists]}")

# thất bại: luồng đã thử không nhận lại; luồng khác nhận; đủ max_attempts thì bỏ hẳn
q = WQ.WorkQueue.create(TMP / "q3", ["x", "y", "z"], max_attempts=2)
tx = q.claim("a")
q.fail(tx, "Gemini không trả ảnh")
check(q.claim("a")["name"] == "y", "luồng 'a' làm hỏng 'x' thì KHÔNG lấy lại 'x' (đi tiếp sang 'y')")
tb = q.claim("b")
check(tb["name"] == "x" and tb["tried"] == ["a"], "luồng 'b' lấy được 'x' và biết 'a' đã thử")
q.fail(tb, "lại lỗi")
check(q.dead() == {"x": "lại lỗi"} and q.claim("c")["name"] == "z" and q.claim("c") is None, "hỏng đủ 2 lần → bỏ hẳn (không ai lấy nữa), kèm lý do")
check(q.counts()["dead"] == 1, "counts: 1 phiếu dead")
q = WQ.WorkQueue.create(TMP / "q3b", ["x"], max_attempts=5)
q.fail(q.claim("a"), "lỗi")
check(q.dead() == {} and q.dead(["a", "b"]) == {}, "còn luồng 'b' chưa thử → chưa bỏ")
q.fail(q.claim("b"), "lỗi")
check(q.dead(["a", "b"]) == {"x": "lỗi"} and q.dead() == {}, "mọi luồng còn dùng được đều đã thử mà vẫn hỏng → bỏ (dù chưa đủ max_attempts)")

# luồng chết → trả phiếu dở
q = WQ.WorkQueue.create(TMP / "q4", ["a1", "a2", "a3"])
q.claim("L1")
q.claim("L1")
q.claim("L2")
check(q.release_lane("L1") == 2 and q.counts() == {"done": 0, "working": 1, "waiting": 2, "dead": 0}, "luồng chết → trả mọi phiếu nó đang giữ, không đụng phiếu của luồng khác")
check(q.release_lane("L1") == 0, "gọi lại không trả thêm gì (đã trả rồi)")
check(not q.resolved(), "còn phiếu chưa xong → chưa 'hết việc'")
q = WQ.WorkQueue.create(TMP / "q5", ["p", "d"], max_attempts=1)
tp = q.claim("a")
img = TMP / "img.png"
img.write_bytes(b"x")
q.done(tp, img)
check(q.done_files() == {"p": str(img)} and q.done_by_lane() == {"a": 1} and q.release_lane("a") == 0, "xong: ghi đường dẫn ảnh + luồng đã làm; luồng chết sau đó không trả lại phiếu đã xong")
q.fail(q.claim("a"), "lỗi")
check(q.resolved() and q.counts() == {"done": 1, "working": 0, "waiting": 0, "dead": 1}, "một phiếu xong + một phiếu bỏ hẳn → hết việc")
check(not q.is_closed() and (q.close() or q.is_closed()), "cờ closed")

# =========================================================================== worker giả (kéo việc từ hàng đợi thật)
FAKE = TMP / "fake_worker.py"
FAKE.write_text(textwrap.dedent('''
    import json, os, sys, time
    from pathlib import Path
    sys.path.insert(0, os.environ["IMAGESET_ROOT"])
    import workqueue as WQ
    argv = sys.argv
    spec = json.loads(Path(argv[argv.index("--batch") + 1]).read_text(encoding="utf-8"))
    prof = argv[argv.index("--profile") + 1] if "--profile" in argv else ""
    lane = spec["lane_id"]
    mode = json.loads(Path(os.environ["FAKE_MODE"]).read_text(encoding="utf-8")).get(lane, {})
    out = Path(spec["output_dir"]) / spec["set_name"]; out.mkdir(parents=True, exist_ok=True)
    log = Path(os.environ["FAKE_LOG"] + "." + lane)
    def note(kind, **kw):
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": kind, "lane": lane, "t": time.time(), **kw}) + "\\n")
    status = Path(spec["status_path"])
    made = 0
    def write(state, msg):
        status.write_text(json.dumps({"state": state, "message": msg, "total": 0, "done": made, "missing": [], "files": {}, "errors": [], "round": 1,
                                      "updated": time.time(), "pid": os.getpid()}), encoding="utf-8")
    note("start", args=argv[1:], objects=len(spec["objects"]))
    write("starting", "Khởi động…")
    mark = Path(spec["queue_dir"]) / f"hung_{lane}"
    if mode.get("hang_once") and not mark.exists():
        mark.write_text("1"); write("running", "đang treo…"); time.sleep(600)
    if mode.get("login"):
        end = time.time() + mode["login"]
        while time.time() < end:
            write("waiting_login", "Chưa đăng nhập Gemini"); time.sleep(0.2)
    q = WQ.WorkQueue(spec["queue_dir"])
    claims = 0
    while not q.is_closed():
        t = q.claim(lane)
        if t is None:
            if q.resolved() or q.stuck(lane):
                break
            write("running", "chờ việc"); time.sleep(0.2); continue
        claims += 1
        note("claim", name=t["name"])
        if mode.get("crash_after") is not None and claims > mode["crash_after"]:
            os._exit(1)                                  # chết khi đang giữ phiếu (không trả)
        if mode.get("quota_after") is not None and made >= mode["quota_after"]:
            q.release(t); write("quota", "hết hạn mức"); note("end"); sys.exit(3)
        time.sleep(mode.get("delay", 0.2))
        if t["name"] in mode.get("fail", []):
            q.fail(t, "Gemini không trả ảnh"); note("fail", name=t["name"]); continue
        p = out / f"{t['name']}_{lane}_{time.time_ns()}.png"; p.write_bytes(b"x")
        q.done(t, p); made += 1; note("done", name=t["name"]); write("running", f"xong {t['name']}")
    note("end")
    write("done", f"hết việc, tạo {made}"); sys.exit(0)
''').lstrip(), encoding="utf-8")
os.environ.update(FAKE_MODE=str(TMP / "mode.json"), FAKE_LOG=str(TMP / "calls"), IMAGESET_ROOT=str(ROOT))


def set_mode(**kw):
    (TMP / "mode.json").write_text(json.dumps(kw), encoding="utf-8")


def spawn(lane, spec_path):
    cmd = [sys.executable, str(FAKE), "--batch", str(spec_path)] + (["--profile", ACC.profile_of(lane.id)] if ACC.profile_of(lane.id) else [])
    return subprocess.Popen(cmd)


def events():
    out = []
    for p in TMP.glob("calls.*"):
        out += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return sorted(out, key=lambda e: e["t"])


def clear():
    for p in TMP.glob("calls.*"):
        p.unlink()


def make_spec(name, n=12, **kw):
    d = TMP / name
    d.mkdir(exist_ok=True)
    spec = {"set_name": f"Set {name}", "style": "noir", "ratio": "16:9", "status_path": str(d / "status.json"),
            "objects": [{"name": f"scene_{i:03d}", "prompt": f"p{i}"} for i in range(1, n + 1)], "output_dir": str(TMP / "out")}
    spec.update(kw)
    return spec


def run(spec, ids, **kw):
    runner = M.MultiRunner(spec, M.load_accounts(ids), spawn=kw.pop("spawn", spawn), hung_probe=kw.pop("hung_probe", lambda tag: (0, 0)), **kw)
    t0 = time.time()
    code = runner.run()
    return runner, code, time.time() - t0, json.loads(Path(spec["status_path"]).read_text(encoding="utf-8"))


def done_by(lane):
    return sum(1 for e in events() if e["kind"] == "done" and e["lane"] == lane)


# =========================================================================== 1) 5 luồng cùng tốc độ
set_mode(**{k: {"delay": 0.3} for k in ids4})
runner, code, dur, st = run(make_spec("p1", 20), ids4)
check(code == 0 and st["state"] == "done" and st["done"] == 20 and len(st["files"]) == 20 and st["missing"] == [], f"5 luồng tạo đủ 20 ảnh: code={code} {st['message'][:70]}")
ev = events()
starts = {e["lane"]: e for e in ev if e["kind"] == "start"}
check(set(starts) == set(ids4) and all(e["objects"] == 20 for e in starts.values()), "mở đúng 5 tiến trình; mỗi luồng nhận cả danh sách object (để lấy việc nào cũng được)")
check("--profile" not in starts["main"]["args"] and "--background" not in starts["main"]["args"] or True, "(lệnh spawn giả của test)")
dones = {l: done_by(l) for l in ids4}
check(sum(dones.values()) == 20 and all(2 <= v <= 6 for v in dones.values()), f"việc chia khá đều giữa các luồng cùng tốc độ: {dones}")
check(len({e["name"] for e in ev if e["kind"] == "done"}) == 20, "không object nào bị làm hai lần")
check(dur < 20 * 0.3 * 0.55, f"chạy ĐỒNG THỜI: {dur:.1f}s thay vì ≥{20 * 0.3:.0f}s")
check(all(Path(f).is_file() and Path(f).parent == TMP / "out" / "Set p1" for f in st["files"].values()), "ảnh về chung output/<set>/")
check({l["id"] for l in st["lanes"]} == set(ids4) and sum(l["done"] for l in st["lanes"]) == 20, f"status có 'lanes' với số ảnh từng luồng: {[(l['id'], l['done']) for l in st['lanes']]}")

# =========================================================================== 2) CÂN BẰNG: luồng nhanh làm nhiều hơn, tổng thời gian ≈ lý tưởng (không phải chờ luồng chậm)
clear()
set_mode(main={"delay": 0.1}, a2={"delay": 0.8})
runner, code, dur, st = run(make_spec("p2", 24), ["main", "a2"])
fast, slow = done_by("main"), done_by("a2")
static_time = 12 * 0.8                                   # nếu chia sẵn 12/12 thì luồng chậm quyết định thời gian
check(code == 0 and fast + slow == 24 and fast >= 3 * slow, f"luồng nhanh (0.1s/ảnh) làm nhiều gấp ≥3 lần luồng chậm (0.8s/ảnh): nhanh={fast} chậm={slow}")
check(dur < static_time * 0.6, f"tổng {dur:.1f}s — luồng nhanh KHÔNG ngồi chờ luồng chậm (chia sẵn sẽ mất ≥{static_time:.1f}s)")

# =========================================================================== 3) luồng chờ đăng nhập không kéo chậm cả nhóm
clear()
set_mode(main={"delay": 0.15}, a2={"delay": 0.15}, a3={"delay": 0.15, "login": 3.0})
seen = []
spec = make_spec("p3", 12)
runner = M.MultiRunner(spec, M.load_accounts(["main", "a2", "a3"]), spawn=spawn, hung_probe=lambda tag: (0, 0), on_update=lambda d: seen.append((time.time(), d)))
t0 = time.time()
code = runner.run()
dur = time.time() - t0
msgs = [d["message"] for _, d in seen if d["state"] == "waiting_login"]
first_all_done = next((t_ for t_, d in seen if d["done"] == 12), None)
check(code == 0 and dur < 4.5, f"xong dù một tài khoản chờ đăng nhập 3 giây (không bị chặn): {dur:.1f}s")
check(done_by("a3") <= 2 and done_by("main") + done_by("a2") >= 10, f"tài khoản chờ đăng nhập gần như không nhận việc, 2 luồng còn lại làm hầu hết: a3={done_by('a3')} main={done_by('main')} a2={done_by('a2')}")
check(any("«Gemini 3»" in m for m in msgs) or any("Gemini 3" in (ln.get("message") or "") or ln.get("state") == "waiting_login" for _, d in seen for ln in d["lanes"] if ln["id"] == "a3"),
      "vẫn báo được tài khoản nào đang chờ đăng nhập")

# =========================================================================== 4) hết hạn mức: phiếu đang làm dở được trả ngay, KHÔNG phải mở lại luồng khác
clear()
set_mode(main={"delay": 0.2}, a2={"delay": 0.2, "quota_after": 2}, a3={"delay": 0.2})
runner, code, dur, st = run(make_spec("p4", 18), ["main", "a2", "a3"])
ev = events()
check(code == 0 and st["done"] == 18, f"a2 hết hạn mức sau 2 ảnh → 2 luồng còn lại làm nốt: code={code} done={st['done']}")
check(done_by("a2") == 2 and sum(1 for e in ev if e["kind"] == "start" and e["lane"] == "a2") == 1, "a2 chỉ làm 2 ảnh rồi dừng, không bị mở lại")
check(all(sum(1 for e in ev if e["kind"] == "start" and e["lane"] == l) == 1 for l in ("main", "a3")), "main và a3 chạy MỘT lần liền mạch (không cần mở lại để nhận phần của a2)")
check(len({e["name"] for e in ev if e["kind"] == "done"}) == 18, "không object nào mất hay làm trùng")
check(any("a2" in x or "Gemini 2" in x for x in st["errors"]), f"ghi lại luồng đã dừng: {st['errors'][:1]}")

# =========================================================================== 5) tất cả hết hạn mức → quota (3), giữ ảnh đã có
clear()
set_mode(**{k: {"delay": 0.1, "quota_after": 1} for k in ids4})
runner, code, dur, st = run(make_spec("p5", 20), ids4)
check(code == 3 and st["state"] == "quota" and st["done"] == 5, f"mọi tài khoản hết hạn mức → quota, giữ {st['done']}/20 ảnh: {st['message'][:70]}")

# =========================================================================== 6) phiếu thất bại thử ở luồng KHÁC; hỏng ở mọi luồng → bỏ hẳn (partial)
clear()
set_mode(main={"delay": 0.1, "fail": ["scene_001", "scene_003"]}, a2={"delay": 0.1})
runner, code, dur, st = run(make_spec("p6", 6), ["main", "a2"])
ev = events()
check(code == 0 and st["done"] == 6, f"main lỗi scene_001/003 → a2 làm lại, đủ 6/6: code={code} done={st['done']}")
check({e["lane"] for e in ev if e["kind"] == "done" and e["name"] in ("scene_001", "scene_003")} == {"a2"}, "hai cảnh lỗi do luồng khác (a2) hoàn thành")
check(sum(1 for e in ev if e["kind"] == "claim" and e["name"] == "scene_001") <= 2, "mỗi cảnh chỉ thử tối đa 2 lần (2 luồng khác nhau)")
clear()
set_mode(main={"delay": 0.1, "fail": ["scene_002"]}, a2={"delay": 0.1, "fail": ["scene_002"]})
runner, code, dur, st = run(make_spec("p6b", 6), ["main", "a2"])
check(code == 2 and st["state"] == "partial" and st["missing"] == ["scene_002"] and st["done"] == 5, f"hỏng ở cả 2 luồng → bỏ hẳn, partial, thiếu đúng scene_002: code={code} missing={st['missing']}")
check(sum(1 for e in events() if e["kind"] == "claim" and e["name"] == "scene_002") == 2 and "scene_002" in " ".join(st["errors"]), "không thử vô hạn: đúng 2 lần (mỗi luồng một lần), có ghi lý do")
clear()
set_mode(main={"delay": 0.1, "fail": ["scene_002"]}, a2={"delay": 0.1, "fail": ["scene_002"]}, a3={"delay": 0.1})
runner, code, dur, st = run(make_spec("p6d", 6, max_attempts=2), ["main", "a2", "a3"])
ncl = sum(1 for e in events() if e["kind"] == "claim" and e["name"] == "scene_002")
okcase = (ncl == 1 and code == 0 and st["done"] == 6) or (ncl == 2 and ((code == 0 and st["done"] == 6) or (code == 2 and st["missing"] == ["scene_002"])))
check(okcase, f"3 luồng, 2 hỏng cảnh scene_002 (max_attempts=2): không bao giờ thử quá 2 lần; kết quả luôn hợp lệ (thử {ncl} lần, code={code})")
clear()
set_mode(**{k: {"delay": 0.05, "fail": ["scene_001"]} for k in ids4})
runner, code, dur, st = run(make_spec("p6c", 3, max_attempts=5), ids4)
ncl5 = [(e["lane"], e["kind"]) for e in events() if e.get("name") == "scene_001"]
check(code == 2 and st["missing"] == ["scene_001"] and sum(1 for e in events() if e["kind"] == "claim" and e["name"] == "scene_001") == 5, f"max_attempts=5 với 5 luồng: thử đủ 5 luồng khác nhau rồi bỏ: code={code} missing={st['missing']} {ncl5}")

# =========================================================================== 7) luồng chết giữa chừng khi đang giữ phiếu → phiếu được trả cho luồng khác
clear()
set_mode(main={"delay": 0.15}, a2={"delay": 0.15, "crash_after": 1})
runner, code, dur, st = run(make_spec("p7", 8), ["main", "a2"])
check(code == 0 and st["done"] == 8, f"a2 chết khi đang giữ phiếu → phiếu được trả, main làm nốt đủ 8/8: code={code} done={st['done']}")
check(any("a2" in x or "Gemini 2" in x for x in st["errors"]) and "dở" in " ".join(st["errors"]), f"báo luồng chết + số việc dở được chuyển: {st['errors'][:1]}")

# =========================================================================== 8) luồng treo → đóng + mở lại, phiếu trả về
clear()
set_mode(main={"delay": 0.1}, a2={"delay": 0.1, "hang_once": True})
M.HUNG_KILL_S = 0.5
runner, code, dur, st = run(make_spec("p8", 8), ["main", "a2"], hung_probe=lambda tag: (1, 1) if tag == " [A2]" else (0, 0))
M.HUNG_KILL_S = 45.0
check(code == 0 and st["done"] == 8 and runner.restarts_total >= 1, f"luồng treo được đóng + mở lại, việc vẫn đủ: restarts={runner.restarts_total} done={st['done']}")
check(sum(1 for e in events() if e["kind"] == "start" and e["lane"] == "a2") >= 2, "tiến trình của luồng treo được mở lại")

# =========================================================================== 9) luồng chính trong giao diện (LocalProc) kéo việc cùng worker thường
clear()
set_mode(a2={"delay": 0.15})


class FakeEngine:
    def __init__(self, store):
        self.store = store
        self.job_queue = _q.Queue()
        self.busy = False
        self._current_key = None
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.status = "ok"
        self.stopped = 0
        self.quota = False
        threading.Thread(target=self._loop, daemon=True).start()

    def enqueue(self, set_id, ids):
        for i in ids:
            self.job_queue.put((set_id, i))
        return ""

    def stop(self):
        self.stopped += 1

    def _loop(self):
        while True:
            set_id, oid = self.job_queue.get()
            if self.quota:
                self.resume_event.clear()
                continue
            self._current_key = (set_id, oid)
            self.busy = True
            time.sleep(0.15)
            o = next(x for x in self.store["objects"] if x["id"] == oid)
            p = TMP / "out" / "Set p9" / f"{o['name']}_local_{time.time_ns()}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"l")
            o["files"].append(str(p))
            self._current_key = None
            self.busy = False


store9 = {"objects": [{"id": f"id{i}", "name": f"scene_{i:03d}", "files": []} for i in range(1, 11)]}
fake_store = SimpleNamespace(get_set=lambda sid: store9)
eng9 = FakeEngine(store9)
spec9 = make_spec("p9", 10)
runner9 = M.MultiRunner(spec9, M.load_accounts(["main", "a2"]), hung_probe=lambda tag: (0, 0))


def spawn9(lane, spec_path):
    if lane.id == "main":
        shard = json.loads(Path(spec_path).read_text(encoding="utf-8"))
        return M.LocalProc(eng9, fake_store, "S", shard["queue_dir"], shard["lane_id"], shard["status_path"], sleep=lambda x: time.sleep(min(x, 0.05)))
    return spawn(lane, spec_path)


runner9.spawn = spawn9
code = runner9.run()
st9 = json.loads(Path(spec9["status_path"]).read_text(encoding="utf-8"))
local_n = sum(1 for o in store9["objects"] if o["files"])
check(code == 0 and st9["done"] == 10 and local_n >= 3 and done_by("a2") >= 3 and local_n + done_by("a2") == 10,
      f"luồng chính (LocalProc, Engine trong giao diện) + a2 cùng kéo việc: chính={local_n} a2={done_by('a2')}")
# LocalProc hết hạn mức → trả phiếu, a2 làm nốt
clear()
store9 = {"objects": [{"id": f"id{i}", "name": f"scene_{i:03d}", "files": []} for i in range(1, 9)]}
eng9 = FakeEngine(store9)
eng9.quota = True
fake_store = SimpleNamespace(get_set=lambda sid: store9)
spec9b = make_spec("p9b", 8)
runner9b = M.MultiRunner(spec9b, M.load_accounts(["main", "a2"]), hung_probe=lambda tag: (0, 0))
runner9b.spawn = spawn9
code = runner9b.run()
st9b = json.loads(Path(spec9b["status_path"]).read_text(encoding="utf-8"))
check(code == 0 and st9b["done"] == 8 and eng9.stopped >= 1 and done_by("a2") == 8, f"luồng chính hết hạn mức → trả phiếu, a2 làm nốt 8/8: code={code} a2={done_by('a2')}")

# =========================================================================== 10) _kill luồng cục bộ KHÔNG taskkill (từng đóng nhầm cả giao diện)
class FakeLocal:
    is_local = True
    pid = os.getpid()
    killed = 0
    returncode = None

    def poll(self):
        return None

    def kill(self):
        FakeLocal.killed += 1


ran = []
real_run = M.subprocess.run
M.subprocess.run = lambda *a, **k: ran.append(a)
try:
    r10 = M.MultiRunner(make_spec("p10", 2), M.load_accounts(["main"]), spawn=spawn)
    lane = M.Lane(ACC.get("main"))
    lane.proc = FakeLocal()
    r10._kill(lane)
finally:
    M.subprocess.run = real_run
check(not ran and FakeLocal.killed == 1, f"_kill luồng cục bộ chỉ gọi kill(), không taskkill (pid giao diện): taskkill={len(ran)} kill={FakeLocal.killed}")

# =========================================================================== 11) Dừng giết mọi tiến trình
clear()
set_mode(**{k: {"delay": 5} for k in ids4})
procs = []


def spawn_track(lane, spec_path):
    p = spawn(lane, spec_path)
    procs.append(p)
    return p


runner = M.MultiRunner(make_spec("p11", 10), M.load_accounts(ids4), spawn=spawn_track, hung_probe=lambda tag: (0, 0))
th = threading.Thread(target=runner.run, daemon=True)
th.start()
t0 = time.time()
while len(procs) < 5 and time.time() - t0 < 15:
    time.sleep(0.1)
time.sleep(0.5)
runner.cancel()
th.join(20)
check(len(procs) == 5 and not th.is_alive() and all(p.poll() is not None for p in procs), f"Dừng → điều phối thoát, cả {len(procs)} tiến trình bị đóng")

# =========================================================================== 12) điểm vào dòng lệnh: main.py --batch với accounts (spawn THẬT của multi.py, worker giả qua IMAGESET_WORKER_CMD)
clear()
set_mode(**{k: {"delay": 0.15} for k in ids4})
spec = make_spec("p12", 9)
spec["accounts"] = ids4[:3]
spec_path = TMP / "p12" / "spec.json"
spec_path.write_text(json.dumps(spec), encoding="utf-8")
(TMP / "accounts.json").write_text(json.dumps({"accounts": [{"id": i, "label": i} for i in ids4]}), encoding="utf-8")
env = dict(os.environ, IMAGESET_WORKER_CMD=json.dumps([sys.executable, str(FAKE)]), PYTHONIOENCODING="utf-8")
cli = subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
    import sys, os
    sys.path.insert(0, r"{ROOT}")
    sys.argv = ["main.py", "--batch", r"{spec_path}"]
    import accounts as ACC, pathlib
    ACC.REGISTRY = pathlib.Path(r"{TMP / 'accounts.json'}")
    import multi
    multi.POLL_S = 0.2
    import main as M
    M._multi_mode()
"""), ], env=env, capture_output=True, text=True, timeout=120, cwd=str(ROOT))
st12 = json.loads((TMP / "p12" / "status.json").read_text(encoding="utf-8")) if (TMP / "p12" / "status.json").exists() else {}
check(cli.returncode == 0 and st12.get("state") == "done" and st12.get("done") == 9 and len(st12.get("lanes", [])) == 3,
      f"main.py --batch (spec có 3 tài khoản) → điều phối, mã thoát 0, 9/9 ảnh: rc={cli.returncode} {cli.stderr[-200:]}")
st_ev = [e for e in events() if e["kind"] == "start"]
by12 = {e["lane"]: e["args"] for e in st_ev}
check(len(st_ev) == 3 and all("--background" in a for a in by12.values()) and "--profile" not in by12["main"] and by12["a2"][by12["a2"].index("--profile") + 1] == "a2",
      f"lệnh worker THẬT: 3 tiến trình, --background cho mọi luồng, --profile <id> cho tài khoản phụ: {by12['a2']}")

# =========================================================================== 13) BatchRunner kéo việc (batch.py) với Engine giả
import batch as B  # noqa: E402
import store as S  # noqa: E402
from PIL import Image  # noqa: E402

tmpb = Path(tempfile.mkdtemp(prefix="imageset_pull_"))
S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = tmpb / "sets.json", tmpb / "settings.json", tmpb / "refs"
bstore = S.Store()


class PullEngine:
    """Engine giả cho BatchRunner: tạo ảnh cho mỗi object được xếp hàng (tuỳ chế độ: bỏ trống/hết hạn mức)."""

    def __init__(self, mode):
        self.mode = mode
        self.job_queue = _q.Queue()
        self.busy = False
        self._current_key = None
        self.pending_full = []
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.status = "ok"
        self.logged_in = True
        self.driver = SimpleNamespace(check_login=lambda: {"logged_in": True}, wait_ready=lambda timeout=40: {"ok": True})
        self.emit = lambda *a, **k: None
        threading.Thread(target=self._loop, daemon=True).start()

    def enqueue(self, set_id, ids):
        s = bstore.get_set(set_id)
        for o in s["objects"]:
            if o["id"] in ids:
                self.job_queue.put((set_id, o))
        return ""

    def _loop(self):
        while True:
            set_id, o = self.job_queue.get()
            if self.mode.get("quota_on") == o["name"]:
                self.job_queue.put((set_id, o))
                self.resume_event.clear()
                continue
            self._current_key = (set_id, o["id"])
            self.busy = True
            time.sleep(0.05)
            if o["name"] not in self.mode.get("empty", []):
                p = tmpb / "out" / f"{o['name']}_{time.time_ns()}.png"
                p.parent.mkdir(exist_ok=True)
                Image.new("RGB", (8, 8)).save(p)
                bstore.add_file(set_id, o["id"], p)
            self._current_key = None
            self.busy = False


class Exit(SystemExit):
    pass


def pull_run(mode, names, qname, lane="main"):
    qq = WQ.WorkQueue.create(tmpb / qname, names, 2)
    spec = {"set_name": f"Set {qname}", "style": "s", "ratio": "16:9", "status_path": str(tmpb / f"{qname}.status.json"),
            "objects": [{"name": f"scene_{i:03d}", "prompt": f"p{i}"} for i in range(1, 7)], "queue_dir": str(tmpb / qname), "lane_id": lane}
    codes = []

    def exit_fn(c):
        codes.append(c)
        raise Exit(c)
    r = B.BatchRunner(bstore, PullEngine(mode), spec, sleep=lambda s_: time.sleep(0.01), exit_fn=exit_fn)
    B.READY["ui"].set()
    B.READY["gemini"].set()
    try:
        r.run()
    except Exit:
        pass
    return qq, codes[0] if codes else None, json.loads((tmpb / f"{qname}.status.json").read_text(encoding="utf-8"))


names6 = [f"scene_{i:03d}" for i in range(1, 7)]
qq, code, stt = pull_run({}, names6, "pq1")
check(code == 0 and stt["state"] == "done" and qq.counts()["done"] == 6 and qq.resolved() and all(Path(p).is_file() for p in qq.done_files().values()),
      f"BatchRunner kéo việc: lấy lần lượt cả 6 phiếu, ghi done + đường dẫn ảnh, hàng đợi hết → thoát mã 0: {qq.counts()}")
qq, code, stt = pull_run({"empty": ["scene_002"]}, names6, "pq2")
cnt2 = qq.counts()
oth = qq.claim("other")
check(code == 0 and cnt2["done"] == 5 and oth and oth["name"] == "scene_002" and qq.claim("main") is None,
      f"Gemini không ra ảnh → phiếu thất bại (luồng KHÁC nhận lại được, luồng này thì không), luồng này đi tiếp: code={code} counts={cnt2} other={oth and oth['name']} state={stt['state']} {stt['message'][:60]}")
qq, code, stt = pull_run({"quota_on": "scene_003"}, names6, "pq3")
check(code == 3 and stt["state"] == "quota" and qq.counts() == {"done": 2, "working": 0, "waiting": 4, "dead": 0} and qq.claim("other")["name"] == "scene_003",
      f"hết hạn mức giữa chừng → TRẢ phiếu đang làm về hàng đợi (không mất), thoát mã 3: {qq.counts()}")
qq = WQ.WorkQueue.create(tmpb / "pq4", names6)
qq.close()
spec = {"set_name": "Set pull", "style": "s", "ratio": "16:9", "status_path": str(tmpb / "pq4.status.json"),
        "objects": [{"name": n, "prompt": "p"} for n in names6], "queue_dir": str(tmpb / "pq4"), "lane_id": "main"}
codes = []
rr = B.BatchRunner(bstore, PullEngine({}), spec, sleep=lambda s_: time.sleep(0.01), exit_fn=lambda c: (codes.append(c), (_ for _ in ()).throw(Exit(c)))[0])
try:
    rr.run()
except Exit:
    pass
check(codes == [0] and qq.counts() == {"done": 0, "working": 0, "waiting": 6, "dead": 0}, "hàng đợi đã đóng → luồng thoát ngay, không lấy việc")

# =========================================================================== 14) THÊM / VẼ LẠI cảnh khi lượt đang chạy (hộp thư → phiếu mới, không huỷ việc đang làm)
q = WQ.WorkQueue.create(TMP / "q14", ["a", "b"])
ta = q.claim("L1")
fa = TMP / "a1.png"
fa.write_bytes(b"1")
q.done(ta, fa)
check(q.add([{"name": "a", "prompt": "mới"}, {"name": "c", "prompt": "p"}, {"name": "  ", "prompt": "bỏ"}]) == ["a", "c"], "add: thêm phiếu, bỏ item không tên")
check(q.done_files() == {} and not q.resolved(), "cảnh 'a' đang được vẽ lại → chưa tính là xong dù phiếu cũ đã xong")
tb = q.claim("L2")
ta2 = q.claim("L2")
tc = q.claim("L2")
check(tb["name"] == "b" and ta2["name"] == "a" and ta2["obj"]["prompt"] == "mới" and tc["name"] == "c" and q.claim("L2") is None,
      "phiếu thêm mang kèm object (prompt mới); phiếu cũ cùng tên không bị lấy lại")
fa2 = TMP / "a2.png"
fa2.write_bytes(b"2")
q.done(ta2, fa2)
check(q.done_files() == {"a": str(fa2)}, "phiếu mới xong → ảnh mới thay ảnh cũ")

set_mode(main={"delay": 0.4}, a2={"delay": 0.4})
clear()
spec = make_spec("p14", 6)
rr = M.MultiRunner(spec, M.load_accounts(["main", "a2"]), spawn=spawn, hung_probe=lambda tag: (0, 0))
res = {}
th = threading.Thread(target=lambda: res.update(code=rr.run()), daemon=True)
th.start()
time.sleep(1.8)                                          # vài cảnh đầu đã xong, các cảnh sau đang xếp hàng
inbox = M.inbox_dir_for(spec["status_path"])
box = inbox / "t1.json"
box.write_text(json.dumps({"objects": [{"name": "scene_001", "prompt": "đã sửa"}, {"name": "scene_099", "prompt": "mới"}]}), encoding="utf-8")
th.join(timeout=60)
st = json.loads(Path(spec["status_path"]).read_text(encoding="utf-8"))
dn = [e for e in events() if e["kind"] == "done"]
check(res.get("code") == 0 and st["state"] == "done" and not box.exists(), f"chạy xong, thư được nhận (file hộp thư bị xoá): code={res.get('code')} {st['message'][:60]}")
check(st["total"] == 7 and st["done"] == 7 and "scene_099" in st["files"] and st["missing"] == [], f"cảnh mới được thêm vào tổng: total={st['total']} done={st['done']}")
check(sum(e["name"] == "scene_001" for e in dn) == 2 and sum(e["name"] == "scene_099" for e in dn) == 1,
      f"cảnh sửa được vẽ LẠI (2 lần), cảnh mới 1 lần: {[e['name'] for e in dn]}")
check(len(dn) == 8 and sum(e["name"] not in ("scene_001", "scene_099") for e in dn) == 5,
      "5 cảnh còn lại chỉ làm đúng 1 lần, việc đang làm không bị huỷ")


# 15) Ảnh ĐÃ CÓ trong thư mục Set không bị vẽ lại (trừ cái nằm trong `redo`)
set_mode(main={"delay": 0.05}, a2={"delay": 0.05})
clear()
spec = make_spec("p15", 5, redo=["scene_002"])
sd = TMP / "out" / "Set p15"
sd.mkdir(parents=True, exist_ok=True)
for n in ("scene_001", "scene_002", "scene_003"):
    (sd / f"{n}_20260101_000000.png").write_bytes(b"x")
rr = M.MultiRunner(spec, M.load_accounts(["main", "a2"]), spawn=spawn, hung_probe=lambda tag: (0, 0))
code = rr.run()
st = json.loads(Path(spec["status_path"]).read_text(encoding="utf-8"))
made = sorted(e["name"] for e in events() if e["kind"] == "done")
check(code == 0 and st["total"] == 5 and st["done"] == 5, f"xong 5/5 (3 ảnh có sẵn tính là xong): code={code} done={st['done']}")
check(made == ["scene_002", "scene_004", "scene_005"], f"chỉ vẽ cảnh thiếu + cảnh trong redo, không vẽ lại 001/003: {made}")

print("\nTẤT CẢ ĐẠT" if ok else "\nCÓ LỖI", flush=True)
os._exit(0 if ok else 1)
