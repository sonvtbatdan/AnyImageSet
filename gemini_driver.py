"""
Lớp điều khiển gemini.google.com qua JS injection.

QUY TẮC QUAN TRỌNG: mọi đoạn JS ở đây phải là ĐỒNG BỘ (sync).
Backend Qt của pywebview dùng QWebEnginePage.runJavaScript() — hàm này KHÔNG chờ
Promise, nên bất kỳ `async`/`fetch(...)`/`await` nào cũng trả về rỗng ngay lập tức.
Đây chính là lý do bản cũ không lấy được ảnh về app. Cách lấy ảnh đúng: vẽ thẻ
<img> ra <canvas> rồi canvas.toDataURL() — hoàn toàn đồng bộ.

Các selector dưới đây đã được xác minh trực tiếp trên gemini.google.com (bản
tiếng Việt, tài khoản đã đăng nhập):
  - ô nhập  : rich-textarea [contenteditable="true"]  (aria-label "Enter a prompt for Gemini")
  - nút gửi : button[aria-label] khớp /send|gửi tin/i  ("Gửi tin nhắn")
  - câu trả lời : <model-response>, phần text trong <message-content>
  - trả lời xong: .markdown có aria-busy="false"
  - ảnh tạo ra  : <generated-image> img  (src là blob:)
  - nút tải full-res: <download-generated-image-button>
"""

import base64
import json
import re
import threading
import time
import urllib.error
import urllib.request

GEMINI_URL = "https://gemini.google.com/app"

_JS_LOCK = threading.Lock()

JS_TIMEOUT_DEFAULT = 45


class JsTimeout(Exception):
    """evaluate_js không trả lời trong thời gian cho phép."""


def run_js(window, script, timeout=JS_TIMEOUT_DEFAULT):
    """Mọi lệnh JS đi qua đây: 1 lệnh tại 1 thời điểm, và luôn là lệnh NGẮN.

    QUAN TRỌNG: window.evaluate_js() của pywebview/Qt CÓ THỂ TREO VĨNH VIỄN (nó
    chờ semaphore từ phía Qt; nếu callback không bao giờ về thì treo luôn) — đã
    gặp thật: trang Gemini trả lời xong bình thường nhưng Python đứng im vô hạn,
    kéo theo cả app chết cứng. Vì vậy luôn gọi qua thread phụ có hạn giờ: quá
    hạn thì bỏ thread đó (nó sẽ tự chết khi Qt trả lời) và báo lỗi lên trên,
    thay vì để toàn bộ app đơ.
    """
    with _JS_LOCK:
        box = {}
        done = threading.Event()

        def work():
            try:
                box["value"] = window.evaluate_js(script)
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        threading.Thread(target=work, daemon=True).start()
        if not done.wait(timeout):
            raise JsTimeout(f"evaluate_js quá {timeout}s không phản hồi")
        if "error" in box:
            raise box["error"]
        return box.get("value")


_SR_PREFIX = re.compile(r"^\s*(gemini (đã nói|said)|bard said)\s*", re.IGNORECASE)


def clean_response_text(text: str) -> str:
    """Bỏ nhãn dành cho trình đọc màn hình nếu vẫn còn lọt vào."""
    return _SR_PREFIX.sub("", text or "").strip()


def _fetch_image_as_data_url(url: str) -> dict:
    """Tải ảnh trực tiếp bằng HTTP, KHÔNG qua trình duyệt — dùng khi canvas bị
    tainted vì ảnh nằm ở CDN khác origin không gửi header CORS. CORS chỉ là
    luật của trình duyệt, một request HTTP thường không hề bị chặn bởi nó."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
        if not raw:
            return {"ok": False, "error": "DIRECT_FETCH_EMPTY"}
        b64 = base64.b64encode(raw).decode("ascii")
        return {"ok": True, "dataUrl": f"data:image/png;base64,{b64}"}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"DIRECT_FETCH_FAILED: {exc}"}


def _parse(result):
    if isinstance(result, str):
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return {"ok": False, "error": f"BAD_JS_RESULT: {result[:200]}"}
    if result is None:
        return {"ok": False, "error": "JS_RETURNED_NULL"}
    return result


# ---------------------------------------------------------------- JS snippets

COUNT_RESPONSES_JS = "document.querySelectorAll('model-response').length"
COUNT_DOWNLOAD_JS = "document.querySelectorAll('download-generated-image-button').length"

FILL_JS = """
(() => {
    const input = document.querySelector('rich-textarea [contenteditable="true"]')
        || document.querySelector('[contenteditable="true"][role="textbox"]');
    if (!input) return JSON.stringify({ok:false, error:'NO_INPUT_FOUND'});
    input.focus();
    document.execCommand('selectAll', false, null);
    document.execCommand('insertText', false, %s);
    input.dispatchEvent(new InputEvent('input', {bubbles: true}));
    // Trả về độ dài thực tế trong ô: execCommand có thể thất bại lặng lẽ nếu ô
    // chưa nhận focus, khi đó nút Gửi không bao giờ hiện ra.
    return JSON.stringify({ok:true, len: (input.innerText || '').trim().length});
})()
"""

# Chỉ focus ô nhập, KHÔNG điền gì — dùng trước khi bắn phím Ctrl+V THẬT ở tầng
# OS (xem LoreApp._paste_ref_image_into_gemini trong automation.py) để ảnh dán
# vào đúng ô soạn thảo thay vì rớt vào chỗ khác của trang.
FOCUS_INPUT_JS = """
(() => {
    const input = document.querySelector('rich-textarea [contenteditable="true"]')
        || document.querySelector('[contenteditable="true"][role="textbox"]');
    if (!input) return JSON.stringify({ok:false, error:'NO_INPUT_FOUND'});
    input.focus();
    return JSON.stringify({ok:true});
})()
"""

# Tách riêng khỏi FILL_JS: Angular cần 1 nhịp render thì nút Gửi mới xuất hiện.
SEND_JS = """
(() => {
    const btn = Array.from(document.querySelectorAll('button[aria-label]'))
        .find(b => /send|g\\u1eedi tin/i.test(b.getAttribute('aria-label') || ''));
    if (!btn) return JSON.stringify({ok:false, error:'NO_SEND_BUTTON'});
    if (btn.disabled) return JSON.stringify({ok:false, error:'SEND_BUTTON_DISABLED'});
    btn.click();
    return JSON.stringify({ok:true});
})()
"""

# Trạng thái câu trả lời cuối cùng
STATE_JS = """
(() => {
    const responses = document.querySelectorAll('model-response');
    const info = {count: responses.length};
    const last = responses[responses.length - 1];
    if (last) {
        const md = last.querySelector('.markdown');
        info.busy = md ? md.getAttribute('aria-busy') : null;
        // Đọc <message-content> chứ KHÔNG đọc cả <model-response>: innerText của
        // model-response có dính nhãn cho trình đọc màn hình ("Gemini đã nói"),
        // nhãn đó từng lọt vào danh sách nhân vật.
        const mc = last.querySelector('message-content');
        info.text = ((mc || last).innerText || '').trim();
        info.images = last.querySelectorAll('generated-image img').length;
        info.has_download = last.querySelectorAll('download-generated-image-button').length;
    }
    return JSON.stringify(info);
})()
"""

# Lấy ảnh: vẽ <img> ra canvas rồi toDataURL — ĐỒNG BỘ, không dùng fetch/Promise.
# Thỉnh thoảng img.src KHÔNG phải blob: (Gemini trỏ thẳng sang CDN ảnh của Google,
# ví dụ lúc mở lại chat cũ) — canvas vẽ ảnh cross-origin không có header CORS thì
# bị coi là "tainted", toDataURL() ném SecurityError. Bắt riêng lỗi này và trả
# thẳng img.src ra ngoài để Python tải trực tiếp bằng HTTP (không qua trình
# duyệt nên không dính CORS — CORS chỉ là luật của trình duyệt).
GRAB_IMAGE_JS = """
(() => {
    const responses = document.querySelectorAll('model-response');
    const last = responses[responses.length - 1];
    if (!last) return JSON.stringify({ok:false, error:'NO_RESPONSE'});
    const imgs = last.querySelectorAll('generated-image img');
    if (!imgs.length) return JSON.stringify({ok:false, error:'NO_IMAGE'});
    const img = imgs[%d] || imgs[imgs.length - 1];
    if (!img.naturalWidth) return JSON.stringify({ok:false, error:'IMAGE_NOT_LOADED'});
    try {
        const c = document.createElement('canvas');
        c.width = img.naturalWidth;
        c.height = img.naturalHeight;
        c.getContext('2d').drawImage(img, 0, 0);
        return JSON.stringify({ok:true, w:img.naturalWidth, h:img.naturalHeight,
                               dataUrl: c.toDataURL('image/png')});
    } catch (e) {
        const isTaint = /security|tainted/i.test(String(e));
        if (isTaint && img.src) {
            return JSON.stringify({ok:false, error:'CANVAS_TAINTED', url: img.src,
                                   w: img.naturalWidth, h: img.naturalHeight});
        }
        return JSON.stringify({ok:false, error:'CANVAS_FAILED: ' + String(e)});
    }
})()
"""

# Bấm nút kiểu Angular Material phải bắn ĐỦ chuỗi sự kiện con trỏ. Gọi .click()
# trần thì hàm chạy, không báo lỗi gì, mà nút vẫn đứng im — đã vấp với cả nút
# tải ảnh lẫn nút 'Cuộc trò chuyện mới'. Dùng chung cho mọi chỗ cần bấm.
_FIRE_CLICK_JS = """
    const fireClick = (target) => {
        const opts = {bubbles: true, cancelable: true, view: window, buttons: 1};
        for (const type of ['pointerover','pointerenter','pointerdown','mousedown',
                            'pointerup','mouseup','click']) {
            const Ev = type.startsWith('pointer') ? PointerEvent : MouseEvent;
            try { target.dispatchEvent(new Ev(type, opts)); } catch (e) {}
        }
    };
"""

# Đính ảnh tham chiếu qua input[type=file] ẩn ĐÃ THỬ VÀ THẤT BẠI trên
# gemini.google.com thật (NO_UPLOAD_BUTTON — không có nút toolbar nào khớp
# selector đoán được, khả năng cao Google không dùng input[type=file] lộ thiên
# kiểu này nữa). Thay bằng đường vòng dán qua clipboard Windows thật, xem
# LoreApp._paste_ref_image_into_gemini() trong automation.py + FOCUS_INPUT_JS
# ở trên.

# Cuộn nút tải vào giữa màn hình. TÁCH RIÊNG khỏi việc đọc toạ độ: scrollIntoView
# cuộn có hiệu ứng, đọc toạ độ ngay lúc nút còn đang trôi thì bắn chuột trượt.
# Đo thật: đọc-và-bấm liền tay chỉ trúng 3/6 lần, xen kẽ đều đặn hỏng–được.
SCROLL_DOWNLOAD_JS = """
(() => {
    const comps = [...document.querySelectorAll('download-generated-image-button')];
    const comp = comps[comps.length - 1];
    if (!comp) return JSON.stringify({ok:false, error:'NO_DOWNLOAD_BUTTON'});
    const btn = comp.querySelector('button') || comp.querySelector('[role="button"]') || comp;
    btn.scrollIntoView({block:'center', inline:'center', behavior:'instant'});
    return JSON.stringify({ok:true});
})()
"""

# Toạ độ nút tải, đọc SAU khi cuộn đã dừng hẳn.
DOWNLOAD_RECT_JS = """
(() => {
    const comps = [...document.querySelectorAll('download-generated-image-button')];
    const comp = comps[comps.length - 1];
    if (!comp) return JSON.stringify({ok:false, error:'NO_DOWNLOAD_BUTTON'});
    const btn = comp.querySelector('button') || comp.querySelector('[role="button"]') || comp;
    const r = btn.getBoundingClientRect();
    if (!r.width || !r.height) return JSON.stringify({ok:false, error:'BUTTON_NOT_VISIBLE'});
    if (r.bottom < 0 || r.top > innerHeight) return JSON.stringify({ok:false, error:'BUTTON_OFFSCREEN'});
    return JSON.stringify({ok:true, x: r.left + r.width/2, y: r.top + r.height/2});
})()
"""

CLICK_DOWNLOAD_JS = """
(() => {
""" + _FIRE_CLICK_JS + """
    // Cùng cái bẫy như nút 'Cuộc trò chuyện mới': Gemini bọc nút thật trong một
    // custom element. Bấm vào vỏ thì im lặng không xảy ra gì. Phải đi xuống thẻ
    // bấm được thật sự — và KHÔNG chỉ tìm <button>, vì có lúc nó là <a> hoặc
    // một thẻ mang role="button".
    const clickable = (el) => {
        if (!el) return null;
        if (el.matches('a, button, [role="button"]')) return el;
        // Uu tien the DOM that (button/a) roi moi den custom element. Neu gop
        // chung mot querySelector thi no tra ve phan tu DAU TIEN theo thu tu
        // tai lieu -- tuc la cai VO <gem-icon-button>, khong phai <button> ben
        // trong -- va bam vao vo thi khong phai luc nao cung an.
        return el.querySelector('button, a')
            || el.querySelector('[role="button"]')
            || el.querySelector('gem-icon-button')
            || el;
    };
    let comps = Array.from(document.querySelectorAll('download-generated-image-button'));
    if (!comps.length) {
        // Dự phòng: tìm theo nhãn, cả tiếng Anh lẫn tiếng Việt.
        comps = Array.from(document.querySelectorAll('[aria-label], [arialabel]'))
            .filter(e => /download.*full|full.*size|k\\u00edch th\\u01b0\\u1edbc \\u0111\\u1ea7y \\u0111\\u1ee7|t\\u1ea3i.*\\u0111\\u1ea7y \\u0111\\u1ee7/i
                         .test(e.getAttribute('aria-label') || e.getAttribute('arialabel') || ''));
    }
    if (!comps.length) return JSON.stringify({ok:false, error:'NO_DOWNLOAD_BUTTON'});
    const comp = comps[comps.length - 1];
    const target = clickable(comp);
    fireClick(target);
    return JSON.stringify({ok:true, tag: target.tagName, boc: comp.tagName,
                           label: target.getAttribute('aria-label')
                                  || target.getAttribute('arialabel') || ''});
})()
"""


NEW_CHAT_JS = """
(() => {
""" + _FIRE_CLICK_JS + """
    // ĐÂY LÀ CHỖ TỪNG HỎNG: data-test-id="new-chat-button" nằm trên thẻ BỌC
    // <gem-nav-list-item>, còn thẻ nhận sự kiện là <a mat-list-item> bên trong.
    // Bấm vào thẻ bọc thì không có gì xảy ra, cũng không báo lỗi, nên app tưởng
    // nút hỏng rồi nạp lại cả trang ở MỌI lượt.
    const clickable = (el) => {
        if (!el) return null;
        if (el.matches('a, button, [role="button"]')) return el;
        return el.querySelector('a, button, [role="button"]') || el;
    };
    const pick = () => {
        const host = document.querySelector('[data-test-id="new-chat-button"]');
        if (host) return clickable(host);
        const labelled = Array.from(document.querySelectorAll(
            'a[aria-label], button[aria-label], [role="button"][aria-label]'));
        const byLabel = labelled.find(
            b => /new chat|cu\\u1ed9c tr\\u00f2 chuy\\u1ec7n m\\u1edbi/i
                 .test(b.getAttribute('aria-label') || ''));
        if (byLabel) return clickable(byLabel);
        // Giao diện đôi khi chỉ để chữ trong nút, không có aria-label.
        const byText = Array.from(document.querySelectorAll('a, button, [role="button"]'))
            .find(b => /^\\s*(new chat|cu\\u1ed9c tr\\u00f2 chuy\\u1ec7n m\\u1edbi)\\s*$/i
                       .test(b.textContent || ''));
        return clickable(byText);
    };
    const target = pick();
    if (!target) return JSON.stringify({ok:false, error:'NO_NEW_CHAT_BUTTON'});
    fireClick(target);
    return JSON.stringify({ok:true, tag: target.tagName,
                           label: target.getAttribute('aria-label') || ''});
})()
"""

# Chat trắng nằm ở /app; một cuộc trò chuyện đã có thì đường dẫn là /app/<mã>.
CHAT_STATE_JS = """
(() => JSON.stringify({
    path: location.pathname,
    responses: document.querySelectorAll('model-response').length
}))()
"""

READY_JS = """
(() => JSON.stringify({
    ready: document.readyState,
    input: !!document.querySelector('rich-textarea [contenteditable="true"]')
}))()
"""

LOGGED_IN_JS = """
(() => {
    const signIn = Array.from(document.querySelectorAll('a[aria-label], button[aria-label]'))
        .some(b => /^sign in$|^\\u0110\\u0103ng nh\\u1eadp$/i.test((b.getAttribute('aria-label')||'').trim()));
    const hasInput = !!document.querySelector('rich-textarea [contenteditable="true"]');
    return JSON.stringify({logged_in: !signIn, has_input: hasInput});
})()
"""


# ------------------------------------------------------------------ high level

class GeminiDriver:
    """Các thao tác mức cao với trang Gemini. Mọi hàm ở đây CHẠY TRÊN THREAD NỀN
    (không phải thread GUI), vì chúng chờ bằng time.sleep."""

    def __init__(self, window, log=None):
        self.window = window
        self._log = log or (lambda msg: None)

    def log(self, msg):
        self._log(msg)

    # -- nguyên thuỷ -------------------------------------------------------

    def _js(self, script, timeout=25):
        """Gọi JS và luôn trả về dict — mọi lỗi/treo đều thành {'ok': False}."""
        try:
            return _parse(run_js(self.window, script, timeout=timeout))
        except JsTimeout as exc:
            return {"ok": False, "error": f"JS_TIMEOUT: {exc}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"JS_ERROR: {exc}"}

    def count_responses(self):
        """Trả về số câu trả lời hiện có, hoặc None nếu không hỏi được trang."""
        try:
            return int(run_js(self.window, COUNT_RESPONSES_JS, timeout=25) or 0)
        except Exception:  # noqa: BLE001
            return None

    def state(self):
        return self._js(STATE_JS)

    def check_login(self):
        return self._js(LOGGED_IN_JS)

    def wait_ready(self, timeout=40):
        """Chờ trang ổn định (đã load xong + có ô nhập).

        Bắt buộc gọi sau mỗi lần điều hướng: QtWebEngine KHÔNG đảm bảo gọi
        callback của runJavaScript nếu frame bị thay trong lúc script đang chạy —
        callback rơi mất thì pywebview chờ semaphore mãi mãi. Hạn giờ ngắn ở mỗi
        vòng để một lần rơi callback không tốn cả 25s.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            res = self._js(READY_JS, timeout=8)
            if isinstance(res, dict) and res.get("ready") == "complete" and res.get("input"):
                return {"ok": True}
            time.sleep(1)
        return {"ok": False, "error": "PAGE_NOT_READY"}

    def new_chat(self, timeout=45):
        """Mở cuộc trò chuyện mới và XÁC MINH là đã mở thật.

        Không được tin vào việc bấm nút thành công: cú click hay rơi khi trang
        còn bận (vừa tải ảnh xong chẳng hạn), lúc đó app lặng lẽ gửi tiếp vào
        chat cũ — ngữ cảnh cũ làm câu trả lời sau lệch dần. Nên phải xác minh,
        không được thì thử lại, cuối cùng mới nạp thẳng URL.

        Nạp lại trang tốn ~10s và MẤT ngữ cảnh đăng nhập tạm thời, nên nó là
        đường cuối. Trước đây app rơi vào đường này ở MỌI lượt tạo ảnh chỉ vì
        xác minh sai — xem _is_blank_chat.
        """
        deadline = time.time() + timeout

        for _ in range(2):
            if time.time() > deadline:
                break
            clicked = self._js(NEW_CHAT_JS)
            self.wait_ready(timeout=15)
            # Đợi có nhịp: SPA xoá các model-response cũ sau khi điều hướng xong,
            # hỏi ngay lập tức thì vẫn thấy đoạn chat cũ và tưởng là bấm hụt.
            for _ in range(10):
                time.sleep(0.6)
                if self._is_blank_chat():
                    return {"ok": True, "clicked": clicked}
            if not clicked.get("ok"):
                break        # không tìm thấy nút thì bấm lại cũng vô ích

        # Nút không ăn -> tự điều hướng về URL gốc, luôn cho chat trắng.
        #
        # ĐIỀU HƯỚNG BẰNG JS, TUYỆT ĐỐI KHÔNG DÙNG window.load_url().
        # Trên WebView2, load_url() làm hỏng hẳn cửa sổ: sau đó mọi evaluate_js
        # đều treo (đo 3 lần, có lần treo luôn cả lệnh load_url), kéo theo
        # click_download() hỏng nên ảnh nào cũng chỉ còn bản canvas 1024px.
        # location.href thì an toàn: JS vẫn chạy và móc download vẫn còn.
        self.log("Nút 'Cuộc trò chuyện mới' không ăn, đang tự chuyển về trang chính...")
        try:
            run_js(self.window,
                   f"setTimeout(() => location.href = '{GEMINI_URL}', 0); 1",
                   timeout=20)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"NEW_CHAT_FAILED: {exc}"}
        time.sleep(2)
        self.wait_ready(timeout=40)
        for _ in range(10):
            if self._is_blank_chat():
                return {"ok": True, "reloaded": True}
            time.sleep(0.6)
        return {"ok": False, "error": "NEW_CHAT_FAILED"}

    def _is_blank_chat(self) -> bool:
        """Chat đã trắng chưa. Chỉ đếm model-response là không đủ: Gemini giữ
        lại DOM của đoạn chat cũ một lúc sau khi đã chuyển sang chat mới, đếm
        ngay thì luôn ra khác 0 và app tưởng bấm hụt, lần nào cũng nạp lại trang.
        Đường dẫn mới là dấu hiệu chắc: chat trắng ở /app, chat cũ ở /app/<mã>."""
        state = self._js(CHAT_STATE_JS, timeout=15)
        if "path" not in state:
            return False
        path = (state.get("path") or "").rstrip("/")
        fresh_url = path in ("/app", "", "/")
        return fresh_url or state.get("responses") == 0

    def send(self, prompt):
        """Điền prompt rồi bấm Gửi.

        Phải chờ giữa 2 bước — nút Gửi chỉ được Angular render ra SAU khi ô nhập
        có nội dung. Và phải KIỂM TRA ô nhập đã thực sự có chữ: execCommand thất
        bại lặng lẽ nếu ô chưa kịp nhận focus (trang vừa chuyển chat xong), khi
        đó nút Gửi không bao giờ hiện và ta chỉ thấy lỗi NO_SEND_BUTTON khó hiểu.
        """
        fill = {}
        for attempt in range(3):
            fill = self._js(FILL_JS % json.dumps(prompt))
            if not fill.get("ok"):
                return fill
            if fill.get("len"):
                break
            time.sleep(1.0)   # ô còn trống -> đợi trang ổn định rồi điền lại
        if not fill.get("len"):
            return {"ok": False, "error": "INPUT_STAYED_EMPTY"}

        for _ in range(20):  # chờ nút Gửi xuất hiện, tối đa ~10s
            time.sleep(0.5)
            send = self._js(SEND_JS)
            if send.get("ok"):
                return send
            if send.get("error") not in ("NO_SEND_BUTTON", "SEND_BUTTON_DISABLED"):
                return send
        return {"ok": False, "error": "NO_SEND_BUTTON"}

    # -- chờ kết quả -------------------------------------------------------

    def _wait(self, prev_count, timeout, want_image, cancel=None):
        """Chờ câu trả lời MỚI (count tăng) và đã render xong (aria-busy=false).
        Nếu want_image: chờ tới khi có <generated-image> img."""
        deadline = time.time() + timeout
        stable_text, stable_hits = None, 0
        last_text = ""
        while time.time() < deadline:
            if cancel and cancel():
                return {"ok": False, "error": "CANCELLED"}
            time.sleep(1.5)
            st = self.state()
            if not isinstance(st, dict) or st.get("count", 0) <= prev_count:
                continue
            last_text = clean_response_text(st.get("text")) or last_text
            busy = st.get("busy")
            if want_image:
                if st.get("images") and busy == "false":
                    return {"ok": True, "state": st}
                # Đã trả lời xong mà không có ảnh nào -> Gemini trả lời bằng chữ
                # (từ chối bản quyền, hết hạn mức, hiểu nhầm thành câu hỏi).
                # Thoát sớm thay vì chờ hết cả timeout (trước đây tốn 5 phút mỗi lần).
                if busy == "false" and not st.get("images"):
                    text = clean_response_text(st.get("text"))
                    if text and text == stable_text:
                        stable_hits += 1
                        if stable_hits >= 4:  # ~6s ổn định, phòng ảnh hiện chậm
                            return {"ok": False, "error": "NO_IMAGE_IN_RESPONSE", "text": text}
                    else:
                        stable_text, stable_hits = text, 0
                continue
            if busy == "false":
                text = clean_response_text(st.get("text"))
                # Đang hỏi CHỮ (mô tả) mà Gemini lại vẽ ẢNH thay vì trả lời —
                # hay gặp với các câu hỏi có vẻ "mô tả hình ảnh". `text` sẽ mãi
                # rỗng nên nếu đợi hết timeout (120-180s) rất phí. Báo lỗi ngay,
                # rõ nguyên nhân, để chỗ gọi có thể thử lại với chỉ dẫn khác.
                if not text and st.get("images"):
                    return {"ok": False, "error": "GOT_IMAGE_INSTEAD_OF_TEXT"}
                if text and text == stable_text:
                    stable_hits += 1
                    if stable_hits >= 2:  # ổn định 2 nhịp liên tiếp mới coi là xong
                        return {"ok": True, "text": text, "state": st}
                else:
                    stable_text, stable_hits = text, 0
        # Hết giờ. Nếu đang chờ ẢNH mà Gemini lại trả lời bằng CHỮ (từ chối, hết
        # hạn mức ảnh trong ngày, hoặc hiểu nhầm thành câu hỏi) thì kèm luôn câu
        # trả lời đó ra ngoài — nếu không sẽ chỉ thấy "timeout" mà không rõ vì sao.
        return {
            "ok": False,
            "error": "TIMEOUT_IMAGE" if want_image else "TIMEOUT_TEXT",
            "text": last_text[:500],
        }

    def ask_text(self, prompt, timeout=120, cancel=None):
        """Gửi 1 câu hỏi, trả về text câu trả lời."""
        prev = self.count_responses()
        if prev is None:
            return {"ok": False, "error": "JS_TIMEOUT: trang Gemini không phản hồi"}
        sent = self.send(prompt)
        if not sent.get("ok"):
            return sent
        return self._wait(prev, timeout, want_image=False, cancel=cancel)

    def focus_input(self):
        """Chỉ focus ô soạn thảo. Dùng trước khi Python bắn Ctrl+V THẬT ở tầng
        OS để đính ảnh tham chiếu — xem FOCUS_INPUT_JS phía trên."""
        return self._js(FOCUS_INPUT_JS, timeout=15)

    def ask_image(self, prompt, timeout=240, cancel=None):
        """Gửi prompt tạo ảnh, chờ ảnh xong rồi lấy ảnh về dạng data URL PNG."""
        prev = self.count_responses()
        if prev is None:
            return {"ok": False, "error": "JS_TIMEOUT: trang Gemini không phản hồi"}
        sent = self.send(prompt)
        if not sent.get("ok"):
            return sent
        waited = self._wait(prev, timeout, want_image=True, cancel=cancel)
        if not waited.get("ok"):
            return waited
        time.sleep(1.0)  # để ảnh decode xong hẳn
        grab = {"ok": False, "error": "GRAB_FAILED"}
        for _ in range(5):
            # ảnh lớn -> toDataURL có thể lâu, cho hạn giờ rộng hơn
            grab = self._js(GRAB_IMAGE_JS % 0, timeout=60)
            if grab.get("ok"):
                return grab
            if grab.get("error") == "CANVAS_TAINTED" and grab.get("url"):
                fetched = _fetch_image_as_data_url(grab["url"])
                if fetched.get("ok"):
                    fetched.setdefault("w", grab.get("w"))
                    fetched.setdefault("h", grab.get("h"))
                    return fetched
                grab = fetched  # giữ lỗi tải trực tiếp để báo ra ngoài nếu vẫn thua
            time.sleep(1.5)
        return grab

    def chat_path(self) -> str:
        """Đường dẫn của đoạn chat đang mở, để sau này quay lại đúng chỗ."""
        state = self._js(CHAT_STATE_JS, timeout=15)
        return state.get("path") or "" if isinstance(state, dict) else ""

    def open_chat(self, path: str, timeout: int = 45) -> bool:
        """Mở lại một đoạn chat cũ theo đường dẫn.

        Điều hướng bằng location.href, KHÔNG dùng window.load_url() — cái đó
        làm hỏng hẳn cửa sổ trên WebView2 (xem new_chat)."""
        if not path.startswith("/app/"):
            return False
        url = "https://gemini.google.com" + path
        try:
            run_js(self.window, f"setTimeout(() => location.href = '{url}', 0); 1",
                   timeout=20)
        except Exception:  # noqa: BLE001
            return False
        time.sleep(3)
        if not self.wait_ready(timeout=timeout).get("ok"):
            return False
        # Chờ ảnh và nút tải render xong; chat cũ tải lại mất vài giây.
        deadline = time.time() + 25
        while time.time() < deadline:
            if self.download_button_count() > 0:
                return True
            time.sleep(1)
        return False

    def cdp(self, method: str, params: str = "{}") -> bool:
        """Gọi DevTools Protocol của WebView2. False nếu backend không phải WebView2.

        Phải chạy trên luồng UI của WinForms như mọi thứ khác của CoreWebView2."""
        try:
            from webview.platforms.winforms import BrowserView
            from System import Func, Object
            control = BrowserView.instances[self.window.uid].browser.webview

            def work():
                try:
                    control.CoreWebView2.CallDevToolsProtocolMethodAsync(method, params)
                    return "ok"
                except Exception:  # noqa: BLE001
                    return ""
            return control.Invoke(Func[Object](work)) == "ok"
        except Exception:  # noqa: BLE001
            return False

    def paste_cdp(self) -> bool:
        """Ctrl+V gửi THẲNG vào trang Gemini qua DevTools (Input.dispatchKeyEvent + lệnh "paste"): trusted như phím thật nhưng không
        phụ thuộc cửa sổ nào đang active, nên KHÔNG BAO GIỜ dán nhầm vào app khác. Phải focus ô soạn thảo bằng JS trước (focus_input).
        False nếu không gọi được CDP (backend không phải WebView2)."""
        self.cdp("Emulation.setFocusEmulationEnabled", '{"enabled":true}')       # trang coi như đang focus dù cửa sổ ẩn/không active
        base = '{"type":"%s","modifiers":2,"windowsVirtualKeyCode":86,"code":"KeyV","key":"v"%s}'
        if not self.cdp("Input.dispatchKeyEvent", base % ("rawKeyDown", ',"commands":["paste"]')):
            return False
        time.sleep(0.05)
        return self.cdp("Input.dispatchKeyEvent", base % ("keyUp", ""))

    def real_click(self, x: float, y: float) -> bool:
        """Bấm chuột THẬT tại toạ độ trong trang.

        VÌ SAO KHÔNG DÙNG dispatchEvent: Chromium chỉ cho MỘT lần tải tự động
        rồi chặn im lặng các lần sau (DownloadRequestLimiter). Sự kiện tổng hợp
        từ JS không mang "user activation" nên bị tính là tự động. Đo thật: ảnh
        đầu về 5,11MB, ảnh 2-4 không bao giờ về. Sự kiện do chính trình duyệt
        sinh ra qua CDP thì là trusted — cả 4 ảnh đều về.
        """
        params = ('{"type":"%s","x":%.0f,"y":%.0f,"button":"left","clickCount":1}')
        if not self.cdp("Input.dispatchMouseEvent", params % ("mousePressed", x, y)):
            return False
        time.sleep(0.05)
        return self.cdp("Input.dispatchMouseEvent", params % ("mouseReleased", x, y))

    def download_button_count(self) -> int:
        try:
            return int(run_js(self.window, COUNT_DOWNLOAD_JS, timeout=15) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def click_download(self, timeout=25):
        """Bấm nút 'Tải hình ảnh có kích thước đầy đủ xuống' của Gemini.

        PHẢI CHỜ NÚT HIỆN RA TRƯỚC. _wait() trả về ngay khi <generated-image> đã
        vẽ xong, nhưng nút tải là component riêng, render sau đó vài giây. Bấm
        ngay lúc thấy ảnh thì DOM chưa có nút: JS trả NO_DOWNLOAD_BUTTON, app
        lặng lẽ lưu bản canvas 1024px thay cho bản thật ~8MB, và không báo gì cả.
        Đúng lỗi này đã làm hỏng cả một loạt ảnh.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.download_button_count() > 0:
                break
            time.sleep(0.8)
        else:
            return {"ok": False, "error": "NO_DOWNLOAD_BUTTON_IN_TIME"}

        # Ưu tiên chuột thật; chỉ lùi về click tổng hợp khi không gọi được CDP
        # (backend Qt chẳng hạn) — lúc đó chấp nhận chỉ tải được ảnh đầu tiên.
        self._js(SCROLL_DOWNLOAD_JS, timeout=20)
        time.sleep(0.8)          # để cuộn dừng hẳn rồi mới đọc toạ độ
        rect = self._js(DOWNLOAD_RECT_JS, timeout=20)
        if rect.get("ok") and self.real_click(rect["x"], rect["y"]):
            return {"ok": True, "how": "real_click",
                    "x": round(rect["x"]), "y": round(rect["y"])}
        result = self._js(CLICK_DOWNLOAD_JS)
        result["how"] = "synthetic"
        return result
