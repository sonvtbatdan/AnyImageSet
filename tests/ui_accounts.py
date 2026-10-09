"""Chạy:  python tests/ui_accounts.py   (từ thư mục ImageSet, bằng .venv)

Phần TÀI KHOẢN trong Cài đặt của giao diện ImageSet THẬT (pywebview, cửa sổ ẨN): liệt kê, thêm/sửa/tắt/xoá tài khoản, số luồng, gợi ý
'tạo bằng N tài khoản song song' cạnh nút Tạo, nút Đăng nhập. Engine + Store thật (Gemini giả); thư mục dữ liệu tạm."""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="imageset_acctui_"))

import accounts as ACC  # noqa: E402

ACC.REGISTRY = TMP / "accounts.json"
ACC.APP_DIR = TMP / "app"
(TMP / "app").mkdir()

import core_gemini as core  # noqa: E402

core.DATA_DIR = TMP / "data"
core.DATA_DIR.mkdir()
core.set_output_dir(TMP / "out")

import webview  # noqa: E402

import engine as E  # noqa: E402
import store as S  # noqa: E402

S.SETS_PATH, S.SETTINGS_PATH, S.REFS_DIR = TMP / "sets.json", TMP / "settings.json", TMP / "refs"
import main as MAIN  # noqa: E402

ok = True
results = []


def check(c, msg):
    global ok
    results.append(("PASS  " if c else "FAIL  ") + msg)
    ok = ok and bool(c)


class FakeDriver:
    def __init__(self, window, log=None):
        pass


store = S.Store()
s0 = store.create_set("Set thử")
store.import_objects(s0["id"], [{"name": f"o{i}", "prompt": f"p{i}"} for i in range(1, 4)])
eng = E.Engine(store, None, FakeDriver)
main_ref = [None]
api = MAIN.Api(store, main_ref)
api._engine = eng
launched = []
MAIN.subprocess.Popen = lambda cmd, **k: launched.append(cmd)
(core.DATA_DIR / "x").mkdir()
html = (core.RESOURCE_DIR / "ui" / "index.html").read_text(encoding="utf-8")
window = webview.create_window("ImageSet acct ui", html=html, js_api=api, width=1300, height=900, hidden=True)
main_ref[0] = window


def js(code):
    window.evaluate_js(f"window.__r = undefined; (async () => {{ try {{ window.__r = JSON.stringify(await (async () => {{ {code} }})()); }} "
                       f"catch (e) {{ window.__r = JSON.stringify({{__err: String(e && e.stack || e)}}); }} }})(); 1")
    end = time.time() + 40
    while time.time() < end:
        r = window.evaluate_js("window.__r")
        if r is not None:
            out = json.loads(r)
            if isinstance(out, dict) and "__err" in out:
                raise RuntimeError(out["__err"])
            return out
        time.sleep(0.1)
    raise TimeoutError(code[:60])


def scenario():
    try:
        time.sleep(2.0)
        js("while (typeof S === 'undefined' || !S.boot || !S.sets) { await new Promise(r => setTimeout(r, 100)); } await new Promise(r => setTimeout(r, 700)); return 1;")
        r = js("""const t = document.querySelector('#tickInfo').innerText; return {t, acc: S.accN};""")
        check(r["acc"] == 1 and "song song" not in r["t"], f"1 tài khoản: không có gợi ý nhiều luồng: {r}")
        js("openSettings(); return 1;")
        r = js("""await new Promise(r => setTimeout(r, 800));
          return {rows: document.querySelectorAll('.acct-row:not(.head)').length, sum: [...document.querySelectorAll('.overlay .hint')].map(e => e.innerText).find(t => t.includes('đang bật')) || '',
                  rm: [...document.querySelectorAll('.acct-row:not(.head)')].map(e => !!e.querySelector('button.danger'))};""")
        check(r["rows"] == 1 and "1 tài khoản đang bật" in r["sum"] and r["rm"] == [False], f"Cài đặt có mục tài khoản: 1 dòng (chính), không có nút xoá: {r}")
        for _ in range(3):
            js("""const b = [...document.querySelectorAll('.overlay button')].find(x => x.innerText.includes('Thêm tài khoản')); b.click(); await new Promise(r => setTimeout(r, 600)); return 1;""")
        r = js("""return {rows: document.querySelectorAll('.acct-row:not(.head)').length, acc: S.accN,
                  ids: [...document.querySelectorAll('.acct-row:not(.head)')].map(e => e.dataset.id)};""")
        check(r["rows"] == 4 and r["acc"] == 4 and r["ids"] == ["main", "a2", "a3", "a4"], f"thêm 3 tài khoản → 4 dòng, 4 luồng: {r}")
        js("""const row = document.querySelector('.acct-row[data-id="a3"]'); const i = row.querySelector('input[type=text]'); i.value = 'Nick ba'; i.dispatchEvent(new Event('change'));
          await new Promise(r => setTimeout(r, 500)); const e = row.querySelectorAll('input[type=text]')[1]; e.value = 'ba@gmail.com'; e.dispatchEvent(new Event('change')); await new Promise(r => setTimeout(r, 500)); return 1;""")
        a3 = ACC.get("a3")
        check(a3["label"] == "Nick ba" and a3["email"] == "ba@gmail.com", f"sửa tên + email → lưu vào accounts.json: {a3}")
        r = js("""const c = document.querySelector('.acct-row[data-id="a4"] input[type=checkbox]'); c.checked = false; c.dispatchEvent(new Event('change'));
          await new Promise(r => setTimeout(r, 800));
          return {acc: S.accN, off: document.querySelector('.acct-row[data-id="a4"]').classList.contains('off'), sum: document.querySelector('.overlay .hint').innerText.slice(0, 60)};""")
        check(r["acc"] == 3 and r["off"], f"tắt tài khoản → còn 3 luồng, dòng mờ đi: {r}")
        (ACC.data_dir("a2")).mkdir(parents=True, exist_ok=True)
        (ACC.data_dir("a2") / "login.json").write_text(json.dumps({"logged_in": True, "ts": time.time()}))
        r = js("""const row = document.querySelector('.acct-row[data-id="a2"]'); [...document.querySelectorAll('.overlay button')].find(x => x.innerText.includes('Làm mới')).click();
          await new Promise(r => setTimeout(r, 800)); return {st: document.querySelector('.acct-row[data-id="a2"] .stat').innerText, st3: document.querySelector('.acct-row[data-id="a3"] .stat').innerText};""")
        check("đã đăng nhập" in r["st"] and "chưa đăng nhập" in r["st3"], f"trạng thái đăng nhập từng tài khoản: {r}")
        js("""document.querySelector('.acct-row[data-id="a2"] button').click(); await new Promise(r => setTimeout(r, 500)); return 1;""")
        check(launched and "--login" in launched[-1] and launched[-1][launched[-1].index("--profile") + 1] == "a2", f"bấm Đăng nhập → mở cửa sổ --login --profile a2")
        js("""document.querySelector('.acct-row[data-id="a4"] button.danger').click(); await new Promise(r => setTimeout(r, 500));
          [...document.querySelectorAll('.overlay button')].filter(x => x.innerText === 'Xoá').pop().click(); await new Promise(r => setTimeout(r, 800)); return 1;""")
        check(ACC.get("a4") is None and js("return document.querySelectorAll('.acct-row:not(.head)').length;") == 3, "xoá tài khoản (có hộp xác nhận) → biến khỏi danh sách và sổ")
        js("""[...document.querySelectorAll('.overlay button')].find(x => x.innerText === 'Xong').click(); await new Promise(r => setTimeout(r, 500)); return 1;""")
        r = js("""const ids = [...document.querySelectorAll('.obj input[type=checkbox]')].slice(0, 2); return {n: S.accN, t: document.querySelector('#tickInfo').innerText};""")
        check(r["n"] == 3 and "tạo bằng 3 tài khoản song song" in r["t"], f"đóng Cài đặt → nút Tạo gợi ý '3 tài khoản song song' (a4 đã xoá): {r}")
    except Exception as exc:  # noqa: BLE001
        check(False, f"kịch bản test lỗi: {type(exc).__name__}: {exc}")
    finally:
        print("\n".join(results))
        print("\nKẾT QUẢ:", "TẤT CẢ ĐẠT" if ok else "CÓ LỖI", flush=True)
        os._exit(0 if ok else 1)


threading.Thread(target=scenario, daemon=True).start()
webview.start(gui="edgechromium")
