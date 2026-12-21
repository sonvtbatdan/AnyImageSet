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
  - ảnh GIF (Gemini Omni, 11/2026): <generated-video> img.gif-image (src blob:, bản xem trước 640x360),
    nút tải là <gem-icon-button fonticonname="download"> button[aria-label="Tải ảnh GIF xuống"] NẰM TRONG
    <generated-video>, chỉ hiện khi rê chuột (opacity 0 nhưng vẫn bấm được). Không có <download-generated-image-button>.
    blob: của GIF KHÔNG đọc lại được bằng XHR/fetch (Failed to load) — bytes GIF chỉ lấy được qua nút tải.
    Tạo GIF là ĐỒNG BỘ như ảnh: .markdown aria-busy="true" tới lúc GIF hiện (~30-40s), không có pha "đang tạo" riêng.
    Chỉ cần ghi "Create a GIF." trong prompt, không phải chọn menu. Tỉ lệ khung hình trong prompt bị bỏ qua (luôn 16:9).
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
MEDIA_IMAGE = "image"
MEDIA_GIF = "gif"

# Ảnh kết quả theo loại: ảnh tĩnh nằm trong <generated-image>, GIF nằm trong <generated-video>.
_MEDIA_IMG_SEL = {MEDIA_IMAGE: "generated-image img", MEDIA_GIF: "generated-video img"}

# Tìm các NÚT TẢI theo loại (biểu thức JS trả mảng phần tử, phần tử cuối = câu trả lời mới nhất).
#   image: component <download-generated-image-button> (thẻ bọc — click_download tự đi xuống thẻ bấm được)
#   gif  : button trong <generated-video> có nhãn tải xuống ("Tải ảnh GIF xuống" / "Download GIF"); dự phòng theo icon download.
_DL_FIND = {
    MEDIA_IMAGE: "[...document.querySelectorAll('download-generated-image-button')]",
    MEDIA_GIF: ("[...document.querySelectorAll('generated-video')].map(v => "
                "[...v.querySelectorAll('button[aria-label]')].find(b => /download|t\\u1ea3i/i.test(b.getAttribute('aria-label') || ''))"
                " || v.querySelector('gem-icon-button[fonticonname=\"download\"] button')).filter(Boolean)"),
}


# Chẩn đoán: mọi phần tử bấm được/nhãn nằm trong (hoặc quanh) ảnh tĩnh mới nhất, và mọi phần tử nhắc tới "gif" ở bất kỳ đâu trong câu trả lời cuối.
PROBE_GIF_BUTTON_JS = """
(() => {
  const resp = [...document.querySelectorAll('model-response')].pop();
  if (!resp) return JSON.stringify({ok:false, error:'NO_RESPONSE'});
  const desc = (e) => ({tag: e.tagName.toLowerCase(), cls: (e.className && e.className.baseVal === undefined ? String(e.className) : '').slice(0, 80),
    aria: e.getAttribute('aria-label') || e.getAttribute('arialabel') || '', icon: e.getAttribute('fonticonname') || '',
    tid: e.getAttribute('data-test-id') || '', tip: e.getAttribute('mattooltip') || e.getAttribute('title') || '',
    text: (e.innerText || '').trim().slice(0, 40), vis: !!(e.offsetWidth || e.offsetHeight), r: (() => { const b = e.getBoundingClientRect(); return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; })()});
  const img = resp.querySelector('generated-image');
  const out = {ok:true, hasImage: !!img, imgTag: img ? img.tagName : null, buttons: [], gifish: [], overlay: []};
  const sel = 'button, a, [role="button"], gem-icon-button, mat-icon, [mattooltip], [aria-label], [arialabel]';
  (img || resp).querySelectorAll(sel).forEach(e => out.buttons.push(desc(e)));
  resp.querySelectorAll('*').forEach(e => {
    const blob = [e.getAttribute('aria-label'), e.getAttribute('arialabel'), e.getAttribute('mattooltip'), e.getAttribute('title'), e.getAttribute('fonticonname'),
                  e.children.length === 0 ? e.textContent : ''].join(' ');
    if (/gif|animat|chuyển động|động/i.test(blob)) out.gifish.push(desc(e));
  });
  if (img) { let p = img.parentElement; for (let i = 0; p && i < 4; i++, p = p.parentElement) out.overlay.push(p.tagName.toLowerCase() + '.' + String(p.className).slice(0, 60)); }
  out.buttons = out.buttons.slice(0, 60); out.gifish = out.gifish.slice(0, 30);
  return JSON.stringify(out);
})()
"""


# Nút "Tạo ảnh động" nằm trên ảnh tĩnh (gem-icon-button.animate-play-button > button[aria-label]); chỉ hiện khi rê chuột nhưng vẫn bấm được.
CLICK_ANIMATE_JS = """
(() => {
__FIRE__
  const imgs = [...document.querySelectorAll('model-response generated-image')];
  const gi = imgs[imgs.length - 1];
  if (!gi) return JSON.stringify({ok:false, error:'NO_STILL_IMAGE'});
  const b = gi.querySelector('.animate-play-button button') || gi.querySelector('button[aria-label*="ảnh động"]');
  if (!b) return JSON.stringify({ok:false, error:'NO_ANIMATE_BUTTON'});
  b.scrollIntoView({block:'center', behavior:'instant'});
  fireClick(b);
  return JSON.stringify({ok:true, label: b.getAttribute('aria-label')});
})()
"""

# Sau khi bấm: có <generated-video> chưa, lớp phủ (menu/hộp thoại) đang hiện gì, tiến độ/chữ trả lời.
PROBE_AFTER_ANIMATE_JS = """
(() => {
  const resp = [...document.querySelectorAll('model-response')].pop();
  const vids = resp ? [...resp.querySelectorAll('generated-video')] : [];
  const gifImg = vids.map(v => v.querySelector('img')).filter(i => i && i.naturalWidth > 0);
  const ov = [...document.querySelectorAll('.cdk-overlay-container *')].filter(e => e.children.length === 0 && (e.innerText || '').trim())
    .map(e => e.tagName.toLowerCase() + ':' + e.innerText.trim().slice(0, 60)).slice(0, 15);
  const kids = resp ? [...resp.querySelectorAll('generated-image, generated-video, [role="progressbar"], mat-progress-spinner, .loading, [class*="shimmer"], [class*="loading"]')]
    .map(e => e.tagName.toLowerCase() + '.' + String(e.className).slice(0, 40)).slice(0, 12) : [];
  const dl = vids.length ? [...vids[vids.length - 1].querySelectorAll('button[aria-label]')].map(b => b.getAttribute('aria-label')) : [];
  const md = resp ? resp.querySelector('.markdown') : null;
  return JSON.stringify({gifReady: gifImg.length > 0, videos: vids.length, w: gifImg[0] ? gifImg[0].naturalWidth : 0, h: gifImg[0] ? gifImg[0].naturalHeight : 0,
    busy: md ? md.getAttribute('aria-busy') : null, overlay: ov, kids: kids, dl: dl, text: resp ? (resp.innerText || '').trim().slice(0, 160) : ''});
})()
"""


# Trạng thái chờ GIF sau khi bấm "Tạo ảnh động": số GIF đã nạp (cả trang), cờ bận và chữ của câu trả lời cuối.
ANIMATE_STATE_JS = """
(() => {
  const gifs = [...document.querySelectorAll('generated-video img')].filter(i => i.naturalWidth > 0).length;
  const resp = [...document.querySelectorAll('model-response')].pop();
  const md = resp ? resp.querySelector('.markdown') : null;
  return JSON.stringify({gifs: gifs, busy: md ? md.getAttribute('aria-busy') : null, text: resp ? (resp.innerText || '').trim().slice(0, 300) : ''});
})()
"""


def _media(media):
    return media if media in _MEDIA_IMG_SEL else MEDIA_IMAGE


def count_download_js(media=MEDIA_IMAGE):
    return f"{_DL_FIND[_media(media)]}.length"


COUNT_DOWNLOAD_JS = count_download_js(MEDIA_IMAGE)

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
        // GIF: chỉ đếm khi bản xem trước đã nạp (naturalWidth > 0) — <generated-video> có mặt trước khi GIF hiện.
        info.gifs = Array.from(last.querySelectorAll('generated-video img')).filter(i => i.naturalWidth > 0).length;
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
    const imgs = last.querySelectorAll(%s);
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
CLICK_ANIMATE_JS = CLICK_ANIMATE_JS.replace("__FIRE__", _FIRE_CLICK_JS)

# Dò/bấm giao diện theo chữ (menu "+" -> "Tạo hình ảnh" -> định dạng GIF): liệt kê phần tử bấm được ở ô soạn thảo + lớp phủ, hoặc bấm phần tử khớp regex.
_UI_COMMON_JS = """
  const vis = e => !!(e.offsetWidth || e.offsetHeight);
  const SEL = 'button, [role="button"], [role="menuitem"], [role="option"], [role="menuitemradio"], [role="menuitemcheckbox"], [role="radio"], [role="tab"], mat-option, [mat-menu-item], gem-icon-button, a';
  const d = e => { const b = e.getBoundingClientRect(); return {tag: e.tagName.toLowerCase(), aria: e.getAttribute('aria-label') || '', icon: e.getAttribute('fonticonname') || (e.querySelector('mat-icon') ? e.querySelector('mat-icon').getAttribute('fonticon') || e.querySelector('mat-icon').textContent.trim() : ''),
    tid: e.getAttribute('data-test-id') || '', role: e.getAttribute('role') || '', text: (e.innerText || '').trim().slice(0, 50), on: e.getAttribute('aria-checked') || e.getAttribute('aria-selected') || e.getAttribute('aria-pressed') || '',
    r: [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]}; };
  const composer = () => document.querySelector('rich-textarea') ? document.body : null;
  const pool = (scope) => {
    const ov = [...document.querySelectorAll('.cdk-overlay-container *')].filter(e => e.matches(SEL));
    const cp = [...document.querySelectorAll('*')].filter(e => e.matches(SEL) && !e.closest('model-response, .cdk-overlay-container') && !/^(Lựa chọn khác cho|Hiện thêm|Bật.tắt|Đóng thanh|Tìm kiếm)/.test(e.getAttribute('aria-label') || '') && e.getBoundingClientRect().y > 80);
    return (scope === 'overlay' ? ov : scope === 'composer' ? cp : ov.concat(cp)).filter(vis);
  };
"""
UI_DUMP_JS = "(() => {" + _UI_COMMON_JS + """
  const chips = composer() ? [...composer().querySelectorAll('[class*="chip"], [class*="tool"], [class*="toolbox"]')].filter(vis).map(e => e.tagName.toLowerCase() + ':' + (e.innerText || '').trim().slice(0, 40)).slice(0, 10) : [];
  return JSON.stringify({overlay: pool('overlay').map(d), composer: pool('composer').map(d), chips: chips, dbg: {h: window.innerHeight, w: window.innerWidth, btn: document.querySelectorAll('button').length, vbtn: [...document.querySelectorAll('button')].filter(vis).length, url: location.pathname, conv: [...document.querySelectorAll('user-query, model-response')].map(e => e.tagName.toLowerCase() + ': ' + (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 400) + ' [' + [...e.querySelectorAll('generated-image, generated-video, img')].map(x => x.tagName.toLowerCase()).slice(0, 6).join(',') + ']').slice(0, 6), all: [...document.querySelectorAll('button')].filter(vis).map(b => (b.getAttribute('aria-label') || '').slice(0,30) + '@' + Math.round(b.getBoundingClientRect().y) + '<' + (b.closest('side-navigation-v2, bard-sidenav, model-response') ? 'nav' : b.parentElement.tagName.toLowerCase()))}});
})()"""
UI_CLICK_JS = "(() => {" + _FIRE_CLICK_JS + _UI_COMMON_JS + """
  const re = new RegExp(%s, 'i');
  const hit = pool(%s).filter(e => { const x = d(e); return re.test(x.aria) || re.test(x.text) || re.test(x.icon) || re.test(x.tid); });
  if (!hit.length) return JSON.stringify({ok: false, error: 'NO_MATCH'});
  hit.sort((a, b) => (a.offsetWidth * a.offsetHeight) - (b.offsetWidth * b.offsetHeight));      // phần tử nhỏ nhất = nút thật, không phải khung bao
  const el = hit[%d] || hit[0];
  if (!%s) fireClick(el);
  return JSON.stringify({ok: true, clicked: d(el), n: hit.length});
})()"""

# ---- Chọn MÔ HÌNH (Flash / Flash Lite / Pro / Thinking…) trên trang Gemini.
# Giao diện Gemini hay đổi nên KHÔNG đoán một selector duy nhất: tìm mọi nút nhìn thấy có chữ/aria-label giống tên mô hình hoặc "chế độ",
# ưu tiên nút gần ô nhập; mở menu, đọc các mục nhìn thấy trong lớp phủ (overlay), rồi bấm đúng mục. Không tìm thấy -> trả ok:false, KHÔNG làm gì
# thêm (app vẫn dùng mô hình mặc định của tài khoản). Xem choose_model() để biết cách chọn.
_MODEL_RE = r"/(flash|\bpro\b|thinking|\bfast\b|nhanh|t\u01b0 duy|m\u00f4 h\u00ecnh|\bmodel\b|ch\u1ebf \u0111\u1ed9|\bmode\b|\b[1-9]\.\d)/i"

MODEL_PICKER_JS = """
(() => {
    const re = """ + _MODEL_RE + """;
    const txt = el => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    document.querySelectorAll('[data-iset-picker]').forEach(e => e.removeAttribute('data-iset-picker'));
    const input = document.querySelector('rich-textarea') || document.querySelector('[contenteditable="true"]');
    const ir = input ? input.getBoundingClientRect() : null;
    const all = Array.from(document.querySelectorAll('button, [role="button"], [role="combobox"]')).filter(vis).filter(b => {
        const t = txt(b), a = b.getAttribute('aria-label') || '', d = b.getAttribute('data-test-id') || '';
        return re.test(t) || re.test(a) || /mode|model/i.test(d);
    });
    const dist = b => { if (!ir) return 0; const r = b.getBoundingClientRect(); return Math.abs(r.top - ir.bottom) + Math.abs(r.left - ir.left) * 0.2; };
    all.sort((x, y) => dist(x) - dist(y));
    const cands = all.slice(0, 12).map(b => ({tag: b.tagName, id: b.getAttribute('data-test-id'), aria: b.getAttribute('aria-label'),
                                              text: txt(b).slice(0, 60), cls: String(b.className || '').slice(0, 70)}));
    if (!all.length) return JSON.stringify({ok: false, error: 'NO_MODEL_PICKER', cands: cands});
    all[0].setAttribute('data-iset-picker', '1');
    return JSON.stringify({ok: true, current: txt(all[0]) || all[0].getAttribute('aria-label') || '', cands: cands});
})()
"""

MODEL_CLICK_PICKER_JS = """
(() => {
""" + _FIRE_CLICK_JS + """
    const b = document.querySelector('[data-iset-picker="1"]');
    if (!b) return JSON.stringify({ok: false, error: 'NO_PICKER_MARKED'});
    fireClick(b);
    return JSON.stringify({ok: true});
})()
"""

MODEL_OPTIONS_JS = """
(() => {
    const txt = el => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    document.querySelectorAll('[data-iset-opt]').forEach(e => e.removeAttribute('data-iset-opt'));
    const roots = Array.from(document.querySelectorAll('.cdk-overlay-container, [role="menu"], [role="listbox"], mat-bottom-sheet-container'));
    const seen = new Set(), items = [];
    for (const root of roots) {
        for (const el of root.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"], button, .mat-mdc-menu-item, .mdc-list-item')) {
            if (!vis(el)) continue;
            const t = txt(el);
            if (!t || t.length > 160 || seen.has(t)) continue;
            seen.add(t); items.push({el, t});
        }
    }
    items.forEach((x, i) => x.el.setAttribute('data-iset-opt', String(i)));
    return JSON.stringify({ok: true, options: items.map(x => x.t)});
})()
"""

MODEL_CLICK_OPTION_JS = """
(() => {
""" + _FIRE_CLICK_JS + """
    const b = document.querySelector('[data-iset-opt="%d"]');
    if (!b) return JSON.stringify({ok: false, error: 'NO_OPTION'});
    fireClick(b);
    return JSON.stringify({ok: true});
})()
"""

CLOSE_MENU_JS = """
(() => {
    for (const t of ['keydown', 'keyup']) {
        const ev = new KeyboardEvent(t, {key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true});
        document.dispatchEvent(ev); (document.activeElement || document.body).dispatchEvent(ev);
    }
    return JSON.stringify({ok: true});
})()
"""


def choose_model(options, prefer_flash=True):
    """Chọn mục menu mô hình: Flash (không phải Lite) -> 'Nhanh/Fast' (tên mới của Flash trong app) -> Flash Lite -> None (giữ mặc định).
    Trả (chỉ số, nhãn lý do) hoặc (None, '')."""
    low = [(o or "").casefold() for o in options]
    lite = lambda s: "lite" in s  # noqa: E731
    for i, o in enumerate(low):
        if "flash" in o and not lite(o):
            return i, "flash"
    for i, o in enumerate(low):
        if (re.search(r"\bfast\b", o) or "nhanh" in o) and not lite(o):
            return i, "fast"
    for i, o in enumerate(low):
        if "flash" in o and lite(o):
            return i, "flash-lite"
    return None, ""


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
    const comps = __DL_FIND__;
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
    const comps = __DL_FIND__;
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
    let comps = __DL_FIND__;
    if (!comps.length && __IS_IMAGE__) {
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


def _dl_js(template, media=MEDIA_IMAGE, index=None):
    """Gắn bộ tìm nút tải đúng loại vào các đoạn JS tải (SCROLL/RECT/CLICK_DOWNLOAD_JS). Các đoạn đó luôn lấy nút CUỐI,
    nên muốn nút thứ `index` thì cắt danh sách tới đó."""
    media = _media(media)
    find = _DL_FIND[media] if index is None else f"{_DL_FIND[media]}.slice(0, {int(index) + 1})"
    return (template.replace("__DL_FIND__", find)
            .replace("__IS_IMAGE__", "true" if media == MEDIA_IMAGE else "false"))


def grab_image_js(index=0, media=MEDIA_IMAGE):
    return GRAB_IMAGE_JS % (json.dumps(_MEDIA_IMG_SEL[_media(media)]), index)


# Câu trả lời NHIỀU ảnh (Tách Asset). Ảnh ngoài màn hình có thể chưa nạp nên cuộn tới ảnh chưa nạp đầu tiên.
MULTI_STATE_JS = """
(() => {
  const resps = [...document.querySelectorAll('model-response')];
  const imgs = [...document.querySelectorAll('model-response generated-image img')];
  const pending = imgs.find(i => !i.naturalWidth);
  if (pending) pending.scrollIntoView({block:'center', behavior:'instant'});
  const stop = [...document.querySelectorAll('button[aria-label]')].some(b =>
      /stop (response|generating)|ng\\u1eebng t\\u1ea1o|d\\u1eebng (t\\u1ea1o|c\\u00e2u tr\\u1ea3 l\\u1eddi|ph\\u1ea3n h\\u1ed3i)/i.test(b.getAttribute('aria-label') || ''));
  const busy = stop || resps.some(r => r.querySelector('.markdown[aria-busy="true"]'));
  const last = resps[resps.length - 1];
  const text = last ? ((last.querySelector('message-content') || last).innerText || '').trim() : '';
  return JSON.stringify({count: resps.length, images: imgs.length, loaded: imgs.filter(i => i.naturalWidth > 0).length, busy: busy, text: text});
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

    def reload_page(self):
        """Nạp lại trang Gemini bằng location.href (không dùng load_url: làm hỏng cửa sổ trên WebView2, xem new_chat)."""
        run_js(self.window, f"setTimeout(() => location.href = '{GEMINI_URL}', 0); 1", timeout=20)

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

    def _wait(self, prev_count, timeout, want_image, cancel=None, media=MEDIA_IMAGE):
        """Chờ câu trả lời MỚI (count tăng) và đã render xong (aria-busy=false).
        Nếu want_image: chờ tới khi có <generated-image> img (media="gif": <generated-video> img đã nạp)."""
        media_key = "gifs" if _media(media) == MEDIA_GIF else "images"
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
                if st.get(media_key) and busy == "false":
                    return {"ok": True, "state": st}
                # Đã trả lời xong mà không có ảnh nào -> Gemini trả lời bằng chữ
                # (từ chối bản quyền, hết hạn mức, hiểu nhầm thành câu hỏi).
                # Thoát sớm thay vì chờ hết cả timeout (trước đây tốn 5 phút mỗi lần).
                if busy == "false" and not st.get(media_key):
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

    def list_models(self, keep_open=False):
        """Đọc danh sách mô hình ở nút chọn mô hình của Gemini (mở menu rồi đóng lại; không gửi gì). Trả
        {ok, current, options:[nhãn…], cands:[…]} — `cands` là các nút đã dò (để chẩn đoán khi giao diện đổi)."""
        pick = self._js(MODEL_PICKER_JS, timeout=20)
        if not pick.get("ok"):
            return pick
        click = self._js(MODEL_CLICK_PICKER_JS)
        if not click.get("ok"):
            return {**click, "cands": pick.get("cands")}
        time.sleep(1.0)
        opts = self._js(MODEL_OPTIONS_JS)
        if not keep_open:
            self._js(CLOSE_MENU_JS)
            time.sleep(0.4)
        return {"ok": bool(opts.get("options")), "current": pick.get("current"), "options": opts.get("options") or [],
                "cands": pick.get("cands"), **({} if opts.get("options") else {"error": "NO_MODEL_OPTIONS"})}

    def select_model(self):
        """Chọn Flash (không có thì Flash Lite) cho chat hiện tại. Trả {ok, chosen, current, options}; ok:False khi không chọn được
        (khi đó vẫn dùng mô hình mặc định — người gọi chỉ nên ghi cảnh báo, không dừng việc)."""
        info = self.list_models(keep_open=True)
        if not info.get("ok"):
            return info
        idx, why = choose_model(info["options"])
        if idx is None:
            self._js(CLOSE_MENU_JS)
            return {**info, "ok": False, "error": "NO_FLASH_OPTION"}
        cur = (info.get("current") or "").casefold()
        if cur and len(cur) < 40 and cur in info["options"][idx].casefold() and ("lite" in cur) == ("lite" in info["options"][idx].casefold()):
            self._js(CLOSE_MENU_JS)                        # đang ở đúng mô hình rồi
            return {**info, "ok": True, "chosen": info["options"][idx], "why": why, "already": True}
        click = self._js(MODEL_CLICK_OPTION_JS % idx)
        time.sleep(0.8)
        self._js(CLOSE_MENU_JS)
        return {**info, "ok": bool(click.get("ok")), "chosen": info["options"][idx], "why": why,
                **({} if click.get("ok") else {"error": click.get("error")})}

    def focus_input(self):
        """Chỉ focus ô soạn thảo. Dùng trước khi Python bắn Ctrl+V THẬT ở tầng
        OS để đính ảnh tham chiếu — xem FOCUS_INPUT_JS phía trên."""
        return self._js(FOCUS_INPUT_JS, timeout=15)

    def ask_image(self, prompt, timeout=240, cancel=None, media=MEDIA_IMAGE):
        """Gửi prompt tạo ảnh, chờ ảnh xong rồi lấy ảnh về dạng data URL PNG.
        media="gif": chờ GIF; dataUrl khi đó chỉ là KHUNG ĐẦU (canvas không giữ chuyển động) — bytes GIF thật phải lấy
        bằng click_download(media="gif"). Kết quả có thêm "media"."""
        prev = self.count_responses()
        if prev is None:
            return {"ok": False, "error": "JS_TIMEOUT: trang Gemini không phản hồi"}
        sent = self.send(prompt)
        if not sent.get("ok"):
            return sent
        waited = self._wait(prev, timeout, want_image=True, cancel=cancel, media=media)
        if not waited.get("ok"):
            return waited
        time.sleep(1.0)  # để ảnh decode xong hẳn
        grab = {"ok": False, "error": "GRAB_FAILED"}
        for _ in range(5):
            # ảnh lớn -> toDataURL có thể lâu, cho hạn giờ rộng hơn
            grab = self._js(grab_image_js(0, media), timeout=60)
            if grab.get("ok"):
                grab["media"] = _media(media)
                return grab
            if grab.get("error") == "CANVAS_TAINTED" and grab.get("url"):
                fetched = _fetch_image_as_data_url(grab["url"])
                if fetched.get("ok"):
                    fetched["media"] = _media(media)
                    fetched.setdefault("w", grab.get("w"))
                    fetched.setdefault("h", grab.get("h"))
                    return fetched
                grab = fetched  # giữ lỗi tải trực tiếp để báo ra ngoài nếu vẫn thua
            time.sleep(1.5)
        return grab

    def ask_images(self, prompt, expected, timeout=600, cancel=None):
        """Gửi prompt trong chat MỚI rồi chờ câu trả lời nhiều ảnh vẽ xong HẾT. Xong khi trang hết bận và đứng yên 8s
        (đủ số ảnh) hoặc 45s (thiếu: Gemini có thể đang vẽ tiếp). Trả {ok, count}."""
        sent = self.send(prompt)
        if not sent.get("ok"):
            return sent
        deadline = time.time() + timeout
        last, since, st = None, time.time(), {}
        while time.time() < deadline:
            if cancel and cancel():
                return {"ok": False, "error": "CANCELLED"}
            time.sleep(1.5)
            now = self._js(MULTI_STATE_JS)
            if not now.get("count"):
                continue
            st = now
            key = (st["images"], st["loaded"], st["busy"], st["text"])
            if key != last:
                last, since = key, time.time()
                continue
            if st["busy"]:
                continue
            quiet, n = time.time() - since, st["images"]
            if n and ((st["loaded"] == n and quiet >= (8 if n >= expected else 45)) or quiet >= 90):
                return {"ok": True, "count": n}
            if not n and st["text"] and quiet >= 20:
                return {"ok": False, "error": "NO_IMAGE_IN_RESPONSE", "text": clean_response_text(st["text"])}
        if st.get("images"):
            return {"ok": True, "count": st["images"]}
        return {"ok": False, "error": "TIMEOUT_IMAGE", "text": clean_response_text(st.get("text"))[:500]}

    def grab_at(self, index):
        """Bản xem trước của ảnh thứ `index` trong cả chat (qua canvas)."""
        js = grab_image_js(index).replace("last.querySelectorAll(", "document.querySelectorAll(")
        grab = self._js(js, timeout=60)
        if grab.get("error") == "CANVAS_TAINTED" and grab.get("url"):
            return _fetch_image_as_data_url(grab["url"])
        return grab

    def animate_still(self, timeout=360, cancel=None):
        """Bấm nút "Tạo ảnh động" trên ảnh tĩnh MỚI NHẤT của chat đang mở rồi chờ GIF hiện (~35s đo thật). GIF tải về bằng
        click_download(media="gif"). Lỗi trả {"ok":False,"error","text"}."""
        base = self._js(ANIMATE_STATE_JS, timeout=20)
        n0 = base.get("gifs", 0) if isinstance(base, dict) else 0
        click = {}
        for _ in range(8):                                   # nút chỉ có sau khi ảnh render xong
            click = self._js(CLICK_ANIMATE_JS, timeout=30)
            if click.get("ok") or click.get("error") != "NO_ANIMATE_BUTTON":
                break
            time.sleep(1.5)
        if not click.get("ok"):
            return click
        deadline = time.time() + timeout
        quiet, seen_busy = 0, False
        while time.time() < deadline:
            if cancel and cancel():
                return {"ok": False, "error": "CANCELLED"}
            time.sleep(2.0)
            st = self._js(ANIMATE_STATE_JS, timeout=20)
            if not isinstance(st, dict):
                continue
            if st.get("gifs", 0) > n0 and st.get("busy") == "false":
                time.sleep(1.0)
                return {"ok": True}
            # Chỉ coi là hỏng khi Gemini ĐÃ từng bận (đã bắt đầu tạo) rồi trả lời xong mà vẫn không có GIF — ngay sau khi bấm,
            # câu trả lời cũ (ảnh tĩnh) còn busy=false nên chưa được kết luận gì.
            if st.get("busy") == "true":
                seen_busy = True
            if seen_busy and st.get("busy") == "false" and st.get("gifs", 0) <= n0:
                quiet += 1
                if quiet >= 6:
                    return {"ok": False, "error": "NO_GIF_IN_RESPONSE", "text": st.get("text", "")}
            else:
                quiet = 0
        return {"ok": False, "error": "GIF_TIMEOUT", "text": (self._js(ANIMATE_STATE_JS, timeout=20) or {}).get("text", "")}

    def ui_dump(self):
        return self._js(UI_DUMP_JS, timeout=20)

    def ui_click(self, pattern, scope="any", index=0, real=False):
        """Bấm phần tử nhìn thấy (ô soạn thảo/lớp phủ) có nhãn, chữ hoặc icon khớp regex `pattern`. real=True: chuột THẬT qua CDP vào tâm phần
        tử (menu của Gemini có lúc bỏ qua sự kiện tổng hợp). Trả {ok, clicked} hoặc NO_MATCH."""
        res = self._js(UI_CLICK_JS % (json.dumps(pattern), json.dumps(scope), index, "true" if real else "false"), timeout=20)
        if real and res.get("ok"):
            x, y, w, h = res["clicked"]["r"]
            self.real_hover(x + w / 2, y + h / 2)
            time.sleep(0.15)
            res["real_ok"] = self.real_click(x + w / 2, y + h / 2)
            if not res["real_ok"]:
                res = {"ok": False, "error": "REAL_CLICK_FAILED"}
        return res

    # (regex, phạm vi, chuột thật?). 2026-12-14 giao diện Gemini mới: bấm "+" bằng chuột THẬT thì sau khi chọn "Tạo hình ảnh"
    # hàng "Tỷ lệ khung hình | Định dạng" không hiện -> 2 bước đầu bấm bằng JS, 2 bước sau bằng chuột thật (đã dò cả 3 cách).
    # Neo ^…$ ở bước "+": nút "Tải tệp lên" có data-test-id "...uploader-button" từng khớp "Upload" và bị bấm nhầm.
    GIF_TOOL_STEPS = (
        ("^(Nội dung tải lên và công cụ|Upload files and tools|Add files|Tools|plus)$", "composer", False),
        ("Tạo hình ảnh|Create image", "overlay", False),
        ("^(Định dạng|Format)", "composer", True),
        ("^GIF$", "overlay", True),
    )

    def select_gif_tool(self):
        """Bấm "+" -> "Tạo hình ảnh" -> "Định dạng" -> "GIF" (mỗi bước thử lại vài lần vì menu hiện chậm), rồi kiểm nút "Định dạng, GIF" đã hiện. Gọi SAU khi dán ảnh."""
        for pat, scope, real in self.GIF_TOOL_STEPS:
            res = {}
            for _ in range(6):
                res = self.ui_click(pat, scope, real=real)
                if res.get("ok"):
                    break
                time.sleep(1.0)
            if not res.get("ok"):
                return {"ok": False, "error": f"GIF_TOOL_STEP_FAILED: {pat} ({res.get('error')})"}
            time.sleep(1.2)
        dump = self.ui_dump()
        seen = [x for x in (dump.get("composer") or []) if x["r"][0] > 330 and re.search(r"gif", (x.get("text") or "") + " " + (x.get("aria") or ""), re.I)]   # x>330: bỏ các chat cũ ở thanh bên (có chữ GIF)
        return {"ok": bool(seen), **({} if seen else {"error": "GIF_TOOL_NOT_SHOWN"})}

    def chat_path(self) -> str:
        """Đường dẫn của đoạn chat đang mở, để sau này quay lại đúng chỗ."""
        state = self._js(CHAT_STATE_JS, timeout=15)
        return state.get("path") or "" if isinstance(state, dict) else ""

    def open_chat(self, path: str, timeout: int = 45, media=MEDIA_IMAGE) -> bool:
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
            if self.download_button_count(media) > 0:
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

    def real_hover(self, x: float, y: float) -> bool:
        """Di chuột THẬT (CDP) tới toạ độ trong trang — làm hiện các nút chỉ bật khi rê chuột (nút tải GIF)."""
        return self.cdp("Input.dispatchMouseEvent", '{"type":"mouseMoved","x":%.0f,"y":%.0f}' % (x, y))

    def download_button_count(self, media=MEDIA_IMAGE) -> int:
        try:
            return int(run_js(self.window, count_download_js(media), timeout=15) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def click_download(self, timeout=25, media=MEDIA_IMAGE, index=None):
        """Bấm nút 'Tải hình ảnh có kích thước đầy đủ xuống' của Gemini.

        PHẢI CHỜ NÚT HIỆN RA TRƯỚC. _wait() trả về ngay khi <generated-image> đã
        vẽ xong, nhưng nút tải là component riêng, render sau đó vài giây. Bấm
        ngay lúc thấy ảnh thì DOM chưa có nút: JS trả NO_DOWNLOAD_BUTTON, app
        lặng lẽ lưu bản canvas 1024px thay cho bản thật ~8MB, và không báo gì cả.
        Đúng lỗi này đã làm hỏng cả một loạt ảnh.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.download_button_count(media) > (index or 0):
                break
            time.sleep(0.8)
        else:
            return {"ok": False, "error": "NO_DOWNLOAD_BUTTON_IN_TIME"}

        # Ưu tiên chuột thật; chỉ lùi về click tổng hợp khi không gọi được CDP
        # (backend Qt chẳng hạn) — lúc đó chấp nhận chỉ tải được ảnh đầu tiên.
        # Nút tải GIF bị ẩn tới khi rê chuột vào GIF: gem-icon-button opacity 0 VÀ button pointer-events:none — đo thật
        # trên trang: lúc đó elementFromPoint tại tâm nút trả về div.action-buttons, bấm chuột sẽ trượt. Rê chuột (CDP
        # mouseMoved) tới đúng chỗ nút trước -> pointer-events:auto, rồi mới bấm. Làm luôn cho ảnh tĩnh, vô hại.
        self._js(_dl_js(SCROLL_DOWNLOAD_JS, media, index), timeout=20)
        time.sleep(0.8)          # để cuộn dừng hẳn rồi mới đọc toạ độ
        rect = self._js(_dl_js(DOWNLOAD_RECT_JS, media, index), timeout=20)
        if rect.get("ok") and self.real_hover(rect["x"], rect["y"]):
            time.sleep(0.5)      # chờ hiệu ứng hiện nút
        if rect.get("ok") and self.real_click(rect["x"], rect["y"]):
            return {"ok": True, "how": "real_click",
                    "x": round(rect["x"]), "y": round(rect["y"])}
        result = self._js(_dl_js(CLICK_DOWNLOAD_JS, media, index))
        result["how"] = "synthetic"
        return result
