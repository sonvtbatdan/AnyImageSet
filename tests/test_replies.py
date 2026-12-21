"""Xử lý khi Gemini trả chữ thay vì ảnh (không gọi Gemini thật)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine as E  # noqa: E402

BROKEN = ["I encountered an error doing what you asked. Could you try again?",
          "I'm having a hard time fulfilling your request. Can I help you with something else instead?",
          "I seem to be encountering an error. Can I try something else for you?",
          "Sorry, something went wrong. Please try your request again.",
          "I cannot generate raw image files directly in this interface, but here is the prompt",
          "Tôi chỉ là một mô hình ngôn ngữ, nên không thể trợ giúp về điều đó."]
REFUSED = ["I can't generate the image you requested right now due to interests of third-party content providers.",
           "I can help with all sorts of things, but that request may go against my guidelines."]
QUOTA = "I can create more images as soon as your limit resets. Check your usage in Settings."

failed = []


def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond:
        failed.append(name)


check("lỗi phiên nhận đúng", all(E.looks_broken(t) and not E.looks_like_refusal(t) for t in BROKEN))
check("từ chối nội dung nhận đúng", all(E.looks_like_refusal(t) and not E.looks_broken(t) for t in REFUSED))
check("hết hạn mức nhận đúng", E.looks_like_quota(QUOTA) and not E.looks_broken(QUOTA))


class Driver:
    def __init__(self, *a, **k):
        self.reloads = 0

    def reload_page(self):
        self.reloads += 1

    def wait_ready(self, timeout=0):
        return {}


def make(reply):
    e = E.Engine(None, None, Driver)
    e.sent, e.errs = [], []
    e._ask_image = lambda p, **k: (e.sent.append(p), {"ok": False, "error": "NO_IMAGE_IN_RESPONSE", "text": reply})[1]
    e._log_refusal = lambda *a: None
    e._report_error = lambda msg, code=None: e.errs.append(code)
    e._make_safe_prompt = lambda base: "safe"
    return e


E.BROKEN_WAITS = (0,) * 5
E.time.sleep = lambda s: None
job = lambda: E.Job({"id": "s", "name": "S"}, {"id": "o", "name": "O", "prompt": "a red barn"})

e = make(BROKEN[0])
e._run_job(job())
check("lỗi phiên: nạp lại trang rồi mới gửi lại", e.driver.reloads == 1 and len(e.sent) == 2)
for _ in range(10):
    if e.resume_event.is_set():
        e._run_job(job())
check("lỗi liên tục: tạm dừng, không đốt thêm", not e.resume_event.is_set() and len(e.sent) <= 11 and e.pause_reason)
check("việc đang dở được trả về hàng đợi", e.job_queue.qsize() == 1)
e.resume()
check("bấm Tiếp tục thì xoá bộ đếm", e._broken_streak == 0 and e.pause_reason is None)

e = make(REFUSED[0])
for _ in range(4):
    e._run_job(job())
check("bị chặn bản quyền: chỉ gửi 2 lần dù chạy 4 vòng", len(e.sent) == 2 and e.errs.count("REFUSED") == 3)

print("\n" + ("TẤT CẢ ĐẠT" if not failed else f"HỎNG {len(failed)}"))
sys.exit(1 if failed else 0)
