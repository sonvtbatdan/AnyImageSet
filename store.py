"""
Dữ liệu của ImageSet: danh sách Set, mỗi Set có style chung + các Object.
Lưu ở sets.json / settings.json cạnh app. Ghi nguyên tử (file tạm rồi replace)
để mất điện giữa chừng không làm hỏng dữ liệu.
"""

import json
import os
import re
import threading
import uuid
from pathlib import Path

from PIL import Image

from core_gemini import DATA_DIR, safe_name

SETS_PATH = DATA_DIR / "sets.json"          # DATA_DIR = thư mục app, hoặc profiles/<tên>/ khi chạy với --profile
SETTINGS_PATH = DATA_DIR / "settings.json"
REFS_DIR = DATA_DIR / "refs"

RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"]
REF_MAX_EDGE = 1280

DEFAULT_SETTINGS = {
    "output_dir": "",
    "watermark": True,
    "pace_image": True,
    "thumb_size": 170,
    "last_set": "",
}


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


def _atomic_write(path: Path, data, compact: bool = False):
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


# -------------------------------------------------------------- import prompt file

_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_MD_HEADING = re.compile(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$")
_PAIR = re.compile(
    r"^(?P<name>[^:|\t]{1,60}?)\s*(?::|\||\t|\s[-–—]\s)\s*(?P<prompt>\S.*)$")
_LABEL_ONLY = re.compile(r"^\s*(?:[-*•]|\d+[.)])?\s*(?P<name>[^:|\t]{1,60}?)\s*:\s*$")


def _clean_name(name: str) -> str:
    name = _BULLET.sub("", name.strip())
    name = re.sub(r"^[*_`]+|[*_`]+$", "", name).strip()
    return name.strip(" \"'")


def parse_prompt_text(text: str) -> list:
    """Tách một file text thành [{'name','prompt'}]. Chịu được các kiểu:

      Tên: prompt          (cũng nhận  Tên | prompt,  Tên - prompt,  Tên<TAB>prompt)
      ## Tên  + các dòng bên dưới là prompt          (cũng nhận  '1. Tên' đứng riêng)
      Tên:  + prompt ở dòng dưới
      khối cách nhau dòng trống: dòng đầu ngắn = tên, phần còn lại = prompt
    """
    lines = [ln.rstrip() for ln in (text or "").replace("﻿", "").splitlines()]
    out = []

    def add(name, prompt):
        name = _clean_name(name)
        prompt = re.sub(r"\s+", " ", prompt or "").strip()
        if prompt or name:
            out.append({"name": name, "prompt": prompt or name})

    # 1) chế độ tiêu đề: có dòng '# Tên' hoặc 'Tên:' đứng riêng
    heads = [i for i, ln in enumerate(lines)
             if _MD_HEADING.match(ln) or _LABEL_ONLY.match(ln)]
    if heads:
        # dòng trước tiêu đề đầu tiên (ví dụ tiêu đề file) bị bỏ qua
        for pos, start in enumerate(heads):
            end = heads[pos + 1] if pos + 1 < len(heads) else len(lines)
            m = _MD_HEADING.match(lines[start]) or _LABEL_ONLY.match(lines[start])
            body = " ".join(ln.strip() for ln in lines[start + 1:end] if ln.strip())
            body = _BULLET.sub("", body)
            if body:
                add(m.group(1) if _MD_HEADING.match(lines[start]) else m.group("name"), body)
        if out:
            return _dedupe_names(out)
        out = []

    # 2) chế độ khối / dòng
    blocks, cur = [], []
    for ln in lines:
        if ln.strip():
            cur.append(ln.strip())
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)

    for block in blocks:
        pairs = [_PAIR.match(_BULLET.sub("", ln)) for ln in block]
        if all(pairs):
            for m in pairs:
                add(m.group("name"), m.group("prompt"))
        elif len(block) == 1:
            add("", _BULLET.sub("", block[0]))
        else:
            first = _BULLET.sub("", block[0])
            if len(first) <= 60 and not first.endswith((".", "!", "?", ",")):
                add(first, " ".join(block[1:]))
            else:
                for ln in block:
                    m = _PAIR.match(_BULLET.sub("", ln))
                    add(m.group("name"), m.group("prompt")) if m else add("", _BULLET.sub("", ln))
    return _dedupe_names(out)


def _dedupe_names(items: list) -> list:
    """Object không tên -> 'Object N'. Không chống trùng với set có sẵn ở đây."""
    n = 0
    for it in items:
        if not it["name"]:
            n += 1
            it["name"] = f"Object {n}"
    return items


# ------------------------------------------------------------------- store

class Store:
    def __init__(self):
        self.lock = threading.RLock()
        data = _load(SETS_PATH, {"sets": []})
        self.sets = data.get("sets", []) if isinstance(data, dict) else []
        self._set_index = {s["id"]: s for s in self.sets if isinstance(s, dict) and "id" in s}
        saved = _load(SETTINGS_PATH, {})
        self.settings = {**DEFAULT_SETTINGS, **(saved if isinstance(saved, dict) else {})}

    # -- lưu
    def save(self):
        with self.lock:
            _atomic_write(SETS_PATH, {"sets": self.sets}, compact=True)

    def save_settings(self):
        with self.lock:
            _atomic_write(SETTINGS_PATH, self.settings)

    def set_setting(self, key, value):
        with self.lock:
            self.settings[key] = value
            self.save_settings()

    # -- tra cứu
    def get_set(self, set_id):
        with self.lock:
            s = self._set_index.get(set_id)
            if s is not None:
                return s
            for item in self.sets:
                if item["id"] == set_id:
                    self._set_index[set_id] = item
                    return item
        return None

    def get_object(self, set_id, obj_id):
        s = self.get_set(set_id)
        if not s:
            return None
        for o in s["objects"]:
            if o["id"] == obj_id:
                return o
        return None

    def resolve_style_ref(self, s: dict) -> str:
        """Tìm ảnh style_ref ngay cả khi thư mục app vừa đổi tên/di chuyển."""
        if not s:
            return ""
        raw = s.get("style_ref") or ""
        if raw and Path(raw).is_file():
            return str(raw)
        candidates = []
        if raw:
            candidates.append(REFS_DIR / Path(raw).name)
        if s.get("id"):
            candidates.append(REFS_DIR / f"{s['id']}.png")
        for c in candidates:
            if c.is_file():
                return str(c)
        return ""

    # -- Set
    def create_set(self, name: str) -> dict:
        with self.lock:
            name = name.strip()
            s = {"id": _new_id(), "name": name, "style": "", "style_ref": "",
                 "use_ref": True, "ratio": "1:1", "prefix": "", "suffix": "",
                 "format": "image", "video_model": "veo", "raw": False, "need": "free", "transparent": False, "objects": []}
            self.sets.append(s)
            self._set_index[s["id"]] = s
            self.save()
            return s

    def update_set(self, set_id, **fields) -> bool:
        allowed = {"name", "style", "use_ref", "ratio", "prefix", "suffix", "format", "video_model", "raw", "need", "transparent"}
        if "format" in fields and fields["format"] not in ("image", "gif", "video"):
            fields = {k: v for k, v in fields.items() if k != "format"}
        if "video_model" in fields and fields["video_model"] not in ("veo", "omni"):
            fields = {k: v for k, v in fields.items() if k != "video_model"}
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return False
            for k, v in fields.items():
                if k in allowed:
                    s[k] = v
            self.save()
            return True

    def delete_set(self, set_id) -> bool:
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return False
            self.sets.remove(s)
            self._set_index.pop(set_id, None)
            ref = self.resolve_style_ref(s)
            if ref:
                try:
                    Path(ref).unlink(missing_ok=True)
                except OSError:
                    pass
            self.save()
            return True

    # -- ảnh style mẫu của set
    def set_style_ref(self, set_id, src_path) -> str:
        """Chép ảnh mẫu vào refs/ (thu nhỏ). Trả về '' nếu ok, ngược lại là lỗi."""
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return "Không tìm thấy set."
            try:
                img = Image.open(src_path)
                img.load()
                img = img.convert("RGB")
                img.thumbnail((REF_MAX_EDGE, REF_MAX_EDGE))
                REFS_DIR.mkdir(exist_ok=True)
                dest = REFS_DIR / f"{set_id}.png"
                img.save(dest)
            except (OSError, ValueError) as exc:
                return f"Không đọc được ảnh: {exc}"
            s["style_ref"] = str(dest)
            self.save()
            return ""

    def clear_style_ref(self, set_id):
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return
            ref = self.resolve_style_ref(s)
            if ref:
                try:
                    Path(ref).unlink(missing_ok=True)
                except OSError:
                    pass
            s["style_ref"] = ""
            self.save()

    # -- Object
    def add_object(self, set_id, name, prompt="") -> dict | None:
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return None
            o = {"id": _new_id(), "name": name.strip() or "Object",
                 "prompt": prompt.strip(), "files": []}
            s["objects"].append(o)
            self.save()
            return o

    def import_objects(self, set_id, items, on_duplicate="skip") -> dict:
        """items = [{'name','prompt'}]. on_duplicate: 'skip' | 'overwrite' | 'both'."""
        added = updated = skipped = 0
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return {"added": 0, "updated": 0, "skipped": 0}
            by_name = {o["name"].casefold(): o for o in s["objects"]}
            for it in items:
                name = (it.get("name") or "").strip() or "Object"
                prompt = (it.get("prompt") or "").strip()
                if not prompt:
                    skipped += 1
                    continue
                existing = by_name.get(name.casefold())
                if existing and on_duplicate == "skip":
                    skipped += 1
                elif existing and on_duplicate == "overwrite":
                    existing["prompt"] = prompt
                    updated += 1
                else:
                    if existing:
                        n = 2
                        while f"{name} ({n})".casefold() in by_name:
                            n += 1
                        name = f"{name} ({n})"
                    o = {"id": _new_id(), "name": name, "prompt": prompt, "files": []}
                    s["objects"].append(o)
                    by_name[name.casefold()] = o
                    added += 1
            self.save()
        return {"added": added, "updated": updated, "skipped": skipped}

    def update_object(self, set_id, obj_id, name=None, prompt=None) -> bool:
        with self.lock:
            o = self.get_object(set_id, obj_id)
            if not o:
                return False
            if name is not None and name.strip():
                o["name"] = name.strip()
            if prompt is not None:
                o["prompt"] = prompt.strip()
            self.save()
            return True

    def delete_objects(self, set_id, obj_ids) -> int:
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return 0
            keep = [o for o in s["objects"] if o["id"] not in set(obj_ids)]
            removed = len(s["objects"]) - len(keep)
            s["objects"] = keep
            self.save()
            return removed

    def move_object(self, set_id, obj_id, direction) -> bool:
        with self.lock:
            s = self.get_set(set_id)
            if not s:
                return False
            objs = s["objects"]
            idx = next((i for i, o in enumerate(objs) if o["id"] == obj_id), None)
            if idx is None:
                return False
            new = idx + (-1 if direction < 0 else 1)
            if not 0 <= new < len(objs):
                return False
            objs[idx], objs[new] = objs[new], objs[idx]
            self.save()
            return True

    # -- ảnh đã tạo
    def add_file(self, set_id, obj_id, path) -> None:
        with self.lock:
            o = self.get_object(set_id, obj_id)
            if o is not None:
                p = str(path)
                if p not in o["files"]:
                    o["files"].append(p)
                self.save()

    def replace_file(self, set_id, obj_id, old, new) -> None:
        with self.lock:
            o = self.get_object(set_id, obj_id)
            if o is not None:
                o["files"] = [str(new) if f == str(old) else f for f in o["files"]]
                self.save()

    def remove_file(self, set_id, obj_id, path) -> None:
        with self.lock:
            o = self.get_object(set_id, obj_id)
            if o is not None:
                o["files"] = [f for f in o["files"] if f != str(path)]
                self.save()

    def export_text(self, set_id) -> str:
        s = self.get_set(set_id)
        if not s:
            return ""
        return "\n".join(f"{o['name']}: {o['prompt']}" for o in s["objects"]) + "\n"


def set_folder_name(s: dict) -> str:
    return safe_name(s["name"])
