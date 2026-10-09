"""Chạy:  python tests/test_multi_gui.py   (từ thư mục ImageSet, bằng .venv)

Tạo ảnh NHIỀU TÀI KHOẢN từ GIAO DIỆN (main.Api.generate): tài khoản chính chạy ngay trong Engine của giao diện (LocalProc), các tài khoản
khác là tiến trình con (giả); ảnh được nạp vào Set, trạng thái 'busy/đang chờ' trong snapshot, Dừng, hết hạn mức, và API quản lý tài khoản.
Engine + Store THẬT (driver Gemini giả), không cần Gemini."""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="imageset_gui_"))

import accounts as ACC  # noqa: E402

ACC.REGISTRY = TMP / "accounts.json"
ACC.APP_DIR = TMP / "app"
(TMP / "app").mkdir()

import core_gemini as core  # noqa: E402

core.DATA_DIR = TMP / "data"
core.DATA_DIR.mkdir()
core.set_output_dir(TMP / "out")

import engine as E  # noqa: E402
import multi as M  # noqa: E402
import store as S  # noqa: E402

S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = TMP / "sets.json", TMP / "settings.json", TMP / "refs"
M.POLL_S = 0.2
import main as MAIN  # noqa: E402

ok = True


def check(c, msg):
    global ok
    print(("PASS  " if c else "FAIL  ") + msg, flush=True)
    ok = ok and bool(c)


class FakeDriver:
    def __init__(self, window, log=None):
        pass


# --------------------------------------------------------------------------- Engine thật, "Gemini" giả: enqueue → tạo file như thật
store = S.Store()
eng = E.Engine(store, None, FakeDriver)
shown = []
eng.show_gemini = lambda: shown.append(1)
local_calls = []


def fake_enqueue(set_id, obj_ids):
    local_calls.append(list(obj_ids))
    s = store.get_set(set_id)
    objs = [o for o in s["objects"] if o["id"] in set(obj_ids)]
    out = core.get_output_dir() / core.safe_name(s["name"])
    out.mkdir(parents=True, exist_ok=True)
    mode = json.loads((TMP / "mode.json").read_text(encoding="utf-8")).get("main", {}) if (TMP / "mode.json").exists() else {}

    def work():
        eng.busy = True
        made = 0
        for o in objs:
            if mode.get("quota_after") is not None and made >= mode["quota_after"]:
                eng.resume_event.clear()
                break
            eng._current_key = (set_id, o["id"])
            time.sleep(mode.get("delay", 0.2))
            p = out / f"{o['name']}_local_{time.time_ns()}.png"
            p.write_bytes(b"local")
            store.add_file(set_id, o["id"], p)
            eng.rev += 1
            made += 1
        eng._current_key = None
        eng.busy = False
    threading.Thread(target=work, daemon=True).start()
    return ""


eng.enqueue = fake_enqueue
api = MAIN.Api(store, [None])
api._engine = eng

FAKE = TMP / "fake_worker.py"
FAKE.write_text(textwrap.dedent('''
    import json, os, sys, time
    from pathlib import Path
    sys.path.insert(0, os.environ["IMAGESET_ROOT"])
    import workqueue as WQ
    argv = sys.argv
    spec = json.loads(Path(argv[argv.index("--batch") + 1]).read_text(encoding="utf-8"))
    prof = argv[argv.index("--profile") + 1] if "--profile" in argv else ""
    mode = json.loads(Path(os.environ["FAKE_MODE"]).read_text(encoding="utf-8")).get(prof, {})
    out = Path(spec["output_dir"]) / spec["set_name"]; out.mkdir(parents=True, exist_ok=True)
    status = Path(spec["status_path"]); made = 0
    def write(state, msg):
        status.write_text(json.dumps({"state": state, "message": msg, "total": 0, "done": made, "missing": [], "files": {}, "errors": [], "round": 1,
                                      "updated": time.time(), "pid": os.getpid()}), encoding="utf-8")
    write("starting", "…")
    q = WQ.WorkQueue(spec["queue_dir"]); lane = spec["lane_id"]
    while not q.is_closed():
        t = q.claim(lane)
        if t is None:
            if q.resolved() or q.stuck(lane): break
            write("running", "chờ việc"); time.sleep(0.2); continue
        if mode.get("quota_after") is not None and made >= mode["quota_after"]:
            q.release(t); write("quota", "hết hạn mức"); sys.exit(3)
        time.sleep(mode.get("delay", 0.2))
        p = out / f"{t['name']}_{prof}_{time.time_ns()}.png"; p.write_bytes(b"x")
        q.done(t, p); made += 1; write("running", f"tạo {t['name']}")
    write("done", "xong"); sys.exit(0)
''').lstrip(), encoding="utf-8")
os.environ.update(FAKE_MODE=str(TMP / "mode.json"), IMAGESET_WORKER_CMD=json.dumps([sys.executable, str(FAKE)]), IMAGESET_ROOT=str(ROOT))


def set_mode(**kw):
    (TMP / "mode.json").write_text(json.dumps(kw), encoding="utf-8")


def make_set(name, n):
    s = store.create_set(name)
    store.update_set(s["id"], style="noir", ratio="16:9")
    store.import_objects(s["id"], [{"name": f"obj{i:02d}", "prompt": f"prompt {i}"} for i in range(1, n + 1)])
    return store.get_set(s["id"])


def wait_idle(timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if eng.multi is None and api._multi_run is None:
            return True
        time.sleep(0.1)
    return False


# --------------------------------------------------------------------------- 1) chỉ 1 tài khoản bật → đường cũ (Engine.enqueue)
set_mode()
s1 = make_set("Set 1 tai khoan", 4)
ids1 = [o["id"] for o in s1["objects"]]
r = api.generate(s1["id"], ids1)
time.sleep(1.2)
check(r["ok"] and local_calls and local_calls[-1] == ids1 and eng.multi is None, "1 tài khoản bật → dùng Engine như cũ (không điều phối)")

# --------------------------------------------------------------------------- 2) 3 tài khoản → nhiều luồng
for _ in range(2):
    ACC.add()
set_mode(main={"delay": 0.3}, a2={"delay": 0.3}, a3={"delay": 0.3})
s2 = make_set("Set nhieu tai khoan", 12)
ids2 = [o["id"] for o in s2["objects"]]
local_calls.clear()
rev0 = eng.rev
r = api.generate(s2["id"], ids2)
snap = eng.snapshot()
check(r["ok"] and snap["busy"] and snap["multi"] and len(snap["waiting"]) == 12, f"snapshot khi đang chạy: busy={snap['busy']} multi={snap['multi']} đang chờ={len(snap['waiting'])}")
mid = None
t0 = time.time()
while time.time() - t0 < 6:
    sn = eng.snapshot()
    if sn["multi"] and len(sn["waiting"]) < 12 and "luồng" in (sn["progress"] or ""):
        mid = sn
        break
    time.sleep(0.1)
check(mid is not None and "3 luồng" in mid["progress"], f"giữa chừng: tiến độ '{mid and mid['progress']}', số 'đang chờ' giảm")
done = wait_idle()
s2 = store.get_set(s2["id"])
have = {o["name"]: [f for f in o["files"] if Path(f).exists()] for o in s2["objects"]}
check(done and all(len(v) == 1 for v in have.values()), f"xong: cả 12 object có đúng 1 ảnh: {sum(len(v) for v in have.values())}/12")
who = {Path(v[0]).stem.split("_")[1] if "_local_" not in v[0] else "local" for v in have.values()}
check("local" in who and len(who) >= 2, f"ảnh đến từ nhiều luồng: tài khoản chính chạy trong giao diện (local) cùng các tài khoản khác: {who}")
check(local_calls and all(len(c) == 1 for c in local_calls), f"luồng chính kéo TỪNG object một qua Engine: {len(local_calls)} lần enqueue, mỗi lần 1 object")
check(all(str(Path(v[0]).parent) == str(core.get_output_dir() / "Set nhieu tai khoan") for v in have.values()), "mọi ảnh nằm chung thư mục ảnh của Set")
check(eng.rev > rev0 and eng.multi is None and api._multi_run is None, "rev tăng (giao diện tự làm mới), trạng thái nhiều luồng được dọn")
evs = eng.snapshot()["events"]
check(any(e["kind"] == "toast" and "12/12" in e["title"] for e in evs), f"thông báo hoàn thành: {[e['title'] for e in evs][:3]}")

# --------------------------------------------------------------------------- 3) object đã có ảnh vẫn được tạo thêm (như bấm Tạo lần nữa)
local_calls.clear()
r = api.generate(s2["id"], ids2[:4])
wait_idle()
s2 = store.get_set(s2["id"])
check(all(len([f for f in o["files"] if Path(f).exists()]) == 2 for o in s2["objects"][:4]) and all(len(o["files"]) == 1 for o in s2["objects"][4:]),
      "chọn lại 4 object đã có ảnh → mỗi cái thêm MỘT ảnh mới (không bỏ qua), các object khác không đổi")
eng.snapshot()

# --------------------------------------------------------------------------- 4) tài khoản a2 hết hạn mức → a3 và chính làm nốt
set_mode(main={"delay": 0.2}, a2={"delay": 0.2, "quota_after": 0}, a3={"delay": 0.2})
s4 = make_set("Set quota", 9)
ids4 = [o["id"] for o in s4["objects"]]
r = api.generate(s4["id"], ids4)
wait_idle()
s4 = store.get_set(s4["id"])
check(all(len(o["files"]) >= 1 for o in s4["objects"]), "a2 hết hạn mức ngay → phần của a2 do luồng khác làm nốt, đủ 9/9")
eng.snapshot()

# --------------------------------------------------------------------------- 5) Dừng
set_mode(main={"delay": 3}, a2={"delay": 3}, a3={"delay": 3})
s5 = make_set("Set dung", 9)
ids5 = [o["id"] for o in s5["objects"]]
r = api.generate(s5["id"], ids5)
time.sleep(1.5)
check(api.generate(s5["id"], ids5)["ok"] is False, "đang chạy nhiều luồng → bấm tạo tiếp bị từ chối rõ ràng")
api.stop()
check(wait_idle(30), "Dừng → điều phối thoát, giao diện hết trạng thái nhiều luồng")
evs = eng.snapshot()["events"]
check(any("dừng" in e["title"].lower() for e in evs), f"báo 'Đã dừng': {[e['title'] for e in evs][:3]}")
eng.resume_event.set()
eng.cancel_flag.clear()

# --------------------------------------------------------------------------- 6) object thiếu prompt → báo lỗi, không chạy
s6 = make_set("Set thieu prompt", 3)
store.update_object(s6["id"], s6["objects"][1]["id"], prompt="")
store.get_set(s6["id"])["objects"][1]["prompt"] = ""
r = api.generate(s6["id"], [o["id"] for o in store.get_set(s6["id"])["objects"]])
check(r["ok"] is False and "chưa có prompt" in r["error"] and eng.multi is None, f"object thiếu prompt → báo lỗi, không mở luồng: {r['error']}")

# --------------------------------------------------------------------------- 7) API quản lý tài khoản
r = api.accounts_list()
check(r["enabled"] == 3 and [a["id"] for a in r["accounts"]] == ["main", "a2", "a3"], f"accounts_list: {[a['id'] for a in r['accounts']]}")
r = api.account_add("Nick mới", "n@gmail.com")
check(len(r["accounts"]) == 4 and r["accounts"][3]["label"] == "Nick mới", "account_add")
r = api.account_update("a4", {"enabled": False, "label": "Đổi tên", "bậy": 1})
check(r["enabled"] == 3 and r["accounts"][3]["label"] == "Đổi tên", "account_update (bỏ qua trường lạ)")
check("error" in api.account_update("zz", {"enabled": True}), "account_update id lạ → lỗi")
launched = []
subprocess.Popen = lambda cmd, **k: launched.append(cmd)
r = api.account_login("a3")
check(r.get("how") == "window" and launched and "--login" in launched[0] and launched[0][launched[0].index("--profile") + 1] == "a3", "account_login tài khoản phụ → mở cửa sổ --login --profile")
r = api.account_login("main")
check(r.get("how") == "main" and shown, "account_login tài khoản chính → hiện cửa sổ Gemini của giao diện")
r = api.account_remove("a4")
check(len(r["accounts"]) == 3, "account_remove")
check("error" in api.account_remove("main"), "không xoá được tài khoản chính")

print("\nTẤT CẢ ĐẠT" if ok else "\nCÓ LỖI", flush=True)
os._exit(0 if ok else 1)
