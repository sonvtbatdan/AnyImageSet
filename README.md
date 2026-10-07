# ImageSet

Tạo **bộ ảnh đồng bộ phong cách** bằng [gemini.google.com](https://gemini.google.com) — dùng chính tài khoản Google
của bạn, **không cần API key, không billing**. Chỉ dành cho Windows.

- **Set**: bộ ảnh do bạn tự đặt tên (vd "Spell Card – Fantasy").
- **Object**: từng ảnh trong set (vd "Fire Spell"), mỗi cái có tên + prompt riêng.
  Nút **Import file prompt** nạp hàng loạt từ file `.txt`/`.md` rồi cho sửa trước khi thêm. Các dạng được nhận:
  `Tên: prompt`, `Tên - prompt`, `Tên | prompt`, tiêu đề `## Tên` + dòng mô tả bên dưới, hoặc các khối cách nhau dòng trống.
- **Phong cách chung** áp cho cả set: khối style được chèn nguyên văn vào mọi prompt, cộng (tuỳ chọn) một
  **ảnh style mẫu** đính kèm vào mọi lần tạo. Chuột phải một ảnh đã tạo → "Dùng làm ảnh style mẫu của set"
  để khoá cả bộ theo ảnh ưng ý nhất.
- Tự xoá watermark Gemini, tự tạo lại ảnh bị từ chối/lỗi, dừng đúng lúc khi hết hạn mức.

## Cài đặt nhanh (khuyên dùng)

1. Vào trang **[Releases](../../releases)**, tải `ImageSet-Windows.zip`.
2. Giải nén ra một thư mục bất kỳ (nên là thư mục bạn có quyền ghi, vd `D:\ImageSet`).
3. Chạy `ImageSet.exe`.
4. Lần đầu: đăng nhập Google ở cửa sổ **Gemini (nền)**, xong bấm **Ẩn Gemini**. Từ lần sau không cần đăng nhập lại.

Yêu cầu: Windows 10/11 có [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)
(Windows 11 và Windows 10 mới đã có sẵn) và một tài khoản Google dùng được Gemini.

## Chạy từ mã nguồn

Cần Python 3.10+.

```
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
run.bat
```

Để tự xoá watermark, tải `GeminiWatermarkTool.exe` từ
[github.com/allenk/GeminiWatermarkTool](https://github.com/allenk/GeminiWatermarkTool) và đặt vào thư mục `tools/`
(bản phát hành đã kèm sẵn).

Tự đóng gói file `.exe`: chạy `build.bat` → kết quả ở `dist\ImageSet\`.

## Dữ liệu của bạn lưu ở đâu

Tất cả nằm cạnh `ImageSet.exe`, không gửi đi đâu ngoài gemini.google.com:

| Đường dẫn | Nội dung |
|---|---|
| `output/<Set>/<Object>_<thời gian>.png` | ảnh đã tạo, kèm `_prompts.jsonl` |
| `sets.json`, `settings.json`, `refs/` | dữ liệu set/object, cài đặt, ảnh tham khảo |
| `.webview_data/` | phiên đăng nhập Google (WebView2 mã hoá cookie bằng DPAPI, thư mục chỉ mình bạn đọc được) |

> **Đừng chia sẻ thư mục `.webview_data/`** — đó là phiên đăng nhập Google của bạn.

## Chế độ batch (dòng lệnh)

Dùng khi muốn chạy tự động, không bấm gì trong giao diện:

```
ImageSet.exe --batch spec.json        (hoặc: python main.py --batch spec.json)
```

App tự đợi đăng nhập Gemini → tạo/cập nhật Set + Object từ `spec.json` → tạo ảnh cho object chưa có ảnh → tự tạo lại
phần thiếu (`retries` vòng) → ghi trạng thái ra `status_path` → tự thoát với mã: `0` xong · `2` còn thiếu · `3` hết hạn mức · `1` lỗi.
Chạy lại chỉ tạo phần còn thiếu; `redo` buộc vẽ lại object chỉ định. Đầy đủ các trường của spec/status nằm trong docstring
của [`batch.py`](batch.py). Không chạy cùng lúc với cửa sổ ImageSet đang mở (chung phiên đăng nhập).

Mỗi object trong spec có thể kèm ảnh tham khảo nhân vật/bối cảnh:
`refs: [{label, kind: "character"|"setting", desc, images: [đường dẫn]}]` (tối đa 8 ảnh chủ thể, tự thu nhỏ ≤1024px).

Test không cần Gemini: `python tests/test_batch.py`, `python tests/test_subject_refs.py`.

## Cấu trúc mã nguồn

| File | Vai trò |
|---|---|
| `main.py` | khởi động 2 cửa sổ (Gemini + giao diện), `js_api` cho giao diện |
| `engine.py` | hàng đợi, dựng prompt, xử lý từ chối/hết hạn mức, tải ảnh full-res |
| `core_gemini.py` | bảo mật phiên, tải file WebView2, clipboard, xoá watermark, Win32 |
| `store.py` | dữ liệu set/object (`sets.json`) + parser import |
| `gemini_driver.py` | điều khiển trang Gemini |
| `batch.py` | chế độ batch |
| `ui/index.html` | giao diện |

## Lưu ý

Ứng dụng điều khiển trang web Gemini bằng tài khoản của bạn, nên tuân theo hạn mức và điều khoản sử dụng của Google;
giao diện Gemini thay đổi thì công cụ có thể cần cập nhật. Không liên kết với Google.
Giấy phép: [MIT](LICENSE). `GeminiWatermarkTool` là phần mềm bên thứ ba (MIT), xem `tools/GeminiWatermarkTool-LICENSE.txt`.
