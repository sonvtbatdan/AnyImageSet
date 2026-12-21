# Việc 1 — Trang web đặt ảnh của AnyImageSet

**Vì sao:** Chủ app cho bạn bè dùng chung máy tạo ảnh AnyImageSet qua một trang web. Bạn bè nhập mã mời, đặt ảnh, theo dõi tiến độ rồi tải ảnh về. Ảnh tự xoá sau 3 ngày. Máy chủ (Cloudflare Worker) do người khác viết, đúng theo hợp đồng `portal/API.md`. Việc của bạn chỉ là trang giao diện.

**Được sửa:** chỉ tạo/sửa đúng một tệp `portal/public/index.html`. Ngoài tệp này KHÔNG được sửa, tạo, di chuyển hay xoá bất cứ thứ gì. Không dùng lệnh xoá. Không git commit/push.

**Đọc trước:** `portal/API.md` (toàn bộ, là nguồn sự thật về endpoint/trường dữ liệu).

## Làm theo
- Một tệp HTML tự chứa (CSS + JS trong tệp), KHÔNG dùng thư viện/CDN/font ngoài. Thẻ `<html lang="vi" spellcheck="false">`, mọi `<input>`/`<textarea>` có `spellcheck="false"`. Toàn bộ chữ hiển thị bằng tiếng Việt có dấu.
- Giao diện tối, gọn, đẹp, dùng tốt trên điện thoại (bố cục 1 cột dưới 720px) và máy tính. Tiêu đề trang: "AnyImageSet Web".
- **Màn đăng nhập** (khi `GET /api/me` trả 401): ô "Mã mời" (type password, có nút hiện/ẩn) + ô "Tên của bạn" (lưu localStorage để lần sau điền sẵn) + nút "Vào". Lỗi hiện dưới form.
- **Màn chính:**
  - Thanh trên: tên người dùng, chấm trạng thái máy tạo ảnh từ `GET /api/status` (xanh "Máy tạo ảnh đang bật" / xám "Máy tạo ảnh đang nghỉ — đơn sẽ được làm khi máy bật", kèm "N đơn đang chờ"), nút "Thoát". Gọi lại /api/status mỗi 15 giây.
  - **Form đặt ảnh**: chọn chế độ bằng 5 nút dạng tab: "Ảnh thường" (`image`), "Nền trong suốt" (`transparent`), "Nền tím FF00FF" (`magenta`), "GIF động" (`gif`), "Tách sprite" (`split`). Theo chế độ, hiện/ẩn trường:
    - `image`/`transparent`/`magenta`: ô "Mô tả ảnh — mỗi dòng một ảnh (có thể viết `Tên: mô tả`)", chọn tỉ lệ (Tự động, 1:1, 16:9, 9:16, 4:3, 3:4, 21:9, 9:21), ô "Phong cách chung (tuỳ chọn)", chọn ảnh "Ảnh mẫu phong cách (tuỳ chọn)". Riêng `magenta` thêm ô tick "Tạo thêm bản đã cắt nền tím thành trong suốt" (`cut=1`, mặc định tick).
    - `gif`: ô mô tả (mỗi dòng một GIF), tỉ lệ, phong cách, và chọn ảnh "Ảnh có sẵn để làm động (tuỳ chọn)" — có ảnh thì đổi nhãn ô mô tả thành "Mô tả chuyển động — mỗi dòng một GIF". Ghi chú nhỏ: "Mỗi GIF mất khoảng 2–3 phút".
    - `split`: chọn ảnh "Ảnh tổng cần tách" (bắt buộc), ô "Danh sách sprite — mỗi dòng một cái", ô tick "Thêm ảnh nền đã bỏ sprite" (`background=1`, mặc định tick). Không có ô mô tả/tỉ lệ.
  - Ảnh chọn được: hiện ảnh xem trước nhỏ + nút bỏ chọn; cho phép dán ảnh bằng Ctrl+V và kéo-thả vào vùng chọn ảnh.
  - Đếm số dòng mô tả hiện "N ảnh"; chặn gửi khi 0 dòng (trừ `split`) hoặc > 30 dòng, hoặc ảnh > 20 MB, báo lý do.
  - Nút "Đặt ảnh" gửi `POST /api/jobs` multipart (FormData) đúng tên trường trong API.md; trong lúc gửi thì khoá nút; thành công thì xoá ô mô tả, cuộn tới danh sách đơn.
  - **Danh sách đơn** (`GET /api/jobs`, tự tải lại mỗi 5 giây khi có đơn `queued`/`running`, nếu không thì 30 giây): mỗi đơn là một thẻ: chế độ, thời gian tạo (giờ địa phương), người đặt (chỉ hiện khi `admin`), trạng thái bằng chữ Việt (Đang chờ / Đang tạo / Xong / Xong một phần / Lỗi / Đã huỷ) có màu, `message`, thanh tiến độ khi `running` (`progress.done/total`), "Tự xoá sau X giờ" tính từ `expires`.
  - Lưới ảnh kết quả trong thẻ: ảnh nhỏ từ `/f/<id>/<thumb>?inline=1` (thumb null thì dùng chính file với `?inline=1` nếu là .gif/.png/.webp/.jpg); ảnh nền trong suốt hiện trên nền ô cờ để thấy độ trong. Bấm ảnh mở lớn (lightbox, ảnh gốc `?inline=1`, phím Esc/bấm nền để đóng, nút trái/phải chuyển ảnh). Mỗi ảnh có nút tải (`/f/<id>/<name>` dạng link download), hiện dung lượng MB.
  - Nút "Tải tất cả (.zip)" khi `zip` khác null. Nút "Huỷ" khi `queued`, "Xoá" khi đã xong (DELETE, hỏi xác nhận bằng hộp thoại tự vẽ trong trang, KHÔNG dùng `confirm()`/`alert()`).
- Mọi chữ lấy từ máy chủ (tên, message, tên tệp) phải chèn bằng `textContent`, không `innerHTML` (chống XSS). Tên tệp trong URL phải `encodeURIComponent`.
- Lỗi mạng/401 giữa chừng: 401 thì về màn đăng nhập; lỗi khác hiện thông báo nhỏ (toast tự vẽ) chứ không làm vỡ trang.
- Không gọi endpoint `/api/agent/*`.

## Xong khi
- `portal/public/index.html` tồn tại, mở được thẳng bằng trình duyệt (dù gọi API lỗi) không lỗi JS khi tải trang.
- Kiểm cú pháp JS: tách phần `<script>` ra rồi `node --check` không lỗi (bạn có thể chạy `node -e` để tách và kiểm, nhưng KHÔNG để lại tệp tạm nào).
- Tìm trong tệp không có `innerHTML =` gán chuỗi chứa dữ liệu máy chủ, không có `alert(`/`confirm(`, không có `http://`/`https://` tới tài nguyên ngoài.

## Nếu không chắc
Tự quyết theo `portal/API.md`. Nếu vẫn không chắc, KHÔNG đoán bừa: ghi câu hỏi vào mục Báo cáo và dừng.

## Báo cáo (agent điền khi xong)
(chưa làm)
