# ImageSet

Tạo **bộ ảnh đồng bộ phong cách** bằng gemini.google.com — dùng chính tài khoản Google đã đăng nhập,
không API key, không billing. Lõi Gemini/đăng nhập/bảo mật lấy từ AnyWallpaper.

- **Set**: do bạn tự đặt (vd "Spell Card – The Last Tree"), không hỏi Gemini về chủ đề.
- **Object**: từng item trong set (vd "Fire Spell"), mỗi cái có tên + prompt riêng.
  Nút **Import file prompt** nạp hàng loạt từ .txt/.md (`Tên: prompt`, `Tên - prompt`, `Tên | prompt`,
  tiêu đề `## Tên` + dòng mô tả bên dưới, hoặc khối cách nhau dòng trống) và cho sửa trước khi thêm.
- **Phong cách chung** áp cho cả set: khối style chèn nguyên văn vào mọi prompt, cộng (tuỳ chọn) một
  **ảnh style mẫu** đính kèm vào mọi lần tạo. Chuột phải một ảnh đã tạo → "Dùng làm ảnh style mẫu của set"
  để khoá cả bộ theo ảnh ưng ý nhất.

## Chạy
```
py -3 -m venv .venv && .venv\Scripts\python.exe -m pip install -r requirements.txt
run.bat
```
Lần đầu đăng nhập Google ở cửa sổ "Gemini (nền)", xong bấm **Ẩn Gemini**. Phiên lưu trong `.webview_data/`
(WebView2 mã hoá cookie bằng DPAPI, thư mục bị khoá quyền chỉ mình bạn).
Cần `tools/GeminiWatermarkTool.exe` (github.com/allenk/GeminiWatermarkTool) để tự xoá watermark.

## Cấu trúc
| File | Vai trò |
|---|---|
| `main.py` | khởi động 2 cửa sổ (Gemini + UI), `js_api` cho giao diện |
| `engine.py` | hàng đợi, dựng prompt, từ chối/hết hạn mức, tải full-res |
| `core_gemini.py` | bảo mật phiên, tải file WebView2, clipboard, watermark, Win32 |
| `store.py` | dữ liệu set/object (`sets.json`) + parser import |
| `gemini_driver.py` | điều khiển DOM Gemini (giữ nguyên từ AnyWallpaper) |
| `ui/index.html` | giao diện (theme tối theo ReadAnyBook) |

Ảnh lưu ở `output/<Set>/<Object>_<thời gian>.png`, kèm `_prompts.jsonl`.

## Chế độ batch (cho AnyVideo)

`run.bat --batch spec.json` (hoặc `python main.py --batch spec.json`): app tự đợi đăng nhập Gemini → tạo/cập nhật Set + Object từ spec →
tạo ảnh cho object chưa có ảnh → tự tạo lại phần thiếu (`retries` vòng) → ghi trạng thái ra `status_path` → tự thoát (0 done · 2 partial ·
3 hết hạn mức · 1 lỗi). Xem `batch.py` (docstring có đủ trường của spec/status). Hết hạn mức thì thoát chứ không treo; chạy lại chỉ tạo phần
còn thiếu. `redo` buộc vẽ lại object chỉ định. Không dùng chung với cửa sổ ImageSet đang mở (chung phiên đăng nhập). Test không cần Gemini:
`python tests/test_batch.py` (Engine giả).

### Ảnh tham khảo nhân vật/bối cảnh theo từng object (2026-10-07)
Trong spec, mỗi object có thể mang `refs: [{label, kind: "character"|"setting", desc, images: [đường dẫn]}]`. Engine dán ảnh style (nếu có) rồi từng ảnh chủ thể (Ctrl+V thật, đúng thứ tự) và thêm vào prompt khối "Reference images are attached in this order: …" (+ `desc`). Tối đa 8 ảnh chủ thể/ảnh, thu nhỏ ≤1024px. Object không có `refs` → hành vi cũ. Giao diện thường không dùng tính năng này. Test: `python tests/test_subject_refs.py`.

### Chờ sẵn sàng + lỗi "not responding" (2026-10-06)

Triệu chứng: mở `--batch` lúc máy bận thì cả cửa sổ ImageSet lẫn Gemini "Not Responding" vĩnh viễn ngay khi vừa bắt đầu gửi yêu cầu.
**Gốc**: `Api.engine` là thuộc tính CÔNG KHAI; khi trang nạp xong pywebview duyệt `dir(api)` và đi sâu đệ quy `engine → driver → window →
native → WinForms/COM` (hàng nghìn truy cập chéo luồng, lỗi "maximum recursion depth exceeded" ghi vào `app_debug.log`). Đã đổi thành
`_engine` (mọi thuộc tính nặng của Api phải có gạch dưới — xem docstring `class Api`). **Thêm**: batch chỉ gửi yêu cầu sau khi (1) cả 2 cửa sổ
phát sự kiện `loaded`, (2) trang Gemini phản hồi 2 lần liên tiếp, (3) đợi thêm 4s (`settle_s`); trạng thái `waiting_ready` hiện cho Hub.
Đo thật (16 lõi CPU kín việc): trước khi sửa treo vĩnh viễn; sau khi sửa chạy xong 2 ảnh, 0 lỗi mới trong log.
