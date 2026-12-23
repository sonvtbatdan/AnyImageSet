"""
Sổ TÀI KHOẢN Gemini của ImageSet — không giới hạn số tài khoản; mỗi tài khoản là một HỒ SƠ riêng (phiên đăng nhập + dữ liệu riêng,
xem core_gemini.PROFILE) nên các tài khoản chạy được SONG SONG, mỗi cái một luồng (xem multi.py).

File `accounts.json` cạnh app (ImageSet và AnyVideo cùng đọc/ghi):
    {"accounts": [{"id": "main", "label": "Tài khoản chính", "email": "", "enabled": true},
                  {"id": "a2", "label": "Gemini 2", "email": "x@gmail.com", "enabled": true}, ...]}
  • id "main" = hồ sơ mặc định (.webview_data, dữ liệu cạnh app) — luôn có, không xoá được; các id khác = tên hồ sơ (a–z, 0–9, ≤ 12 ký tự).
  • `email` chỉ để bạn nhận biết tài khoản — ImageSet KHÔNG lưu mật khẩu: đăng nhập Google làm tay một lần trong cửa sổ Gemini của
    hồ sơ đó (nút "Đăng nhập"), phiên được nhớ trong hồ sơ.
  • `enabled` = tài khoản có được dùng khi tạo ảnh nhiều luồng hay không.
Trạng thái đăng nhập: mỗi hồ sơ ghi `login.json` ({"logged_in": bool, "ts": giây}) khi tự kiểm tra Gemini (xem login_state).
"""

import json
import os
import re
import shutil
import time
from pathlib import Path

from core_gemini import APP_DIR

REGISTRY = APP_DIR / "accounts.json"
MAIN_ID = "main"
_ID_RE = re.compile(r"^[a-z0-9]{1,12}$")
TIERS = ("free", "plus", "pro")          # free: ảnh nhỏ · plus: ảnh lớn · pro: ảnh lớn + nền trong suốt thật + GIF


def _tier(x: dict) -> str:
    """Hạng tài khoản; sổ cũ chỉ có cờ `vip` → vip = plus (chọn lại Pro trong Cài đặt), còn lại = free."""
    t = str(x.get("tier") or "").lower()
    return t if t in TIERS else ("plus" if x.get("vip") else "free")


def required_tier(spec: dict) -> str:
    """Hạng THẤP NHẤT làm được việc này. `spec` = spec batch hoặc dict Set: tier/need, format, transparent."""
    if spec.get("format") == "gif" or spec.get("transparent"):
        return "pro"
    t = str(spec.get("tier") or spec.get("need") or "").lower()
    if t in TIERS:
        return t
    if spec.get("format") == "video":
        return "pro"
    return "free"


def eligible(accts: list, need: str) -> list:
    return [a for a in accts if TIERS.index(_tier(a)) >= TIERS.index(need)]


def profile_of(acc_id: str) -> str:
    """Tên hồ sơ ImageSet (tham số --profile) của tài khoản: "" cho tài khoản chính."""
    return "" if acc_id == MAIN_ID else acc_id


def storage_dir(acc_id: str) -> Path:
    p = profile_of(acc_id)
    return APP_DIR / (f".webview_data_{p}" if p else ".webview_data")


def data_dir(acc_id: str) -> Path:
    p = profile_of(acc_id)
    return APP_DIR / "profiles" / p if p else APP_DIR


def tag_of(acc_id: str) -> str:
    """Nhãn trong tiêu đề cửa sổ của hồ sơ (khớp core_gemini.PROFILE_TAG): "" cho chính, " [A2]" cho a2."""
    p = profile_of(acc_id)
    return f" [{p.upper()}]" if p else ""


def _norm(x: dict) -> dict:
    aid = str(x.get("id") or "").strip().lower()
    return {"id": aid, "label": " ".join(str(x.get("label") or aid).split())[:40] or aid,
            "email": " ".join(str(x.get("email") or "").split())[:80], "enabled": bool(x.get("enabled", True)),
            "tier": _tier(x)}


def _discover() -> list:
    """Chuyển đổi từ bản cũ: chưa có sổ mà trên đĩa đã có hồ sơ phụ (`.webview_data_<id>` — từ chế độ 2 làn trước đây) thì đưa chúng vào
    sổ làm tài khoản để GIỮ phiên đăng nhập đã có."""
    out = []
    try:
        names = sorted(p.name for p in APP_DIR.iterdir() if p.is_dir() and p.name.startswith(".webview_data_"))
    except OSError:
        return out
    for n in names:
        aid = n[len(".webview_data_"):]
        if _ID_RE.match(aid) and aid != MAIN_ID:
            out.append({"id": aid, "label": f"Gemini {aid.upper()} (từ bản cũ)", "email": "", "enabled": True})
    return out


def load() -> list:
    """Danh sách tài khoản (tài khoản chính luôn đứng đầu)."""
    try:
        raw = json.loads(REGISTRY.read_text(encoding="utf-8")).get("accounts") or []
    except (OSError, ValueError, AttributeError):
        raw = _discover() if not REGISTRY.exists() else []
    out, seen = [], set()
    for x in raw:
        if not isinstance(x, dict):
            continue
        a = _norm(x)
        if a["id"] == MAIN_ID or _ID_RE.match(a["id"]):
            if a["id"] not in seen:
                seen.add(a["id"])
                out.append(a)
    if MAIN_ID not in seen:
        out.insert(0, {"id": MAIN_ID, "label": "Tài khoản chính", "email": "", "enabled": True, "tier": "free"})
    else:
        out.sort(key=lambda a: a["id"] != MAIN_ID)
    return out


def save(accts: list):
    tmp = REGISTRY.with_name(REGISTRY.name + ".tmp")
    tmp.write_text(json.dumps({"accounts": accts}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, REGISTRY)


def enabled() -> list:
    return [a for a in load() if a["enabled"]]


def get(acc_id: str):
    return next((a for a in load() if a["id"] == acc_id), None)


def add(label: str = "", email: str = "") -> dict:
    accts = load()
    used = {a["id"] for a in accts}
    n = 2
    while f"a{n}" in used:
        n += 1
    acc = _norm({"id": f"a{n}", "label": label.strip() or f"Gemini {n}", "email": email, "enabled": True})
    save(accts + [acc])
    return acc


def update(acc_id: str, **fields) -> dict:
    accts = load()
    a = next((x for x in accts if x["id"] == acc_id), None)
    if a is None:
        raise KeyError(acc_id)
    if "label" in fields:
        a["label"] = " ".join(str(fields["label"]).split())[:40] or a["label"]
    if "email" in fields:
        a["email"] = " ".join(str(fields["email"]).split())[:80]
    if "enabled" in fields:
        a["enabled"] = bool(fields["enabled"])
    if fields.get("tier") in TIERS:
        a["tier"] = fields["tier"]
    save(accts)
    return a


def remove(acc_id: str, wipe: bool = True):
    """Xoá tài khoản khỏi sổ (không xoá được tài khoản chính). wipe=True xoá luôn phiên đăng nhập + dữ liệu hồ sơ của nó."""
    if acc_id == MAIN_ID:
        raise ValueError("Không xoá được tài khoản chính.")
    save([a for a in load() if a["id"] != acc_id])
    if wipe:
        for d in (storage_dir(acc_id), data_dir(acc_id)):
            shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ trạng thái đăng nhập
def login_state(acc_id: str):
    """{"logged_in": bool, "ts": giây} lần kiểm tra gần nhất của hồ sơ, hoặc None nếu chưa từng kiểm tra."""
    try:
        d = json.loads((data_dir(acc_id) / "login.json").read_text(encoding="utf-8"))
        return {"logged_in": bool(d.get("logged_in")), "ts": float(d.get("ts", 0))}
    except (OSError, ValueError, TypeError):
        return None


def write_login_state(logged_in: bool):
    """Ghi trạng thái đăng nhập của hồ sơ CỦA TIẾN TRÌNH NÀY (core_gemini.DATA_DIR)."""
    from core_gemini import DATA_DIR
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / "login.json").write_text(json.dumps({"logged_in": bool(logged_in), "ts": time.time()}), encoding="utf-8")
    except OSError:
        pass


def flow_credit(acc_id: str):
    """{"credits": int|None, "plan": str, "reset": str, "email": str, "ts": giây} lần kiểm tra Flow gần nhất, hoặc None."""
    try:
        d = json.loads((data_dir(acc_id) / "flow_credit.json").read_text(encoding="utf-8"))
        return {
            "credits": d.get("credits"),
            "plan": str(d.get("plan") or ""),
            "reset": str(d.get("reset") or ""),
            "email": str(d.get("email") or ""),
            "ts": float(d.get("ts", 0)),
        }
    except (OSError, ValueError, TypeError):
        return None


def write_flow_credit(info: dict, acc_id: str = None):
    """Ghi thông tin tín dụng Google Flow cho hồ sơ chỉ định (mặc định hồ sơ của tiến trình này)."""
    if acc_id is not None:
        target = data_dir(acc_id)
    else:
        from core_gemini import DATA_DIR
        target = DATA_DIR
    try:
        target.mkdir(parents=True, exist_ok=True)
        payload = {
            "credits": info.get("credits"),
            "plan": str(info.get("plan") or ""),
            "reset": str(info.get("reset") or ""),
            "email": str(info.get("email") or ""),
            "ts": float(info.get("checked_at") or info.get("ts") or time.time()),
        }
        (target / "flow_credit.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def summary() -> list:
    """Cho giao diện: tài khoản + trạng thái đăng nhập + tín dụng Flow + đã có phiên lưu trên đĩa chưa."""
    out = []
    for a in load():
        st = login_state(a["id"])
        fc = flow_credit(a["id"])
        out.append(dict(
            a,
            profile=profile_of(a["id"]),
            logged_in=None if st is None else st["logged_in"],
            checked_at=None if st is None else st["ts"],
            has_session=storage_dir(a["id"]).is_dir(),
            flow_credits=None if fc is None else fc["credits"],
            flow_plan=None if fc is None else fc["plan"],
            flow_reset=None if fc is None else fc["reset"],
            flow_checked_at=None if fc is None else fc["ts"],
        ))
    return out
