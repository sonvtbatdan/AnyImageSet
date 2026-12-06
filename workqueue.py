"""
Hàng đợi việc DÙNG CHUNG giữa bộ điều phối (multi.py) và các luồng ImageSet (batch.py, chế độ kéo việc `queue_dir`).

Mỗi object cần vẽ là một PHIẾU; luồng nào rảnh thì tự LẤY phiếu kế tiếp (không chia sẵn) nên luồng nhanh làm nhiều hơn, luồng chậm / đang chờ
đăng nhập không kéo chậm cả nhóm, luồng chạm hạn mức trả phiếu lại cho luồng khác.

NGUYÊN TẮC AN TOÀN (không dùng đổi tên file để nhận việc: trên Windows hai tiến trình đổi tên CÙNG một file có thể cùng báo thành công):
  • Nhận việc = tạo file khoá `claims/<số>.<lượt>.json` bằng cờ O_EXCL — nguyên tử thật sự, đúng MỘT người tạo được.
  • Mọi file khác chỉ có MỘT người ghi (chủ khoá, hoặc điều phối khi luồng đã chết) và không bao giờ bị sửa/đổi tên → không có tranh chấp.

    tickets/<số>.json            phiếu (bất biến): {"name", "obj"?}  — `obj` (tuỳ chọn) = {name,prompt,refs} của object, có khi phiếu được THÊM giữa chừng
                                 (add): luồng nạp nó vào Set trước khi vẽ nên không cần biết trước prompt lúc khởi động
    claims/<số>.<lượt>.json      khoá nhận việc lượt <lượt> của phiếu: {"lane", "ts"}
    retired/<số>.<lượt>.json     lượt đó KẾT THÚC mà chưa xong: {"kind": "fail"|"release", "lane", "reason"} → phiếu sang lượt kế, nhận lại được
    done/<số>.json               xong: {"name", "path", "lane", "ts"}
    closed                       điều phối đặt khi mọi phiếu đã xong/bỏ → các luồng thoát
    meta.json                    {"max_attempts"}
  Một tên có thể có NHIỀU phiếu (vẽ lại cảnh đã sửa): chỉ phiếu MỚI NHẤT (số lớn nhất) của tên đó tính; phiếu cũ chưa ai nhận bị bỏ qua.
  Lượt hiện tại của phiếu = số lượt đã kết thúc liên tiếp từ 0. `fail` tính một lần THẤT BẠI và ghi nhớ luồng đã thử (luồng đó không nhận lại phiếu
  này); `release` (hết hạn mức, bị dừng, luồng chết) KHÔNG tính thất bại. Phiếu thất bại ≥ max_attempts lần = bỏ hẳn.
"""

import json
import os
import shutil
import time
from pathlib import Path

DIRS = ("tickets", "claims", "retired", "done")


class WorkQueue:
    def __init__(self, root):
        self.root = Path(root)
        for d in DIRS:
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.max_attempts = int((self._read(self.root / "meta.json") or {}).get("max_attempts", 2))
        self._file_cache = {}

    @classmethod
    def create(cls, root, names: list, max_attempts: int = 2) -> "WorkQueue":
        """Tạo hàng đợi MỚI (xoá hàng đợi cũ ở `root`) với mỗi tên một phiếu, theo đúng thứ tự `names`."""
        root = Path(root)
        shutil.rmtree(root, ignore_errors=True)
        (root / "tickets").mkdir(parents=True, exist_ok=True)
        cls._write(root / "meta.json", {"max_attempts": int(max_attempts)})
        for i, n in enumerate(names, 1):
            cls._write(root / "tickets" / f"{i:05d}.json", {"name": n})
        return cls(root)

    # ------------------------------------------------------------------ tiện ích file
    @staticmethod
    def _read(path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write(path, data):
        """Ghi file (một người ghi duy nhất cho mỗi đường dẫn): tạm rồi os.replace, thử lại khi Windows báo bị khoá."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for _ in range(60):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.02)
        os.replace(tmp, path)

    def _cached_read(self, path: Path):
        key = str(path)
        hit = self._file_cache.get(key)
        if hit is not None:
            return hit
        data = self._read(path)
        if data is not None:
            self._file_cache[key] = data
        return data

    def _scan(self):
        """(phiếu {số: tên}, khoá {(số, lượt): lane}, kết thúc {(số, lượt): entry}, xong {số: entry}) — một lần quét thư mục."""
        tickets = {}
        for f in (self.root / "tickets").glob("*.json"):
            d = self._cached_read(f)
            if d:
                tickets[f.stem] = d["name"]
        claims = {}
        for f in (self.root / "claims").glob("*.json"):
            seq, _, g = f.stem.partition(".")
            d = self._cached_read(f)
            if d:
                claims[(seq, int(g))] = d.get("lane", "?")
        retired = {}
        for f in (self.root / "retired").glob("*.json"):
            seq, _, g = f.stem.partition(".")
            d = self._cached_read(f)
            if d:
                retired[(seq, int(g))] = d
        done = {}
        for f in (self.root / "done").glob("*.json"):
            d = self._cached_read(f)
            if d:
                done[f.stem] = d
        return tickets, claims, retired, done

    @staticmethod
    def _history(seq, retired):
        """(lượt hiện tại, các lần thất bại [entry…]) của phiếu."""
        g, fails = 0, []
        while (seq, g) in retired:
            if retired[(seq, g)].get("kind") == "fail":
                fails.append(retired[(seq, g)])
            g += 1
        return g, fails

    @staticmethod
    def _latest(tickets):
        """{số: tên} chỉ giữ phiếu MỚI NHẤT của mỗi tên (phiếu thêm sau thay thế phiếu cũ cùng tên)."""
        newest = {}
        for seq in sorted(tickets):
            newest[tickets[seq]] = seq
        return {seq: name for name, seq in newest.items()}

    def add(self, items: list) -> list:
        """THÊM phiếu giữa chừng (mỗi item {name, prompt, refs?}); tên đã có thì phiếu mới thay phiếu cũ (vẽ lại). Chỉ điều phối gọi.
        Trả danh sách tên đã thêm."""
        tickets = self._scan()[0]
        nxt = max([int(k) for k in tickets] or [0])
        names = []
        for it in items:
            name = (it.get("name") or "").strip()
            if not name:
                continue
            nxt += 1
            self._write(self.root / "tickets" / f"{nxt:05d}.json", {"name": name, "obj": dict(it, name=name)})
            names.append(name)
        return names

    # ------------------------------------------------------------------ phía luồng
    def claim(self, lane: str):
        """Lấy phiếu đầu tiên còn việc mà `lane` chưa từng làm hỏng và chưa quá max_attempts; trả dict {name, seq, gen, lane, tried} hoặc None."""
        tickets, claims, retired, done = self._scan()
        tickets = self._latest(tickets)
        for seq in sorted(tickets):
            if seq in done:
                continue
            g, fails = self._history(seq, retired)
            tried = [e.get("lane") for e in fails]
            if lane in tried or len(fails) >= self.max_attempts or (seq, g) in claims:
                continue
            try:
                fd = os.open(self.root / "claims" / f"{seq}.{g}.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue                                    # người khác nhanh hơn
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"lane": lane, "ts": time.time()}))
            return {"name": tickets[seq], "seq": seq, "gen": g, "lane": lane, "tried": tried, "obj": self._ticket_obj(seq)}
        return None

    def _ticket_obj(self, seq):
        return (self._read(self.root / "tickets" / f"{seq}.json") or {}).get("obj")

    def done(self, t, path):
        self._write(self.root / "done" / f"{t['seq']}.json", {"name": t["name"], "path": str(path), "lane": t["lane"], "ts": time.time()})

    def fail(self, t, reason: str):
        self._write(self.root / "retired" / f"{t['seq']}.{t['gen']}.json", {"kind": "fail", "lane": t["lane"], "reason": str(reason)[:300], "ts": time.time()})

    def release(self, t):
        """Trả phiếu (hết hạn mức, bị dừng): KHÔNG tính là thất bại, luồng khác (kể cả chính nó sau này) nhận lại được."""
        self._write(self.root / "retired" / f"{t['seq']}.{t['gen']}.json", {"kind": "release", "lane": t["lane"], "ts": time.time()})

    def resolved(self) -> bool:
        """Mọi phiếu đã xong hoặc đã hỏng quá max_attempts → không còn gì để làm (luồng có thể thoát)."""
        tickets, _, retired, done = self._scan()
        tickets = self._latest(tickets)
        return all(seq in done or len(self._history(seq, retired)[1]) >= self.max_attempts for seq in tickets)

    def stuck(self, lane: str) -> bool:
        """`lane` không còn phiếu nào được phép nhận (đã thử hỏng hết các phiếu còn lại) VÀ không có phiếu nào đang được luồng khác làm dở
        (nên cũng không còn gì có thể được trả lại) → luồng này không còn việc gì để chờ, có thể thoát. Phiếu chờ mà luồng khác nhận được thì
        luồng khác tự lo (điều phối mở lại luồng này nếu sau đó có phiếu bị trả)."""
        tickets, claims, retired, done = self._scan()
        tickets = self._latest(tickets)
        for seq in tickets:
            if seq in done:
                continue
            g, fails = self._history(seq, retired)
            if len(fails) >= self.max_attempts:
                continue
            if (seq, g) in claims:
                return False                              # đang có người làm: có thể bị trả lại → chờ
            if lane not in [e.get("lane") for e in fails]:
                return False                              # còn phiếu mình nhận được
        return True

    # ------------------------------------------------------------------ phía điều phối
    def release_lane(self, lane: str) -> int:
        """Luồng `lane` đã CHẾT/bị đóng: kết thúc (release) mọi lượt nó còn giữ dở để phiếu quay lại hàng đợi. Chỉ gọi khi chắc chắn luồng không còn chạy."""
        tickets, claims, retired, done = self._scan()
        n = 0
        for (seq, g), owner in claims.items():
            if owner == lane and seq not in done and (seq, g) not in retired:
                self._write(self.root / "retired" / f"{seq}.{g}.json", {"kind": "release", "lane": lane, "ts": time.time(), "by": "coordinator"})
                n += 1
        return n

    def dead(self, usable_lanes: list = None) -> dict:
        """{tên: lý do} các phiếu bỏ hẳn: hỏng ≥ max_attempts lần, hoặc mọi luồng còn dùng được (`usable_lanes`) đều đã thử mà vẫn hỏng."""
        tickets, claims, retired, done = self._scan()
        out = {}
        for seq, name in self._latest(tickets).items():
            if seq in done:
                continue
            g, fails = self._history(seq, retired)
            if not fails:
                continue
            tried = {e.get("lane") for e in fails}
            if len(fails) >= self.max_attempts or (usable_lanes is not None and all(l in tried for l in usable_lanes)):
                out[name] = fails[-1].get("reason") or "thất bại"
        return out

    def done_files(self) -> dict:
        tickets, _, _, done = self._scan()
        out = {}
        for seq in self._latest(tickets):                       # chỉ phiếu mới nhất của mỗi tên: cảnh đang được vẽ lại chưa tính là xong
            d = done.get(seq)
            if d and d.get("path") and Path(d["path"]).is_file():
                out[d["name"]] = d["path"]
        return out

    def done_by_lane(self) -> dict:
        out = {}
        for d in self._scan()[3].values():
            out[d.get("lane", "?")] = out.get(d.get("lane", "?"), 0) + 1
        return out

    def counts(self) -> dict:
        """Số phiếu theo trạng thái: done · working (đang có luồng làm) · waiting (chờ ai đó lấy, kể cả bị trả/thất bại nhưng còn lượt) · dead (bỏ hẳn)."""
        tickets, claims, retired, done = self._scan()
        c = {"done": 0, "working": 0, "waiting": 0, "dead": 0}
        for seq in self._latest(tickets):
            if seq in done:
                c["done"] += 1
                continue
            g, fails = self._history(seq, retired)
            if len(fails) >= self.max_attempts:
                c["dead"] += 1
            elif (seq, g) in claims:
                c["working"] += 1
            else:
                c["waiting"] += 1
        return c

    def close(self):
        (self.root / "closed").write_text("1", encoding="utf-8")

    def is_closed(self) -> bool:
        return (self.root / "closed").exists()
