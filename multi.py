"""
Tạo ảnh NHIỀU LUỒNG theo NHIỀU TÀI KHOẢN Gemini (không giới hạn số tài khoản; xem accounts.py).

MultiRunner tạo MỘT hàng đợi việc chung (workqueue.py — mỗi object cần vẽ là một phiếu) rồi mở MỖI tài khoản một tiến trình ImageSet riêng
(`main.py --batch <spec luồng> --background [--profile <hồ sơ>]`; tài khoản chính không cần --profile). Các luồng TỰ LẤY phiếu kế tiếp khi rảnh
(chế độ kéo việc của batch.py) nên việc được cân bằng liên tục: luồng nhanh làm nhiều hơn, luồng đang chờ đăng nhập không làm chậm nhóm, luồng
chạm hạn mức trả phiếu lại cho luồng khác ngay lập tức. Điều phối còn:
  • phiếu thất bại (Gemini không trả ảnh) → xếp lại cho một luồng KHÁC chưa thử nó (tối đa max_attempts lần, mặc định 2), không được thì bỏ hẳn;
  • luồng chết / treo ("not responding") / bị đóng → trả mọi phiếu nó đang giữ về hàng đợi; luồng treo được mở lại (tối đa MAX_RESTARTS lần);
  • gộp ảnh về MỘT thư mục và MỘT file trạng thái cùng định dạng batch thường (xem batch.py) + "lanes".

Hai cách dùng:
  • Dòng lệnh / chương trình khác (AnyVideo):  main.py --batch spec.json  với spec có  "accounts": ["main", "a2", ...]  (từ 2 tài khoản trở lên)
    → tiến trình điều phối KHÔNG mở cửa sổ nào; mã thoát như batch thường: 0 done · 2 partial · 3 quota · 1 lỗi.
  • Trong giao diện ImageSet: luồng của tài khoản chính chạy NGAY trong tiến trình giao diện (spawn tuỳ biến → LocalProc), các tài khoản khác là
    tiến trình con.

spec: như batch.py (set_name, style, ratio, objects, status_path…) cộng
    accounts      [id tài khoản] — dùng các tài khoản này
    output_dir    thư mục gốc lưu ảnh cho MỌI luồng (mặc định: thư mục ảnh của ImageSet) — ảnh các luồng về chung một chỗ
    max_attempts  số lần tối đa thử MỘT object (mỗi lần ở một luồng khác nhau), mặc định 2
`objects` là các object CẦN vẽ (luôn được tạo MỚI, kể cả khi đã có ảnh). status_path: như batch thường + "lanes": [{id,label,state,message,done,restarts}].
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import accounts as ACC
import winwatch
import workqueue as WQ

POLL_S = 1.0
STALL_S = 600.0            # một luồng im (status không cập nhật) quá lâu → coi là treo
START_WAIT_S = 300.0       # chờ luồng khởi động tới lúc có status đầu tiên
HUNG_KILL_S = 45.0         # cửa sổ của luồng "not responding" liên tục chừng này giây → đóng và mở lại
MAX_RESTARTS = 2           # số lần mở lại tối đa cho MỘT luồng
EXTRA_PASSES = 2           # còn việc mà không luồng nào đang chạy → mở lại các luồng khoẻ (tối đa chừng này lần)
EXIT_WAIT_S = 30.0         # sau khi xong việc, chờ các luồng tự thoát chừng này giây rồi mới đóng
HEALTHY = ("done", "partial")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAIN_PY = Path(__file__).resolve().parent / "main.py"


def read_status(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def default_output_dir() -> Path:
    """Thư mục ảnh của hồ sơ chính (cài đặt output_dir trong settings.json, mặc định output/ cạnh app)."""
    try:
        d = json.loads((ACC.APP_DIR / "settings.json").read_text(encoding="utf-8")).get("output_dir")
        if d:
            return Path(d)
    except (OSError, ValueError, AttributeError):
        pass
    return ACC.APP_DIR / "output"


def inbox_dir_for(status_path) -> Path:
    """Thư mục 'hộp thư' của một lượt nhiều luồng: app ngoài (AnyVideo) thả file JSON {"objects":[{name,prompt,refs?}]} vào đây để THÊM/VẼ LẠI
    cảnh khi lượt đang chạy. Cùng công thức với MultiRunner.work_dir (xem __init__) — AnyVideo/imageset.py có bản sao, đổi thì đổi cả hai."""
    sp = Path(status_path)
    return sp.parent / (sp.stem + "_lanes") / "inbox"


def login_command(acc_id: str) -> list:
    """Lệnh mở cửa sổ Gemini của tài khoản để đăng nhập (main.py --login [--profile id])."""
    prof = ACC.profile_of(acc_id)
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(MAIN_PY)]
    return cmd + ["--login"] + (["--profile", prof] if prof else [])


class Lane:
    def __init__(self, acct: dict):
        self.acct = acct
        self.id = acct["id"]
        self.label = acct["label"]
        self.tag = ACC.tag_of(self.id)
        self.proc = None
        self.started = 0.0
        self.msg = None
        self.state = None
        self.hung_since = None
        self.restarts = 0
        self.final = None
        self.spec_path = None
        self.status_path = None

    def info(self, done: int = 0) -> dict:
        return {"id": self.id, "label": self.label, "state": (self.final or {}).get("state") or self.state or "starting",
                "message": (self.final or {}).get("message") or self.msg or "", "done": done, "restarts": self.restarts}


class MultiRunner:
    def __init__(self, spec: dict, accts: list, spawn=None, hung_probe=None, sleep=time.sleep, clock=time.monotonic, on_update=None):
        self.spec = spec
        self.accts = accts
        self.status_path = Path(spec["status_path"])
        self.names = [o["name"].strip() for o in spec["objects"]]
        self.output_dir = Path(spec.get("output_dir") or default_output_dir())
        self.max_attempts = int(spec.get("max_attempts", 2))
        self.work_dir = self.status_path.parent / (self.status_path.stem + "_lanes")
        self.queue_dir = self.work_dir / "queue"
        self.inbox_dir = self.work_dir / "inbox"
        self.q = None
        self.files = {}
        self.dead = {}
        self.errors = []
        self.round = 1
        self.cancelled = False
        self.spawn = spawn or self._spawn_real
        self.hung_probe = hung_probe or winwatch.windows_state
        self.sleep, self.clock = sleep, clock
        self.on_update = on_update
        self.lanes = {}
        self.unhealthy = set()
        self.restarts_total = 0
        self.last_final = {}

    # ------------------------------------------------------------------ tiến trình con
    def _spawn_real(self, lane: Lane, spec_path: Path):
        prof = ACC.profile_of(lane.id)
        override = os.environ.get("IMAGESET_WORKER_CMD")        # JSON list: lệnh thay cho `python main.py` (chỉ dùng trong test)
        cmd = json.loads(override) if override else [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(MAIN_PY)]
        cmd += ["--batch", str(spec_path), "--background"] + (["--profile", prof] if prof else [])
        return subprocess.Popen(cmd, cwd=str(ACC.APP_DIR), creationflags=NO_WINDOW, close_fds=True)

    def _launch(self, lane: Lane):
        self.work_dir.mkdir(parents=True, exist_ok=True)
        lane.spec_path = self.work_dir / f"lane_{lane.id}.spec.json"
        lane.status_path = self.work_dir / f"lane_{lane.id}.status.json"
        shard = {k: v for k, v in self.spec.items() if k not in ("accounts", "redo", "status_path")}
        shard.update(queue_dir=str(self.queue_dir), lane_id=lane.id, status_path=str(lane.status_path),
                     output_dir=str(self.output_dir), exit_when_done=True)
        lane.spec_path.write_text(json.dumps(shard, ensure_ascii=False, indent=1), encoding="utf-8")
        lane.status_path.unlink(missing_ok=True)               # trạng thái cũ không được lẫn vào lần chạy mới
        lane.proc = self.spawn(lane, lane.spec_path)
        lane.started, lane.msg, lane.state, lane.final, lane.hung_since = self.clock(), None, None, None, None

    # ------------------------------------------------------------------ trạng thái gộp
    def pending(self) -> list:
        return [n for n in self.names if n not in self.files and n not in self.dead]

    def _agg_state(self) -> str:
        live = [ln for ln in self.lanes.values() if ln.final is None]
        if live and any(ln.state == "waiting_login" for ln in live) and not any(ln.state == "running" for ln in live) and not self.files:
            return "waiting_login"
        return "running" if (self.files or any(ln.state for ln in live)) else "starting"

    def write(self, state=None, message=None):
        live = [ln for ln in self.lanes.values() if ln.final is None]
        by_lane = self.q.done_by_lane() if self.q else {}
        st = state or self._agg_state()
        if message is None:
            login = [ln.label for ln in live if ln.state == "waiting_login"]
            if st == "waiting_login" and login:
                message = "Chưa đăng nhập Gemini — hãy đăng nhập tài khoản " + ", ".join(f"«{x}»" for x in login) + " ở cửa sổ Gemini của nó."
            else:
                parts = "; ".join(f"{ln.label}: {by_lane.get(ln.id, 0)}" for ln in self.lanes.values())
                wait = f" · chờ đăng nhập: {', '.join(ln.label for ln in live if ln.state == 'waiting_login')}" if login else ""
                message = f"{len(self.files)}/{len(self.names)} ảnh · {len(live)} luồng ({parts}){wait}"
        data = {"state": st, "message": message, "total": len(self.names), "done": len(self.files), "missing": [n for n in self.names if n not in self.files],
                "files": dict(self.files), "errors": self.errors[-8:], "round": self.round, "current": None,
                "updated": time.time(), "pid": os.getpid(), "lanes": [ln.info(by_lane.get(ln.id, 0)) for ln in self.lanes.values()]}
        tmp = self.status_path.with_name(self.status_path.name + ".tmp")
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for _ in range(25):                                     # Windows: bên đọc đang mở file → os.replace tạm báo Access denied
            try:
                os.replace(tmp, self.status_path)
                break
            except PermissionError:
                time.sleep(0.04)
        if self.on_update:
            try:
                self.on_update(data)
            except Exception:  # noqa: BLE001 - lỗi ở bên nghe không được làm sập điều phối
                pass
        return data

    # ------------------------------------------------------------------ theo dõi một luồng
    def _kill(self, lane: Lane):
        p = lane.proc
        if p is not None and getattr(p, "is_local", False):
            p.kill()          # luồng chạy NGAY trong tiến trình giao diện: tuyệt đối KHÔNG taskkill (pid trùng pid của chính giao diện)
            return
        if p is not None and p.poll() is None:
            try:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
            except Exception:  # noqa: BLE001
                pass
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

    def _lane_ended(self, lane: Lane):
        """Luồng đã kết thúc (thoát, chết, bị đóng): trả mọi phiếu nó đang giữ; luồng không khoẻ thì loại khỏi nhóm."""
        released = self.q.release_lane(lane.id)
        self.last_final[lane.id] = lane.final
        if lane.final.get("state") not in HEALTHY:
            self.unhealthy.add(lane.id)
            self.errors.append(f"{lane.label} dừng ({lane.final.get('state')}): {str(lane.final.get('message') or '')[:120]}"
                               + (f" — {released} việc đang làm dở được chuyển cho luồng khác." if released else ""))

    def _step_lane(self, lane: Lane):
        proc = lane.proc
        stt = read_status(lane.status_path)
        if stt:
            lane.msg, lane.state = stt.get("message"), stt.get("state")
            if proc.poll() is None and time.time() - float(stt.get("updated", time.time())) > STALL_S:
                self._kill(lane)
                lane.final = {"state": "error", "message": f"{lane.label}: ImageSet không cập nhật trạng thái quá {int(STALL_S // 60)} phút (có thể treo)."}
                return self._lane_ended(lane)
        elif self.clock() - lane.started > START_WAIT_S and proc.poll() is None:
            self._kill(lane)
            lane.final = {"state": "error", "message": f"{lane.label}: ImageSet không khởi động được (không thấy trạng thái sau {int(START_WAIT_S // 60)} phút)."}
            return self._lane_ended(lane)
        if proc.poll() is None and not getattr(proc, "is_local", False):
            total, hung = self.hung_probe(lane.tag)
            if total and hung == total:
                lane.hung_since = lane.hung_since or self.clock()
                if self.clock() - lane.hung_since >= HUNG_KILL_S:
                    self._kill(lane)
                    self.q.release_lane(lane.id)
                    if lane.restarts >= MAX_RESTARTS:
                        lane.final = {"state": "error", "message": f"{lane.label}: ImageSet bị treo (not responding) {MAX_RESTARTS + 1} lần liên tiếp."}
                        return self._lane_ended(lane)
                    lane.restarts += 1
                    self.restarts_total += 1
                    self.errors.append(f"{lane.label}: 'not responding' quá {int(HUNG_KILL_S)}s — đã đóng và mở lại ({lane.restarts}/{MAX_RESTARTS}).")
                    self.sleep(3.0)
                    return self._launch(lane)
            else:
                lane.hung_since = None
        if proc.poll() is not None and lane.final is None:
            fin = read_status(lane.status_path)
            code = proc.returncode
            lane.final = fin if (fin and fin.get("state") in ("done", "partial", "quota", "error")) else {
                "state": {0: "done", 2: "partial", 3: "quota"}.get(code, "error"),
                "message": f"{lane.label}: ImageSet thoát (mã {code}) mà không báo trạng thái."}
            self._lane_ended(lane)

    # ------------------------------------------------------------------ điều phối
    def cancel(self):
        self.cancelled = True

    def _drain_inbox(self) -> int:
        """Nhận cảnh MỚI / VẼ LẠI từ hộp thư giữa lúc đang chạy: thêm phiếu vào hàng đợi chung — luồng nào rảnh tự lấy, luồng bận thì phiếu xếp hàng
        chờ (không bao giờ huỷ việc đang làm). Xoá file hộp thư = báo đã nhận. Trả số phiếu đã thêm."""
        added = 0
        for f in sorted(self.inbox_dir.glob("*.json")):
            data = read_status(f)
            if data is None:                         # file chưa ghi xong / hỏng: thử lại vòng sau (bên gửi ghi tạm rồi đổi tên nên hiếm)
                continue
            names = self.q.add([o for o in data.get("objects", []) if isinstance(o, dict)])
            for n in names:
                if n not in self.names:
                    self.names.append(n)
                self.files.pop(n, None)              # đang được vẽ lại: chưa tính là xong cho tới khi phiếu mới xong
                self.dead.pop(n, None)
            added += len(names)
            try:
                f.unlink()
            except OSError:
                pass
        return added

    def _refresh(self):
        self.files = self.q.done_files()
        usable = [i for i in self.lanes if i not in self.unhealthy]
        dead = self.q.dead(usable)
        for n, why in dead.items():
            if n not in self.dead:
                self.errors.append(f"«{n}» thất bại ở mọi luồng đã thử: {why}")
        self.dead = dead

    def run(self) -> int:
        self.q = WQ.WorkQueue.create(self.queue_dir, self.names, self.max_attempts)
        self.lanes = {a["id"]: Lane(a) for a in self.accts}
        passes = 0
        try:
            self.write("starting", f"Đang khởi động {len(self.accts)} luồng Gemini…")
            for ln in self.lanes.values():
                self._launch(ln)
            self.inbox_dir.mkdir(parents=True, exist_ok=True)
            for old in self.inbox_dir.glob("*.json"):      # hộp thư của lượt trước không được lẫn vào lượt này
                old.unlink(missing_ok=True)
            while not self.cancelled:
                if self._drain_inbox():
                    passes = 0                              # có việc mới: cho phép mở lại các luồng đã thoát vì hết việc
                for ln in self.lanes.values():
                    if ln.final is None:
                        self._step_lane(ln)
                self._refresh()
                if not self.pending():
                    if self._drain_inbox():                 # việc mới đến đúng lúc vừa xong: đừng đóng hàng đợi
                        passes = 0
                        continue
                    break
                if all(ln.final is not None for ln in self.lanes.values()):
                    # còn việc mà không luồng nào đang chạy: mở lại các luồng đã thoát bình thường (tối đa EXTRA_PASSES lần)
                    again = [ln for ln in self.lanes.values() if ln.id not in self.unhealthy]
                    if not again or passes >= EXTRA_PASSES:
                        break
                    passes += 1
                    self.round += 1
                    for ln in again:
                        self._launch(ln)
                self.write()
                self.sleep(POLL_S)
            self.q.close()                                       # mọi việc đã xong/bỏ (hoặc dừng): các luồng thấy cờ này thì thoát
            if not self.cancelled:
                end = self.clock() + EXIT_WAIT_S
                while self.clock() < end and any(ln.proc is not None and ln.proc.poll() is None for ln in self.lanes.values()):
                    self.sleep(0.3)
            return self._finish()
        except Exception as exc:  # noqa: BLE001 - mọi lỗi lạ phải thành trạng thái đọc được
            self.errors.append(f"{type(exc).__name__}: {exc}")
            self.write("error", f"Lỗi điều phối: {exc}")
            return 1
        finally:
            for ln in self.lanes.values():                       # không để tiến trình nào chạy mồ côi
                self._kill(ln)

    def _finish(self) -> int:
        self._refresh()
        left = [n for n in self.names if n not in self.files]
        n, total = len(self.files), len(self.names)
        if self.cancelled:
            self.write("error", f"Đã dừng (đã có {n}/{total} ảnh).")
            return 1
        if not left:
            self.write("done", f"Đã có đủ {n}/{total} ảnh ({len(self.accts)} tài khoản).")
            return 0
        healthy = [i for i in self.lanes if i not in self.unhealthy]
        detail = " | ".join(f"{ln.label}: {(self.last_final.get(ln.id) or {}).get('message') or (self.last_final.get(ln.id) or {}).get('state') or '?'}"
                            for ln in self.lanes.values() if ln.id in self.last_final)
        if not healthy and any((f or {}).get("state") == "quota" for f in self.last_final.values()):
            self.write("quota", f"Gemini báo hết hạn mức ở mọi tài khoản. {detail} (đã có {n}/{total} ảnh)")
            return 3
        if not healthy and not self.files:
            self.write("error", f"Mọi luồng đều lỗi. {detail}")
            return 1
        why = f" Thất bại: {', '.join(f'{k} ({v})' for k, v in list(self.dead.items())[:4])}." if self.dead else ""
        self.write("partial", f"Còn thiếu {len(left)} ảnh: " + ", ".join(left[:8]) + (" …" if len(left) > 8 else "") + f".{why} {detail} (đã có {n}/{total} ảnh)")
        return 2


class LocalProc:
    """Một luồng chạy NGAY trong tiến trình giao diện ImageSet (tài khoản chính, dùng Engine có sẵn) nhưng trông như một tiến trình con:
    poll()/returncode/kill() + ghi file trạng thái cùng định dạng worker thường. Cũng KÉO VIỆC từ hàng đợi chung như worker thường."""
    is_local = True

    def __init__(self, engine, store, set_id: str, queue_dir, lane_id: str, status_path, sleep=time.sleep):
        self.engine, self.store, self.set_id = engine, store, set_id
        self.queue_dir, self.lane_id, self.status_path = Path(queue_dir), lane_id, Path(status_path)
        self.pid = os.getpid()
        self.returncode = None
        self._killed = False
        self._sleep = sleep
        self.made = 0
        threading.Thread(target=self._run, daemon=True, name="multi-local").start()

    def poll(self):
        return self.returncode

    def kill(self):
        self._killed = True
        try:
            self.engine.stop()
        except Exception:  # noqa: BLE001
            pass

    def _write(self, state, message):
        data = {"state": state, "message": message, "total": 0, "done": self.made, "missing": [], "files": {}, "errors": [], "round": 1,
                "current": None, "updated": time.time(), "pid": self.pid}
        tmp = self.status_path.with_name(self.status_path.name + ".tmp")
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for _ in range(25):
            try:
                os.replace(tmp, self.status_path)
                return
            except PermissionError:
                time.sleep(0.04)

    def _new_file(self, name, since):
        s = self.store.get_set(self.set_id) or {"objects": []}
        for o in s["objects"]:
            if o["name"].strip() == name:
                new = [f for f in o.get("files", []) if Path(f).is_file() and Path(f).stat().st_mtime >= since - 0.05]
                return max(new, key=lambda f: Path(f).stat().st_mtime) if new else None
        return None

    def _run(self):
        q = WQ.WorkQueue(self.queue_dir)
        try:
            self._write("running", "Sẵn sàng nhận việc từ hàng đợi chung…")
            while not self._killed and not q.is_closed():
                t = q.claim(self.lane_id)
                if t is None:
                    if q.resolved() or q.stuck(self.lane_id):
                        break
                    self._write("running", f"Chờ việc từ hàng đợi chung… (đã tạo {self.made})")
                    self._sleep(2.0)
                    continue
                if t.get("obj"):                                    # phiếu thêm giữa chừng: nạp prompt mới (và ảnh tham khảo) vào Set trước khi vẽ
                    self.store.import_objects(self.set_id, [t["obj"]], on_duplicate="overwrite")
                s = self.store.get_set(self.set_id) or {"objects": []}
                obj = next((o for o in s["objects"] if o["name"].strip() == t["name"]), None)
                if obj is None:
                    q.fail(t, "không có object này trong Set")
                    continue
                if t.get("obj"):
                    refs = [r for r in (t["obj"].get("refs") or []) if r.get("images")]
                    if refs:
                        self.engine.subject_refs[obj["id"]] = refs
                    else:
                        self.engine.subject_refs.pop(obj["id"], None)
                t0 = time.time()
                err = self.engine.enqueue(self.set_id, [obj["id"]])
                if err:
                    q.fail(t, err)
                    continue
                idle, quota = 0, False
                while not self._killed:
                    self._sleep(1.0)
                    if not self.engine.resume_event.is_set():       # Engine tự tạm dừng = hết hạn mức tài khoản này
                        quota = True
                        break
                    e = self.engine
                    if (not e.job_queue.empty()) or e.busy or e._current_key is not None:
                        idle = 0
                        self._write("running", f"Đang tạo {t['name']} ({e.status})")
                        continue
                    idle += 1
                    if idle >= 3:
                        break
                if quota:
                    self.engine.stop()
                    q.release(t)
                    self._write("quota", f"Gemini báo hết hạn mức tạo ảnh (tài khoản chính, đã tạo {self.made}).")
                    self.returncode = 3
                    return
                if self._killed:
                    q.release(t)
                    break
                f = self._new_file(t["name"], t0)
                if f:
                    q.done(t, f)
                    self.made += 1
                else:
                    q.fail(t, "Gemini không trả ảnh cho object này")
            if self._killed:
                self._write("error", "Đã dừng.")
                self.returncode = 1
            else:
                self._write("done", f"Hàng đợi đã hết — luồng chính tạo {self.made} ảnh.")
                self.returncode = 0
        except Exception as exc:  # noqa: BLE001
            self._write("error", f"Lỗi luồng chính: {exc}")
            self.returncode = 1


def load_accounts(ids: list) -> list:
    """Id tài khoản (theo thứ tự cho) → các bản ghi trong sổ; id lạ bị bỏ; trùng chỉ giữ một."""
    reg = {a["id"]: a for a in ACC.load()}
    out, seen = [], set()
    for i in ids or []:
        if i in reg and i not in seen:
            seen.add(i)
            out.append(reg[i])
    return out


def run_from_spec(spec_path) -> int:
    """Điểm vào cho `main.py --batch spec.json` khi spec có từ 2 tài khoản trở lên. Trả mã thoát."""
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
    for key in ("set_name", "status_path", "objects"):
        if not spec.get(key):
            raise ValueError(f"spec thiếu '{key}'")
    accts = load_accounts(spec.get("accounts") or [])
    if not accts:
        raise ValueError("spec.accounts không có tài khoản hợp lệ nào (xem accounts.json)")
    return MultiRunner(spec, accts).run()
