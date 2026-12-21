# Việc 2 — Nâng cấp trang web AnyImageSet: nhóm ảnh theo prompt, tải tất cả, tải Hook.MD, kiểu ảnh mới

**Vì sao:** Trang `portal/public/index.html` đã chạy (xem `docs/antigravity/TASK_1.md` để biết bản đầu). Giờ máy chủ (Worker, do người khác viết) đã đổi theo hợp đồng mới trong `portal/API.md`. Việc của bạn là cập nhật trang cho khớp.

**Được sửa:** chỉ đúng một tệp `portal/public/index.html`. Không sửa/tạo/xoá tệp nào khác. Không dùng lệnh xoá. Không git commit/push.

**Đọc trước:** `portal/API.md` (toàn bộ; nguồn sự thật) và `portal/public/index.html` hiện tại.

## Làm theo
1. **Kiểu ảnh mới (thay 5 tab cũ bằng 6 tab).** Thứ tự và nhãn, kèm dòng chú thích nhỏ dưới tab đang chọn:
   - `draft` "Ảnh nháp" — "Ý tưởng, bản nháp, ảnh không quan trọng. Dùng tài khoản thường."
   - `scene` "Ảnh nền / phong cảnh" — "Ảnh không cần tách nền. Dùng tài khoản VIP, ảnh lớn."
   - `asset` "Asset (nền trong suốt)" — "Nhân vật, vật phẩm, icon cần tách nền. Tự khử watermark, tách nền trong suốt, cắt gọn viền trống."
   - `magenta` "Nền tím FF00FF" — như cũ, giữ ô tick `cut`.
   - `gif` "GIF động" — như cũ.
   - `split` "Tách sprite" — như cũ; ghi chú thêm "Mỗi sprite được cắt gọn viền trống."
   `draft`, `scene`, `asset` dùng cùng bộ trường như `image` cũ (mô tả mỗi dòng một ảnh, tỉ lệ, phong cách, ảnh mẫu). Tab mặc định = `scene`. Nhãn chế độ trên thẻ đơn: thêm 3 kiểu mới; đơn cũ có `mode` = `image` hiện "Ảnh nền / phong cảnh", `transparent` hiện "Asset (nền trong suốt)". Nơi nào đang kiểm tra `transparent` để vẽ nền ô cờ thì coi `asset` và `transparent` và `split` (trừ ảnh nền của split) là nền trong suốt.
2. **Ô "Tên nhóm (tuỳ chọn)"** trên form (≤ 80 ký tự) gửi bằng trường `title`. Thẻ đơn hiện `job.title` làm tiêu đề nếu có.
3. **Kết quả trong thẻ đơn xếp theo prompt (nhóm theo `File.idx`):** thay lưới phẳng bằng danh sách theo thứ tự `idx` tăng dần. Mỗi mục là một hàng: số thứ tự `idx`, dòng prompt gốc (lấy `job.params.prompts[idx-1]`; với `split` lấy `job.params.assets[idx-1]`, và idx = số asset + 1 là "Ảnh nền"; không có thì để trống), rồi các ảnh của idx đó (thường 1; với `magenta` có thêm bản `kind` = `cut` gắn nhãn "Đã cắt nền"). Prompt dài thì cắt gọn 2 dòng, bấm để mở hết. Lightbox, nút tải từng ảnh, ô cờ cho ảnh trong suốt giữ như cũ. Tệp không có `idx` (đơn cũ) thì gom vào một mục "Ảnh" như lưới cũ.
4. **Nút "Tải tất cả":**
   - Nếu `job.zips.length === 1` → link tải thẳng `/f/<id>/<zips[0]>` (chữ "Tải tất cả (.zip)").
   - Ngược lại (nhiều phần hoặc không có) → nút "Tải tất cả (.zip)" tự gói MỘT tệp zip ngay trong trình duyệt: tải lần lượt từng `files[].name` qua `fetch('/f/<id>/<name>')` (credentials mặc định), ghi zip kiểu STORE (không nén; tự viết CRC32 + local header + central directory + end record, UTF-8 flag bit 11 cho tên tệp, không thư viện), gom Blob rồi tải bằng thẻ `<a download>`; tên tệp zip = `<title hoặc "AnyImageSet">.zip` (bỏ ký tự cấm trong tên tệp). Hiện tiến độ "Đang gói 3/12…" trên nút, khoá nút trong lúc chạy, lỗi thì toast. Tên trong zip là đúng `File.name`.
   - Nếu có nhiều phần zip thì thêm hàng link nhỏ "Hoặc tải từng phần: Phần 1, Phần 2…".
5. **Nút "Tải Hook.MD"** trên thanh trên (cạnh nút Thoát), là link `<a href="/api/hook" download="Hook.MD">`. Cạnh nút có chú thích nhỏ (tooltip `title`): "Tệp hướng dẫn để Claude của bạn tự đặt ảnh và tải ảnh về". Trong màn chính thêm một hộp gập nhỏ "Dùng Claude để đặt ảnh tự động" giải thích 3 dòng: tải Hook.MD → đưa cho Claude đọc → Claude tự gửi prompt, ảnh mẫu và tải ảnh về.
6. Giữ nguyên mọi thứ khác (đăng nhập, trạng thái máy, huỷ/xoá, toast, lightbox, polling). Mọi chữ lấy từ máy chủ phải chèn bằng `textContent`; tên tệp trong URL phải `encodeURIComponent`.

## Xong khi
- Tách `<script>` ra `node --check` không lỗi (không để lại tệp tạm).
- Không có `innerHTML =` gán dữ liệu máy chủ, không có `alert(`/`confirm(`, không có tài nguyên `http(s)://` bên ngoài.
- Mở bằng trình duyệt không lỗi JS khi tải trang.

## Nếu không chắc
Tự quyết theo `portal/API.md`. Vẫn không chắc thì ghi câu hỏi vào Báo cáo và dừng, không đoán bừa.

## Báo cáo (agent điền khi xong)
(chưa làm)
