"""
Lớp điều khiển Google Flow (https://flow.google.com/?pli=1) qua WebView2 JS + CDP
để tạo clip video bằng Veo 3.1 - Lite / Omni 1.2 Flash và đọc số dư tín dụng.

Dùng chung phiên đăng nhập Google sẵn có (.webview_data*) và DownloadManager của AnyImageSet.
Mọi đoạn JS tiêm vào trang đều là ĐỒNG BỘ (sync) như gemini_driver.py.
"""

import base64
import io
import json
import re
import time
from pathlib import Path

from PIL import Image

from gemini_driver import GeminiDriver, JsTimeout, _parse, run_js

FLOW_URL = "https://flow.google.com/?pli=1"
VIDEO_MODELS = ("veo", "omni")
VIDEO_MODES = ("frames", "ingredients")
PORTRAIT_RATIOS = {"9:16", "3:4", "2:3"}
UPLOAD_MAX_EDGE = 1920

FLOW_QUOTA_HINTS = (
    "không đủ tín dụng",
    "hết tín dụng",
    "not enough credits",
    "out of credits",
    "insufficient credits",
    "purchase more credits",
    "mua thêm tín dụng",
    "đạt giới hạn",
    "usage limit",
    "daily limit",
    "reached your limit",
)

FLOW_FAIL_HINTS = (
    "không thể tạo",
    "couldn't generate",
    "could not generate",
    "unable to generate",
    "generation failed",
    "tạo không thành công",
    "vi phạm chính sách",
    "violates our policies",
    "policy violation",
    "something went wrong",
    "đã xảy ra lỗi",
)


def is_flow_quota(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in FLOW_QUOTA_HINTS)


def is_flow_failure(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in FLOW_FAIL_HINTS)


def flow_ratio(ratio: str) -> str:
    return "9:16" if (ratio or "").strip() in PORTRAIT_RATIOS else "16:9"


def parse_credit_popup(text: str) -> dict:
    """Phân tích nội dung hộp tài khoản Google Flow -> {credits, plan, reset, email}."""
    raw = text or ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    email = ""
    m_email = re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", raw)
    if m_email:
        email = m_email.group(0)

    plan = "free"
    for ln in lines:
        up = ln.upper()
        if up == "ULTRA" or "AI ULTRA" in up:
            plan = "ultra"
            break
        if up == "PRO" or "AI PRO" in up:
            plan = "pro"
            break

    credits = None
    m_cr = re.search(r"([\d.,]+)\s*(?:tín dụng(?:\s+Google\s+Flow)?|(?:Google\s+Flow\s+)?credits?)", raw, re.I)
    if m_cr:
        digits = re.sub(r"[^\d]", "", m_cr.group(1))
        if digits:
            credits = int(digits)

    reset = ""
    for ln in lines:
        if re.search(r"đặt lại|làm mới|resets?|refresh", ln, re.I):
            reset = ln
            break

    return {"credits": credits, "plan": plan, "reset": reset, "email": email}


# ---------------------------------------------------------------- JS snippets (sync)

FLOW_STATE_JS = r"""
(() => {
  const href = location.href || '';
  const onAccounts = href.includes('accounts.google.com');
  const onFlow = location.hostname.includes('flow.google.com');
  const accEl = [...document.querySelectorAll('a, button')].find(el => {
    const t = (el.getAttribute('aria-label') || el.innerText || '');
    return t.includes('@') || /Tài khoản Google|Google Account/i.test(t);
  });
  const accLabel = accEl ? (accEl.getAttribute('aria-label') || accEl.innerText || '').trim() : '';
  const hasComposer = !!document.querySelector('div.ProseMirror[role="textbox"]');
  const hasSettings = !!document.querySelector('button.settings-trigger-button');
  const hasGen = !!document.querySelector('button.generate-icon-button');
  return JSON.stringify({
    ok: onFlow && (hasComposer || !!accEl),
    href, onFlow, onAccounts,
    logged_in: onFlow && !!accEl && !onAccounts,
    accLabel, hasComposer, hasSettings, hasGen
  });
})()
"""

DISMISS_ONBOARDING_JS = r"""
(() => {
  let clicked = [];
  // Welcome modal ("Trải nghiệm và cùng phát triển..." -> "Tiếp theo" / "Next" / "Get started")
  const btns = [...document.querySelectorAll('.cdk-overlay-pane button, [role="dialog"] button, button')];
  for (const b of btns) {
    const t = (b.innerText || '').trim();
    if (/^(Skip|Bỏ qua|Tiếp theo|Next|Get started|Bắt đầu ngay|Done|Xong)$/i.test(t) && !b.disabled) {
      const r = b.getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && r.y < 760) {
        b.click();
        clicked.push(t);
        break;
      }
    }
  }
  return JSON.stringify({ok: true, clicked});
})()
"""

OPEN_AVATAR_JS = r"""
(() => {
  const accEl = [...document.querySelectorAll('a, button')].find(el => {
    const t = (el.getAttribute('aria-label') || el.innerText || '');
    return t.includes('@') || /Tài khoản Google|Google Account/i.test(t);
  });
  if (!accEl) return JSON.stringify({ok: false, error: 'NO_AVATAR'});
  accEl.click();
  return JSON.stringify({ok: true, label: (accEl.getAttribute('aria-label') || accEl.innerText || '').trim()});
})()
"""

READ_AVATAR_POPUP_JS = r"""
(() => {
  const panes = [...document.querySelectorAll('.cdk-overlay-pane, [role="dialog"], [role="menu"]')]
    .map(e => (e.innerText || '').trim())
    .filter(t => t && /(tín dụng|credit|@|PRO|ULTRA|quản lý gói|manage)/i.test(t));
  return JSON.stringify({ok: panes.length > 0, text: panes[panes.length - 1] || ''});
})()
"""

CLOSE_OVERLAY_JS = r"""
(() => {
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  return JSON.stringify({ok: true});
})()
"""

CLICK_PROJECTS_TAB_JS = r"""
(() => {
  const tab = document.querySelector('#flow-home-page-0-tab-projects')
    || [...document.querySelectorAll('button[role="tab"], button')].find(b => /dự án|projects/i.test(b.innerText || ''));
  if (!tab) return JSON.stringify({ok: false, error: 'NO_PROJECTS_TAB'});
  tab.click();
  return JSON.stringify({ok: true, text: (tab.innerText || '').trim()});
})()
"""

CLICK_NEW_PROJECT_JS = r"""
(() => {
  const btn = [...document.querySelectorAll('button, a')].find(b => /dự án mới|new project/i.test(b.innerText || b.getAttribute('aria-label') || ''));
  if (!btn) return JSON.stringify({ok: false, error: 'NO_NEW_PROJECT_BTN'});
  btn.click();
  return JSON.stringify({ok: true, text: (btn.innerText || '').trim()});
})()
"""

OPEN_SETTINGS_JS = r"""
(() => {
  const b = document.querySelector('button.settings-trigger-button');
  if (!b) return JSON.stringify({ok: false, error: 'NO_SETTINGS_BTN'});
  b.click();
  return JSON.stringify({ok: true, before: (b.innerText || '').trim()});
})()
"""

SELECT_VIDEO_TAB_JS = r"""
(() => {
  const toggles = [...document.querySelectorAll('.cdk-overlay-pane button.mat-button-toggle-button')];
  const vid = toggles.find(b => /\bvideo\b/i.test(b.innerText || ''));
  if (!vid) return JSON.stringify({ok: false, error: 'NO_VIDEO_TOGGLE', seen: toggles.map(t => (t.innerText || '').trim())});
  vid.click();
  return JSON.stringify({ok: true});
})()
"""

SELECT_VIDEO_OPTS_JS = r"""
(() => {
  const modePat = new RegExp(%s, 'i');
  const ratioPat = new RegExp(%s, 'i');
  const countPat = new RegExp(%s, 'i');
  const toggles = [...document.querySelectorAll('.cdk-overlay-pane button.mat-button-toggle-button')];
  const clickMatch = re => {
    const el = toggles.find(b => re.test((b.innerText || '').trim()));
    if (el) el.click();
    return el ? (el.innerText || '').trim() : null;
  };
  const mode = clickMatch(modePat);
  const ratio = clickMatch(ratioPat);
  const count = clickMatch(countPat);
  const drop = [...document.querySelectorAll('.cdk-overlay-pane button.mat-mdc-menu-trigger, .cdk-overlay-pane button[aria-label*="mô hình" i], .cdk-overlay-pane button[aria-label*="model" i]')]
    .find(b => /veo|omni|arrow_drop_down/i.test(b.innerText || ''));
  if (drop) drop.click();
  return JSON.stringify({ok: true, mode, ratio, count, drop: drop ? (drop.innerText || '').trim() : null});
})()
"""

PICK_MODEL_JS = r"""
(() => {
  const modelPat = new RegExp(%s, 'i');
  const opts = [...document.querySelectorAll('.cdk-overlay-pane [role="menuitem"], .cdk-overlay-pane [role="option"]')];
  const chosen = opts.find(o => modelPat.test(o.innerText || '')) || opts.find(o => /veo/i.test(o.innerText || '')) || opts[0];
  if (!chosen) return JSON.stringify({ok: false, error: 'NO_MODEL_OPTION'});
  chosen.click();
  return JSON.stringify({ok: true, chosen: (chosen.innerText || '').trim(), options: opts.map(o => (o.innerText || '').trim())});
})()
"""

READ_SETTINGS_SUMMARY_JS = r"""
(() => {
  const panelText = [...document.querySelectorAll('.cdk-overlay-pane')].map(e => (e.innerText || '').trim()).filter(Boolean).join('\n');
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  const trig = document.querySelector('button.settings-trigger-button');
  return JSON.stringify({ok: true, panelText, trigger: trig ? (trig.innerText || '').trim() : ''});
})()
"""

TYPE_PROMPT_JS = r"""
(() => {
  const text = %s;
  const pm = document.querySelector('div.ProseMirror[role="textbox"]');
  if (!pm) return JSON.stringify({ok: false, error: 'NO_INPUT_FOUND'});
  pm.focus();
  try {
    document.execCommand('selectAll', false, null);
    document.execCommand('delete', false, null);
    document.execCommand('insertText', false, text);
  } catch (e) {
    pm.textContent = text;
  }
  pm.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: text}));
  return JSON.stringify({ok: true, len: (pm.innerText || '').trim().length});
})()
"""

GEN_BUTTON_RECT_JS = r"""
(() => {
  const gen = document.querySelector('button.generate-icon-button');
  if (!gen) return JSON.stringify({ok: false, error: 'NO_SEND_BUTTON'});
  const disabled = !!gen.disabled || gen.getAttribute('aria-disabled') === 'true';
  const r = gen.getBoundingClientRect();
  return JSON.stringify({ok: true, disabled, x: r.x + r.width / 2, y: r.y + r.height / 2});
})()
"""

CLICK_GEN_SYNTH_JS = r"""
(() => {
  const gen = document.querySelector('button.generate-icon-button');
  if (!gen) return JSON.stringify({ok: false, error: 'NO_SEND_BUTTON'});
  gen.click();
  return JSON.stringify({ok: true});
})()
"""

VIDEO_POLL_JS = r"""
(() => {
  const plays = [...document.querySelectorAll('mat-icon, span, i')].filter(e => (e.innerText || '').trim() === 'play_circle').length;
  const menus = [...document.querySelectorAll('button.mat-mdc-menu-trigger.dark')].length;
  const body = (document.body && document.body.innerText) ? document.body.innerText : '';
  const pcts = body.match(/\b\d{1,3}%/g) || [];
  const snackbars = [...document.querySelectorAll('mat-snack-bar-container, [role="alert"], .mdc-snackbar__label, .error-message, .toast')]
    .map(e => (e.innerText || '').trim()).filter(Boolean);
  const alerts = snackbars.join(' | ');
  return JSON.stringify({
    ok: true, plays, menus, pcts, alerts,
    snippet: body.slice(0, 1200)
  });
})()
"""

OPEN_CARD_MENU_JS = r"""
(() => {
  const btns = [...document.querySelectorAll('button.mat-mdc-menu-trigger.dark')];
  if (!btns.length) return JSON.stringify({ok: false, error: 'NO_VIDEO_MENU'});
  btns[0].click();
  return JSON.stringify({ok: true, count: btns.length});
})()
"""

OPEN_DOWNLOAD_SUBMENU_JS = r"""
(() => {
  const items = [...document.querySelectorAll('.cdk-overlay-pane [role="menuitem"]')];
  const dl = items.find(b => /tải xuống|download/i.test(b.innerText || ''));
  if (!dl) return JSON.stringify({ok: false, error: 'NO_DOWNLOAD_MENU', items: items.map(i => (i.innerText || '').trim())});
  dl.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
  dl.click();
  return JSON.stringify({ok: true, text: (dl.innerText || '').trim()});
})()
"""

DOWNLOAD_SUBMENU_RECT_JS = r"""
(() => {
  const pat = new RegExp(%s, 'i');
  const items = [...document.querySelectorAll('.cdk-overlay-pane [role="menuitem"]')];
  const sub = items.find(b => pat.test(b.innerText || ''))
    || items.find(b => /720p|kích thước gốc|original/i.test(b.innerText || ''));
  if (!sub) return JSON.stringify({ok: false, error: 'NO_DOWNLOAD_SUBMENU', items: items.map(i => (i.innerText || '').trim())});
  const r = sub.getBoundingClientRect();
  return JSON.stringify({ok: true, text: (sub.innerText || '').trim(), x: r.x + r.width / 2, y: r.y + r.height / 2});
})()
"""

CLICK_DOWNLOAD_SUBMENU_SYNTH_JS = r"""
(() => {
  const pat = new RegExp(%s, 'i');
  const items = [...document.querySelectorAll('.cdk-overlay-pane [role="menuitem"]')];
  const sub = items.find(b => pat.test(b.innerText || ''))
    || items.find(b => /720p|kích thước gốc|original/i.test(b.innerText || ''));
  if (!sub) return JSON.stringify({ok: false, error: 'NO_DOWNLOAD_SUBMENU'});
  sub.click();
  return JSON.stringify({ok: true});
})()
"""

OPEN_FRAME_PICKER_JS = r"""
(() => {
  const slot = %s;
  const btns = [...document.querySelectorAll('button')].filter(b => b.getBoundingClientRect().y > 500);
  let target = null;
  if (slot === 'start') {
    target = btns.find(b => /^(bắt đầu|start)$/i.test((b.innerText || '').trim()) || /start frame|khung.*đầu/i.test(b.getAttribute('aria-label') || ''));
  } else if (slot === 'end') {
    target = btns.find(b => /^(kết thúc|end)$/i.test((b.innerText || '').trim()) || /end frame|khung.*cuối/i.test(b.getAttribute('aria-label') || ''));
  }
  if (!target) {
    target = btns.find(b => (b.innerText || '').trim() === 'add' || /thêm thành phần|add|tải lên|upload/i.test(b.getAttribute('aria-label') || ''));
  }
  if (!target) return JSON.stringify({ok: false, error: 'NO_ATTACH_BTN'});
  target.click();
  return JSON.stringify({ok: true, text: (target.innerText || '').trim()});
})()
"""

INJECT_UPLOAD_FILE_JS = r"""
(() => {
  const b64 = %s;
  const fname = %s;
  const mime = %s;
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const file = new File([arr], fname, {type: mime});
  const dt = new DataTransfer();
  dt.items.add(file);

  const feed = inp => {
    try {
      inp.files = dt.files;
      inp.dispatchEvent(new Event('input', {bubbles: true}));
      inp.dispatchEvent(new Event('change', {bubbles: true}));
      return true;
    } catch (e) { return false; }
  };

  // Trường hợp 1: đã có sẵn <input type="file"> trong DOM
  const existing = [...document.querySelectorAll('input[type="file"]')];
  if (existing.length && feed(existing[existing.length - 1])) {
    return JSON.stringify({ok: true, how: 'existing'});
  }

  // Trường hợp 2: nút "Tải nội dung nghe nhìn lên" tạo động <input type="file"> rồi gọi .click()
  let captured = null;
  const origClick = HTMLInputElement.prototype.click;
  HTMLInputElement.prototype.click = function() {
    if (this.type === 'file') {
      captured = this;
      return;
    }
    return origClick.apply(this, arguments);
  };
  try {
    const upBtn = [...document.querySelectorAll('.cdk-overlay-pane button, button')].find(b =>
      /tải nội dung nghe nhìn lên|upload media|tải lên|upload/i.test((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || ''))
      && b.getBoundingClientRect().width > 0);
    if (upBtn) upBtn.click();
  } finally {
    HTMLInputElement.prototype.click = origClick;
  }
  if (captured && feed(captured)) {
    return JSON.stringify({ok: true, how: 'intercepted'});
  }
  const after = [...document.querySelectorAll('input[type="file"]')];
  if (after.length && feed(after[after.length - 1])) {
    return JSON.stringify({ok: true, how: 'after'});
  }
  return JSON.stringify({ok: false, error: 'NO_FILE_INPUT'});
})()
"""


class FlowDriver:
    """Điều khiển trang Google Flow trong cùng cửa sổ WebView2 của AnyImageSet."""

    def __init__(self, window, log=None):
        self.window = window
        self.log = log or (lambda _msg: None)
        self._cdp_helper = GeminiDriver(window, log=self.log)

    def _js(self, script, timeout=45):
        return _parse(run_js(self.window, script, timeout=timeout))

    def cdp(self, method: str, params: str = "{}") -> bool:
        return self._cdp_helper.cdp(method, params)

    def real_click(self, x: float, y: float) -> bool:
        return self._cdp_helper.real_click(x, y)

    def real_hover(self, x: float, y: float) -> bool:
        return self._cdp_helper.real_hover(x, y)

    # ---------------------------------------------------------- điều hướng & đăng nhập
    def state(self) -> dict:
        try:
            st = self._js(FLOW_STATE_JS, timeout=20)
            return st if isinstance(st, dict) else {"ok": False}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def open_flow(self, timeout: float = 45.0) -> dict:
        """Điều hướng sang flow.google.com bằng location.href (an toàn cho WebView2)."""
        try:
            run_js(self.window, f"setTimeout(() => location.href = {json.dumps(FLOW_URL)}, 0); 1", timeout=20)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"NAV_FAILED: {exc}"}
        time.sleep(2.5)
        return self.wait_ready(timeout=timeout)

    def wait_ready(self, timeout: float = 45.0) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            last = self.state()
            if last.get("onAccounts"):
                return {"ok": False, "error": "NOT_LOGGED_IN", "url": last.get("href", "")}
            if last.get("ok"):
                self.dismiss_onboarding()
                return last
            time.sleep(1.0)
        return {"ok": False, "error": "FLOW_TIMEOUT_READY", "last": last}

    def dismiss_onboarding(self):
        for _ in range(3):
            res = self._js(DISMISS_ONBOARDING_JS, timeout=15)
            if not (isinstance(res, dict) and res.get("clicked")):
                break
            time.sleep(0.5)

    def check_login(self) -> dict:
        st = self.state()
        if not st.get("onFlow") and not st.get("onAccounts"):
            st = self.open_flow(timeout=35)
        return {
            "logged_in": bool(st.get("logged_in")),
            "label": st.get("accLabel", ""),
            "url": st.get("href", ""),
        }

    def check_credits(self, ensure_open: bool = True) -> dict:
        """Đọc gói (PRO/Free), số tín dụng Google Flow và mốc đặt lại từ menu tài khoản."""
        if ensure_open and not self.state().get("onFlow"):
            rd = self.open_flow(timeout=45)
            if not rd.get("ok"):
                return {"ok": False, "error": rd.get("error", "FLOW_NOT_READY")}
        self.dismiss_onboarding()
        opened = self._js(OPEN_AVATAR_JS, timeout=15)
        if not opened.get("ok"):
            return {"ok": False, "error": opened.get("error", "NO_AVATAR")}
        text = ""
        for _ in range(10):
            time.sleep(0.4)
            pop = self._js(READ_AVATAR_POPUP_JS, timeout=15)
            if pop.get("ok") and pop.get("text"):
                text = pop["text"]
                break
        self._js(CLOSE_OVERLAY_JS, timeout=10)
        if not text:
            return {"ok": False, "error": "NO_CREDIT_POPUP"}
        info = parse_credit_popup(text)
        info["ok"] = True
        info["checked_at"] = time.time()
        return info

    # ---------------------------------------------------------- tạo dự án & cấu hình
    def new_project(self, timeout: float = 45.0) -> dict:
        """Mở trang chủ Flow -> Dự án -> Dự án mới (dự án trống, 0 video cũ)."""
        rd = self.open_flow(timeout=timeout)
        if not rd.get("ok"):
            return rd
        self.dismiss_onboarding()
        self._js(CLICK_PROJECTS_TAB_JS, timeout=15)
        time.sleep(1.2)
        clicked = self._js(CLICK_NEW_PROJECT_JS, timeout=15)
        if not clicked.get("ok"):
            # Thử lại sau khi đóng popup (nếu có)
            self.dismiss_onboarding()
            time.sleep(0.8)
            clicked = self._js(CLICK_NEW_PROJECT_JS, timeout=15)
            if not clicked.get("ok"):
                return {"ok": False, "error": clicked.get("error", "NO_NEW_PROJECT_BTN")}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.7)
            st = self.state()
            if "/project/" in st.get("href", "") and st.get("hasComposer") and st.get("hasSettings"):
                time.sleep(1.2)
                return {"ok": True, "url": st.get("href", "")}
        return {"ok": False, "error": "NEW_PROJECT_TIMEOUT"}

    def configure_video(self, model: str = "veo", ratio: str = "16:9", mode: str = "frames", count: int = 1) -> dict:
        """Chuyển thanh cài đặt sang chế độ Video, chọn Veo 3.1 - Lite (10 cr) hoặc Omni 1.2 Flash, tỉ lệ 16:9/9:16, x1."""
        op = self._js(OPEN_SETTINGS_JS, timeout=15)
        if not op.get("ok"):
            return op
        time.sleep(0.7)
        vt = self._js(SELECT_VIDEO_TAB_JS, timeout=15)
        if not vt.get("ok"):
            self._js(CLOSE_OVERLAY_JS, timeout=10)
            return vt
        time.sleep(0.7)

        mode_pat = r"thành phần|ingredients" if mode == "ingredients" else r"khung hình|frames"
        ratio_pat = re.escape(flow_ratio(ratio))
        count_pat = rf"^x{max(1, min(4, int(count)))}$"
        opts = self._js(SELECT_VIDEO_OPTS_JS % (json.dumps(mode_pat), json.dumps(ratio_pat), json.dumps(count_pat)), timeout=15)
        time.sleep(0.7)

        model_pat = r"omni" if str(model or "").lower().startswith("omni") else r"veo"
        picked = self._js(PICK_MODEL_JS % json.dumps(model_pat), timeout=15)
        time.sleep(0.6)

        summary = self._js(READ_SETTINGS_SUMMARY_JS, timeout=15)
        time.sleep(0.4)
        return {
            "ok": bool(picked.get("ok", True)),
            "model": picked.get("chosen", model),
            "ratio": flow_ratio(ratio),
            "mode": mode,
            "count": count,
            "opts": opts,
            "trigger": summary.get("trigger", ""),
            "panel": summary.get("panelText", ""),
        }

    # ---------------------------------------------------------- đính ảnh & gửi prompt
    def attach_image(self, image_or_path, slot: str = "start") -> dict:
        """Đính ảnh khung hình đầu / thành phần vào Flow qua DataTransfer (không mở hộp thoại Windows)."""
        try:
            if isinstance(image_or_path, Image.Image):
                im = image_or_path.convert("RGB")
                fname = "frame.jpg"
            else:
                p = Path(image_or_path)
                with Image.open(p) as raw:
                    im = raw.convert("RGB")
                fname = p.stem + ".jpg"
            im.thumbnail((UPLOAD_MAX_EDGE, UPLOAD_MAX_EDGE))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"IMAGE_READ_FAILED: {exc}"}

        op = self._js(OPEN_FRAME_PICKER_JS % json.dumps(slot), timeout=15)
        if not op.get("ok"):
            return op
        time.sleep(0.8)

        inj = self._js(INJECT_UPLOAD_FILE_JS % (json.dumps(b64), json.dumps(fname), json.dumps("image/jpeg")), timeout=30)
        if not inj.get("ok"):
            self._js(CLOSE_OVERLAY_JS, timeout=10)
            return inj
        # Chờ Flow tải ảnh lên & gắn vào khung
        time.sleep(3.5)
        self._js(CLOSE_OVERLAY_JS, timeout=10)
        time.sleep(0.5)
        return {"ok": True, "how": inj.get("how")}

    def send_prompt(self, prompt: str) -> dict:
        typed = self._js(TYPE_PROMPT_JS % json.dumps(prompt), timeout=20)
        if not typed.get("ok"):
            return typed
        # Chờ nút generate bật sáng sau khi ProseMirror nhận chữ
        rect = {}
        for _ in range(12):
            time.sleep(0.35)
            rect = self._js(GEN_BUTTON_RECT_JS, timeout=15)
            if rect.get("ok") and not rect.get("disabled"):
                break
        if not rect.get("ok"):
            return rect
        if rect.get("disabled"):
            return {"ok": False, "error": "SEND_BUTTON_DISABLED"}

        self.cdp("Emulation.setFocusEmulationEnabled", '{"enabled":true}')
        if self.real_click(rect["x"], rect["y"]):
            return {"ok": True, "how": "real_click"}
        return self._js(CLICK_GEN_SYNTH_JS, timeout=15)

    def wait_video(self, prev_menus: int = 0, timeout: float = 420.0, cancel=None, on_progress=None) -> dict:
        """Chờ Google Flow render xong clip video mới (menu thẻ video mới xuất hiện)."""
        deadline = time.monotonic() + timeout
        last_pct = ""
        while time.monotonic() < deadline:
            if cancel and cancel():
                return {"ok": False, "error": "CANCELLED"}
            time.sleep(3.0)
            try:
                st = self._js(VIDEO_POLL_JS, timeout=20)
            except JsTimeout:
                continue
            if not isinstance(st, dict) or not st.get("ok"):
                continue

            alerts = st.get("alerts") or ""
            snippet = st.get("snippet") or ""
            if is_flow_quota(alerts) or is_flow_quota(snippet):
                return {"ok": False, "error": "FLOW_QUOTA", "text": alerts or snippet[:300]}
            if is_flow_failure(alerts):
                return {"ok": False, "error": "FLOW_FAILED", "text": alerts[:300]}

            pcts = st.get("pcts") or []
            if pcts and pcts[0] != last_pct:
                last_pct = pcts[0]
                if on_progress:
                    on_progress(f"Flow đang tạo clip ({last_pct})…")
                else:
                    self.log(f"Flow đang tạo clip ({last_pct})…")

            if st.get("menus", 0) > prev_menus and st.get("plays", 0) > 0 and not pcts:
                time.sleep(1.5)
                return {"ok": True, "menus": st["menus"], "plays": st["plays"]}
        return {"ok": False, "error": "TIMEOUT_VIDEO"}

    def click_download(self, resolution: str = "720p", timeout: float = 25.0) -> dict:
        """Mở menu thẻ video mới nhất -> Tải xuống -> chọn 720p (bấm chuột thật CDP để DownloadManager bắt .mp4)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            opened = self._js(OPEN_CARD_MENU_JS, timeout=15)
            if opened.get("ok"):
                break
            time.sleep(1.0)
        else:
            return {"ok": False, "error": "NO_VIDEO_MENU"}

        time.sleep(0.7)
        dl = self._js(OPEN_DOWNLOAD_SUBMENU_JS, timeout=15)
        if not dl.get("ok"):
            self._js(CLOSE_OVERLAY_JS, timeout=10)
            return dl

        time.sleep(0.7)
        pat = rf"{re.escape(resolution)}|kích thước gốc|original" if resolution == "720p" else re.escape(resolution)
        sub = self._js(DOWNLOAD_SUBMENU_RECT_JS % json.dumps(pat), timeout=15)
        if not sub.get("ok"):
            self._js(CLOSE_OVERLAY_JS, timeout=10)
            return sub

        self.cdp("Emulation.setFocusEmulationEnabled", '{"enabled":true}')
        if self.real_click(sub["x"], sub["y"]):
            return {"ok": True, "how": "real_click", "label": sub.get("text", "")}
        return self._js(CLICK_DOWNLOAD_SUBMENU_SYNTH_JS % json.dumps(pat), timeout=15)

    def ask_video(self, prompt: str, model: str = "veo", ratio: str = "16:9", mode: str = "frames",
                  images=None, timeout: float = 420.0, cancel=None, on_progress=None) -> dict:
        """Luồng trọn gói tạo 1 clip trên Google Flow: dự án mới -> cấu hình -> đính ảnh (nếu có) -> gửi -> chờ xong."""
        proj = self.new_project(timeout=45)
        if not proj.get("ok"):
            return proj

        use_mode = "ingredients" if (images and len(images) >= 2 and mode != "frames") else mode
        cfg = self.configure_video(model=model, ratio=ratio, mode=use_mode, count=1)
        if not cfg.get("ok"):
            return cfg

        if images:
            for idx, img in enumerate(images[:2] if use_mode == "frames" else images[:3]):
                slot = ("start" if idx == 0 else "end") if use_mode == "frames" else "ingredient"
                att = self.attach_image(img, slot=slot)
                if not att.get("ok"):
                    return att

        before = self._js(VIDEO_POLL_JS, timeout=15)
        prev_menus = before.get("menus", 0) if isinstance(before, dict) else 0

        sent = self.send_prompt(prompt)
        if not sent.get("ok"):
            return sent

        wait = self.wait_video(prev_menus=prev_menus, timeout=timeout, cancel=cancel, on_progress=on_progress)
        if not wait.get("ok"):
            return wait
        wait["project_url"] = proj.get("url", "")
        wait["model"] = cfg.get("model", model)
        return wait
