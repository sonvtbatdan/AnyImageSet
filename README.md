# AnyImageSet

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
- **Tách Asset** (nút ở cột trái): chọn/dán ảnh tổng thể, liệt kê asset (mỗi dòng một cái) → Gemini trả mỗi asset một ảnh nền trong suốt,
  kèm (tuỳ chọn) ảnh nền đã bỏ các asset. Tất cả được tải về, khử watermark, lưu vào `<tên ảnh>_assets/` cạnh ảnh gốc cùng bản sao ảnh gốc.
  Dùng tài khoản chính (`splitter.py`).
- **GIF động**: tab Phong cách → **Loại đầu ra → GIF động (~3s)**. Luồng: vẽ ảnh tĩnh (theo tỉ lệ/ref/style) → khử watermark → Gemini nhìn ảnh viết
  mô tả chuyển động (hoặc dùng `motions` trong spec) → ảnh sạch được đưa ngược lên chat mới, app tự bấm **"+" → Tạo hình ảnh → Định dạng → GIF**
  và gửi prompt bắt đầu bằng "Create a GIF." → tải GIF (~640×360, ~1,5 phút) cạnh ảnh tĩnh, khử watermark GIF (`tools/GeminiWatermarkToolGif.exe`).
  Thử lại tới 3 lần khi Gemini trả chữ "không tạo được GIF". Cần gói Google AI ở nước Google đã mở tính năng.
  Batch: `"format": "gif"` (+ `"motions": {tên: mô tả}` tuỳ chọn); chạy ẩn: `main.py --batch spec.json --background`.

## Cổng web cho bạn bè (AnyImageSet Web)

Trang web trên Cloudflare (thư mục `portal/`, hợp đồng API ở `portal/API.md`): bạn bè nhập **mã mời** + tên, đặt ảnh theo 6 loại:
`draft` (nháp, tài khoản thường), `scene` (nền/phong cảnh, VIP), `asset` (VIP + nền trong suốt, tự khử watermark, tách nền, cắt gọn viền),
nền tím FF00FF (kèm bản đã cắt nền), GIF động, tách sprite. Kết quả xếp theo đúng thứ tự dòng prompt (tên tệp `NN Tên.png`), tải từng ảnh hoặc cả gói zip.
Nút **Tải Hook.MD** cho ra tệp hướng dẫn riêng của từng người (kèm khoá API) để Claude trên máy họ tự đặt ảnh + tải về (kèm sẵn `aiset.py`).
Mẫu tệp: `portal/public/hook.template.md` (sửa rồi `wrangler deploy`).
Ảnh và đơn **tự xoá sau 3 ngày**.

- Máy này nhận đơn bằng `main.py --portal-agent` (chạy ngầm, chỉ gọi ra ngoài, không mở cổng): bật ở **Cài đặt → Cổng web cho bạn bè**
  (bật = chạy ngay + tự chạy khi mở máy). Tài khoản theo loại ảnh (`portal_agent.lanes_for`): nháp = hạng free, nền/magenta = plus+pro, asset/gif/split = pro; **trừ tài khoản chính**; log ở `.portal/agent.log`.
- Cấu hình `portal.json` (địa chỉ trang, khoá máy, mã admin; KHÔNG commit). Bản sao ở `D:\GitHub Projects\_local\anyimageset_web.json`.
- Mã mời/khoá nằm trong bí mật của Worker: đổi mã mời bằng `cd portal && npx wrangler secret put INVITE_CODES` (nhiều mã cách nhau dấu phẩy).
  Đăng nhập bằng mã admin thì thấy đơn của mọi người.
- Kho tệp hiện là Workers KV (miễn phí 1 GB). Bật R2 trên Cloudflare rồi thêm `[[r2_buckets]] binding = "BUCKET"` vào `portal/wrangler.toml` để có 10 GB.
- Cập nhật trang/máy chủ: `cd portal && npx wrangler deploy`. Test không cần Gemini: đặt biến `PORTAL_BATCH_CMD` trỏ tới `tests/fake_portal_batch.py`.

## Cài đặt nhanh (khuyên dùng)

1. Vào trang **[Releases](../../releases)**, tải `AnyImageSet-Windows.zip`.
2. Giải nén ra một thư mục bất kỳ (nên là thư mục bạn có quyền ghi, vd `D:\AnyImageSet`).
3. Chạy `AnyImageSet.exe`.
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

Watermark của ảnh tĩnh được khử bằng `wmremove.py` (cần `numpy`, mẫu alpha trong `tools/`). GIF dùng `tools/GeminiWatermarkToolGif.exe`.

Tự đóng gói file `.exe`: chạy `build.bat` → kết quả ở `dist\AnyImageSet\`.

## Dữ liệu của bạn lưu ở đâu

Tất cả nằm cạnh `AnyImageSet.exe`, không gửi đi đâu ngoài gemini.google.com:

| Đường dẫn | Nội dung |
|---|---|
| `output/<Set>/<Object>_<thời gian>.png` | ảnh đã tạo, kèm `_prompts.jsonl` |
| `sets.json`, `settings.json`, `refs/` | dữ liệu set/object, cài đặt, ảnh tham khảo |
| `.webview_data/` | phiên đăng nhập Google (WebView2 mã hoá cookie bằng DPAPI, thư mục chỉ mình bạn đọc được) |
| `accounts.json`, `.webview_data_<id>/`, `profiles/<id>/` | sổ tài khoản Gemini + phiên đăng nhập/dữ liệu của từng tài khoản phụ |

> **Đừng chia sẻ thư mục `.webview_data/`** — đó là phiên đăng nhập Google của bạn.

## Chế độ batch (dòng lệnh)

Dùng khi muốn chạy tự động, không bấm gì trong giao diện:

```
AnyImageSet.exe --batch spec.json        (hoặc: python main.py --batch spec.json)
```

App tự đợi đăng nhập Gemini → tạo/cập nhật Set + Object từ `spec.json` → tạo ảnh cho object chưa có ảnh → tự tạo lại
phần thiếu (`retries` vòng) → ghi trạng thái ra `status_path` → tự thoát với mã: `0` xong · `2` còn thiếu · `3` hết hạn mức · `1` lỗi.
Chạy lại chỉ tạo phần còn thiếu; `redo` buộc vẽ lại object chỉ định. Đầy đủ các trường của spec/status nằm trong docstring
của [`batch.py`](batch.py). Không chạy cùng lúc với cửa sổ AnyImageSet đang mở (chung phiên đăng nhập).

Mỗi object trong spec có thể kèm ảnh tham khảo nhân vật/bối cảnh:
`refs: [{label, kind: "character"|"setting", desc, images: [đường dẫn]}]` (tối đa 8 ảnh chủ thể, tự thu nhỏ ≤1024px).

Test không cần Gemini: `python tests/test_batch.py`, `python tests/test_subject_refs.py`.

## Nhiều tài khoản Gemini (tạo ảnh nhiều luồng)

Không giới hạn số tài khoản. Mỗi tài khoản Google là một **hồ sơ** riêng (phiên đăng nhập + dữ liệu riêng) chạy **song song một luồng**:

1. **Cài đặt → Tài khoản Gemini → + Thêm tài khoản**, đặt tên gọi (email chỉ để bạn nhận biết — AnyImageSet **không lưu mật khẩu**).
2. Bấm **Đăng nhập** ở từng tài khoản: cửa sổ Gemini của hồ sơ đó hiện ra, đăng nhập Google như bình thường **một lần**, phiên được nhớ.
3. Tick các tài khoản muốn dùng. Từ **2 tài khoản bật trở lên**, bấm **Tạo** là các object được đưa vào một **hàng đợi chung** và mỗi tài khoản
   (tài khoản chính chạy ngay trong cửa sổ này, các tài khoản khác chạy ngầm) **tự lấy object kế tiếp khi rảnh** — luồng nhanh làm nhiều hơn,
   luồng đang chờ đăng nhập không làm chậm cả nhóm, ảnh gộp về cùng một thư mục. Tài khoản nào hết hạn mức thì trả việc đang làm dở lại hàng đợi
   cho tài khoản khác ngay; object Gemini không trả ảnh được thử ở một tài khoản **khác** (tối đa 2 lần); luồng chết/treo được trả việc và mở lại.

Chế độ batch cũng dùng được: thêm `"accounts": ["main", "a2", ...]` vào spec (từ 2 tài khoản) thì `--batch` chạy bộ điều phối không cửa sổ
(`multi.py`) với cùng mã thoát. Chạy riêng một tài khoản phụ: `main.py --profile a2`; chỉ mở cửa sổ đăng nhập: `main.py --login --profile a2`.
Danh sách tài khoản nằm trong `accounts.json`; trạng thái đăng nhập ở `login.json` của từng hồ sơ; hồ sơ phụ ở `.webview_data_<id>/` và `profiles/<id>/`
(**đừng chia sẻ** các thư mục `.webview_data*`). Test: `python tests/test_multi.py`, `tests/test_multi_gui.py`, `tests/ui_accounts.py`.

## Hạng tài khoản

Mỗi tài khoản chọn **Free** (ảnh nhỏ), **Plus** (ảnh lớn) hoặc **Pro** (nền trong suốt thật, GIF). Mỗi Set chọn hạng tối thiểu ở tab Phong cách;
GIF và "Nền trong suốt thật" tự đòi Pro. Chỉ tài khoản đủ hạng nhận việc. Batch: `"tier"`, `"transparent"`.

## Cấu trúc mã nguồn

| File | Vai trò |
|---|---|
| `main.py` | khởi động 2 cửa sổ (Gemini + giao diện), `js_api` cho giao diện |
| `engine.py` | hàng đợi, dựng prompt, xử lý từ chối/hết hạn mức, tải ảnh full-res |
| `core_gemini.py` | bảo mật phiên, tải file WebView2, clipboard, xoá watermark, Win32 |
| `store.py` | dữ liệu set/object (`sets.json`) + parser import |
| `gemini_driver.py` | điều khiển trang Gemini |
| `batch.py` | chế độ batch |
| `accounts.py` · `multi.py` · `winwatch.py` | sổ tài khoản Gemini · điều phối nhiều tài khoản/luồng · phát hiện cửa sổ treo |
| `ui/index.html` | giao diện |

## Lưu ý

Ứng dụng điều khiển trang web Gemini bằng tài khoản của bạn, nên tuân theo hạn mức và điều khoản sử dụng của Google;
giao diện Gemini thay đổi thì công cụ có thể cần cập nhật. Không liên kết với Google.
Giấy phép: [MIT](LICENSE). `GeminiWatermarkTool` là phần mềm bên thứ ba (MIT), xem `tools/GeminiWatermarkTool-LICENSE.txt`.
