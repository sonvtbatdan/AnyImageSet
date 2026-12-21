# AnyImageSet Web — API (hợp đồng giữa trang, Worker và máy tạo ảnh)

Trang: `public/index.html` (một tệp, tự chứa CSS/JS, không thư viện ngoài). Worker: `src/worker.js`.
Mọi JSON trả về có `ok` (true/false); lỗi có `error` (tiếng Việt, hiện thẳng cho người dùng).

## Người dùng (cookie `sid`, HttpOnly, 30 ngày — HOẶC header `Authorization: Bearer <token>` cho Claude/công cụ dòng lệnh)
- `POST /api/login` `{code, name}` → `{ok, name, admin, token}` (`token` = khoá API 180 ngày). Sai mã: 403 `{ok:false,error}`.
- `POST /api/logout` → `{ok}`
- `GET /api/me` → `{ok, name, admin}` hoặc 401.
- `GET /api/status` → `{ok, agent_online, agent_seen, queued}` (máy tạo ảnh được coi là bật nếu hỏi việc trong 60 giây qua).
- `POST /api/jobs` multipart:
  - `mode`: `draft` (ảnh nháp/ý tưởng, tài khoản thường) | `scene` (ảnh nền/phong cảnh, tài khoản VIP) | `asset` (asset: VIP, nền trong suốt alpha=0, tự khử watermark + tách nền + trim gọn) | `magenta` | `gif` | `split`. Cũ: `image`=`scene`, `transparent`=`asset` (vẫn nhận).
  - `title`: tên nhóm (tuỳ chọn, ≤ 80 ký tự) — hiện làm tiêu đề nhóm và tên tệp zip
  - `prompts`: văn bản, mỗi dòng một ảnh; dòng dạng `Tên: mô tả` thì lấy Tên (không bắt buộc với `split`)
  - `ratio`: `1:1` `16:9` `9:16` `4:3` `3:4` `21:9` `9:21` (bỏ trống = để Gemini tự chọn)
  - `style`: văn bản phong cách chung (tuỳ chọn)
  - `cut`: `1` = (chỉ `magenta`) tạo thêm bản đã cắt nền tím thành trong suốt
  - `image`: tệp ảnh (tuỳ chọn; `split` BẮT BUỘC = ảnh tổng cần tách; `gif` = ảnh có sẵn để làm động, khi đó `prompts` là mô tả chuyển động, mỗi dòng 1 GIF; chế độ khác = ảnh mẫu phong cách)
  - `assets`: (chỉ `split`) danh sách asset, mỗi dòng một cái
  - `background`: (chỉ `split`) `1` = thêm ảnh nền đã bỏ asset
  → `{ok, job}`. Giới hạn: ≤ 30 dòng prompt, ảnh ≤ 20 MB.
- `GET /api/jobs/:id` → `{ok, job}` (một đơn, để chờ kết quả).
- `GET /api/token` → `{ok, token}` khoá API của người đang đăng nhập.
- `GET /api/hook` → tải tệp `Hook.MD` (hướng dẫn cho Claude của bạn bè, đã điền địa chỉ, tên và khoá API của chính họ).
- `GET /api/jobs` → `{ok, jobs:[Job]}` mới nhất trước (admin thấy của mọi người).
- `DELETE /api/jobs/:id` → huỷ (chỉ khi `queued`) hoặc xoá (khi đã xong).
- `GET /f/:id/:file` → tải tệp (đúng chủ hoặc admin). `?inline=1` để xem trong trang.

Job: `{id, owner, created, updated, expires, mode, title, params, status, message, progress:{done,total}, files:[File], zip, zips}`
- `params.prompts` (hoặc `params.assets` với `split`) = danh sách dòng người dùng gửi, đúng thứ tự → ảnh nhóm theo `File.idx`.
- `status`: `queued` | `running` | `done` | `partial` | `error` | `cancelled`
- File: `{name, size, thumb, idx, kind}`; `idx` = số thứ tự dòng prompt (từ 1; với `split` là thứ tự asset, nền = số cuối); `kind` = `main` | `cut` (bản đã cắt nền tím FF00FF thành trong suốt). Tên tệp bắt đầu bằng `NN ` (NN = idx) nên sắp theo tên là đúng thứ tự. `thumb` = tên tệp ảnh nhỏ (webp) để hiện lưới, null nếu không có. `files` đã sắp theo idx.
- `zips`: danh sách tệp zip (mỗi tệp ≤ 24 MB; nhiều tệp nếu tổng lớn), [] nếu không có; `zip` = phần đầu hoặc null. Nhiều phần hoặc không có zip: trang tự gói tất cả thành MỘT zip ngay trong trình duyệt.
- Tệp tự xoá sau 3 ngày (`expires`, mili-giây).

## Máy tạo ảnh (header `Authorization: Bearer <AGENT_TOKEN>`)
- `POST /api/agent/claim` → `{ok, job|null}` (lấy việc `queued` cũ nhất, chuyển `running`; cũng là nhịp tim).
- `POST /api/agent/requeue` → đưa mọi việc `running` về `queued` (khi máy khởi động lại).
- `GET /api/agent/in/:id/:file` → tải tệp đầu vào.
- `PUT /api/agent/out/:id/:file` body = bytes → lưu tệp kết quả.
- `POST /api/agent/progress/:id` `{message, done, total}`
- `POST /api/agent/finish/:id` `{status, message, files:[{name,size,thumb,idx,kind}], zips:[tên]}`
