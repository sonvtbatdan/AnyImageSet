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
