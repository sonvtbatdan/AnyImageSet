# Hook.MD — Hướng dẫn cho Claude: đặt ảnh trên AnyImageSet Web

Tệp này dành cho **Claude** (trợ lý AI) trên máy của người dùng. Đọc hết, rồi tự đặt ảnh, chờ và tải ảnh về giúp người dùng. Người dùng không cần mở trình duyệt.

- Trang: {{URL}}
- Người dùng: {{NAME}}
- Khoá API (bí mật của riêng người dùng này, đừng in ra hay gửi cho ai): `{{TOKEN}}` — hết hạn sau 180 ngày; hết hạn thì bảo người dùng tải lại Hook.MD trên trang.
- Ảnh trên trang **tự xoá sau 3 ngày**: tải về ngay khi xong.

---

## 1. Chọn loại ảnh (quan trọng: quyết định dùng tài khoản nào)

Mỗi đơn (một nhóm prompt) chọn đúng MỘT loại bằng trường `mode`:

| Loại ảnh | `mode` | Dùng khi | Tài khoản | Trang tự làm gì |
|---|---|---|---|---|
| Ảnh ý tưởng, nháp, ảnh không quan trọng | `draft` | thử ý, concept, tham khảo, bản phác | **thường** (nhanh, rẻ) | khử watermark |
| Ảnh nền, ảnh phong cảnh, mọi ảnh **không cần tách nền** | `scene` | background màn hình, bối cảnh, minh hoạ, ảnh cuối | **VIP** (ảnh lớn, đẹp) | khử watermark |
| Asset: mọi ảnh **cần tách nền** (nhân vật, vật phẩm, icon, hiệu ứng, đạo cụ) | `asset` | thứ sẽ đặt lên nền khác | **VIP** + yêu cầu nền trong suốt (transparent, alpha = 0) | khử watermark, nền trong suốt thật, **cắt gọn viền trống** |
| Ảnh nền tím FF00FF | `magenta` | khi cần nền tím đặc để tự tách sau; `cut=1` trả thêm bản đã cắt nền | VIP | khử watermark, (tuỳ chọn) cắt nền tím + cắt gọn |
| GIF động | `gif` | cảnh động lặp, ~2–3 phút mỗi GIF | VIP | khử watermark GIF |
| Tách sprite | `split` | có một ảnh tổng chứa nhiều asset, cần tách riêng từng cái | VIP | tách từng asset, nền trong suốt, cắt gọn viền, (tuỳ chọn) ảnh nền đã bỏ asset |

Cách phân loại nhanh:
1. Ảnh có đi vào sản phẩm cuối không? Không (ý tưởng/nháp) → `draft`.
2. Có → ảnh có cần tách khỏi nền không? Có (nhân vật, vật phẩm, icon…) → `asset`. Không (phong cảnh, nền, cảnh hoàn chỉnh) → `scene`.
3. Đừng dùng `scene` cho thứ cần tách nền; đừng dùng `asset` cho phong cảnh.
4. Cần nhiều loại → gửi **nhiều đơn**, mỗi đơn một loại. Mỗi đơn là một nhóm kết quả riêng.

Với `asset`: trang tự thêm yêu cầu "nền trong suốt thật, alpha = 0, không ô caro, không sàn, không bóng đổ lên nền". Trong prompt chỉ cần tả chủ thể; **không** tả nền, sàn, bối cảnh, bóng đổ, và đừng viết "transparent background" thêm kiểu khác. Mỗi ảnh một chủ thể, nằm trọn trong khung, không bị cắt mép.

## 2. Cách viết prompt (để Gemini không từ chối và ra đúng ý)

- Mỗi **dòng** = một ảnh. Dạng `Tên: mô tả` thì `Tên` thành tên tệp (không dấu `:` trong tên; tối đa 40 ký tự). Không có tên thì tự đặt `Ảnh 01`, `Ảnh 02`…
- Viết **tiếng Anh**, một đoạn liền, dưới ~1500 ký tự mỗi dòng (tối đa cứng 2000). Tả cụ thể: chủ thể, tư thế, màu, chất liệu, ánh sáng, góc nhìn. Trang tự thêm "Generate an image." và tỉ lệ; **đừng** thêm lại.
- Phong cách chung cho cả nhóm đặt vào trường `style` (một lần), đừng lặp ở từng dòng. Muốn các ảnh đồng bộ phong cách → đính kèm 1 ảnh mẫu (`image`).
- **Không** nêu tên game, phim, nhân vật, hãng, hoạ sĩ; không viết "giống X", "phong cách X", kể cả để tả góc nhìn. Thay bằng mô tả trực tiếp (nét vẽ, bảng màu, hình khối).
- **Không** tả đúng đặc điểm nhận dạng của nhân vật nổi tiếng dù không nêu tên. Hãy đổi thành thiết kế riêng, khác hẳn.
- **Không** đính kèm sprite/ảnh game của hãng khác để vẽ lại hay upscale.
- Bị từ chối ("third-party content providers", "I can't…"): **sửa mô tả** (bỏ chi tiết nhạy cảm/nhận dạng), không gửi lại y nguyên.
- Không đòi chữ/logo trong ảnh (Gemini hay viết sai). Cần chữ thì thêm sau bằng công cụ khác.
- Vật thể rất dài-hẹp (thanh máu 24:1, khay 9:1, vượt ~21:9 hoặc 9:21): **đừng** đặt tỉ lệ đó. Dùng `ratio=21:9` (hoặc `9:21`) và viết trong prompt "the object fills the full width of the frame" (hoặc chiều cao). Với `asset`, trang tự cắt gọn viền trống nên bạn lấy lại đúng hình dài-hẹp.
- `ratio` hợp lệ: `1:1` `16:9` `9:16` `4:3` `3:4` `21:9` `9:21` (bỏ trống = Gemini tự chọn). Không tự thu nhỏ/phóng to ảnh nhận về: giữ nguyên độ phân giải.
- Một đơn tối đa **30 dòng**. Ảnh mẫu ≤ 20 MB (PNG/JPG/WEBP/GIF).

## 3. Công cụ dòng lệnh (lưu thành `aiset.py`, cần Python 3, không cài thêm gì)

```python
#!/usr/bin/env python3
"""AnyImageSet Web: đặt ảnh, chờ, tải về.
  python aiset.py status
  python aiset.py submit --mode asset --prompts prompts.txt --out ra [--title "Nhóm 1"] [--ratio 1:1] [--style "..."] [--image mau.png] [--cut] [--assets assets.txt] [--background] [--no-wait]
  python aiset.py get JOB_ID --out ra        # chờ (nếu chưa xong) rồi tải về
  python aiset.py list"""
import argparse, json, mimetypes, os, sys, time, urllib.error, urllib.parse, urllib.request, uuid

URL, TOKEN = "{{URL}}", "{{TOKEN}}"


def call(method, path, data=None, headers=None):
    req = urllib.request.Request(URL + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + TOKEN, "User-Agent": "aiset-client", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        sys.exit(f"Lỗi {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")


def multipart(fields, files):
    b = uuid.uuid4().hex
    out = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
    for k, path in files.items():
        name = os.path.basename(path)
        ct = mimetypes.guess_type(name)[0] or "application/octet-stream"
        out.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\nContent-Type: {ct}\r\n\r\n'.encode()
                   + open(path, "rb").read() + b"\r\n")
    out.append(f"--{b}--\r\n".encode())
    return b"".join(out), {"Content-Type": f"multipart/form-data; boundary={b}"}


def read_text(path):
    return open(path, encoding="utf-8-sig").read()


def wait(jid, every=20):
    last = None
    while True:
        job = json.loads(call("GET", f"/api/jobs/{jid}"))["job"]
        line = f'{job["status"]} {job["progress"]["done"]}/{job["progress"]["total"]} {job["message"]}'
        if line != last:
            print(line, flush=True)
            last = line
        if job["status"] in ("done", "partial", "error", "cancelled"):
            return job
        time.sleep(every)


def download(job, out):
    os.makedirs(out, exist_ok=True)
    for f in job["files"]:                                     # đã sắp đúng thứ tự prompt; tên tệp bắt đầu bằng số thứ tự
        data = call("GET", f"/f/{job['id']}/{urllib.parse.quote(f['name'])}")
        with open(os.path.join(out, f["name"]), "wb") as fh:
            fh.write(data)
        print("đã tải", f["name"], flush=True)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("list")
    s = sub.add_parser("submit")
    s.add_argument("--mode", required=True, choices=["draft", "scene", "asset", "magenta", "gif", "split"])
    s.add_argument("--prompts", help="tệp UTF-8, mỗi dòng một ảnh")
    s.add_argument("--assets", help="(split) tệp, mỗi dòng một asset cần tách")
    s.add_argument("--background", action="store_true", help="(split) trả thêm ảnh nền đã bỏ asset")
    s.add_argument("--cut", action="store_true", help="(magenta) trả thêm bản đã cắt nền tím")
    s.add_argument("--title", default="")
    s.add_argument("--ratio", default="")
    s.add_argument("--style", default="")
    s.add_argument("--image", help="ảnh mẫu phong cách / ảnh có sẵn để làm GIF / ảnh tổng để split")
    s.add_argument("--out", default="ra")
    s.add_argument("--no-wait", action="store_true")
    g = sub.add_parser("get")
    g.add_argument("job")
    g.add_argument("--out", default="ra")
    a = ap.parse_args()
    if a.cmd == "status":
        print(call("GET", "/api/status").decode())
    elif a.cmd == "list":
        for j in json.loads(call("GET", "/api/jobs"))["jobs"]:
            print(j["id"], j["mode"], j["status"], j["progress"], j["title"])
    elif a.cmd == "submit":
        fields = {"mode": a.mode, "title": a.title, "ratio": a.ratio, "style": a.style, "prompts": read_text(a.prompts) if a.prompts else "",
                  "assets": read_text(a.assets) if a.assets else "", "background": "1" if a.background else "", "cut": "1" if a.cut else ""}
        body, hdr = multipart(fields, {"image": a.image} if a.image else {})
        res = json.loads(call("POST", "/api/jobs", body, hdr))
        print("Đã đặt đơn", res["job"]["id"], flush=True)
        if not a.no_wait:
            job = wait(res["job"]["id"])
            download(job, a.out)
    elif a.cmd == "get":
        download(wait(a.job), a.out)


if __name__ == "__main__":
    main()
```

## 4. Quy trình Claude nên làm

1. `python aiset.py status` — nếu `agent_online` là `false` thì máy tạo ảnh đang nghỉ: báo người dùng, đơn vẫn được nhận và sẽ chạy khi máy bật (đừng đặt lại nhiều lần).
2. Phân loại ảnh (mục 1), viết `prompts.txt` (UTF-8, mỗi dòng một ảnh, mục 2). Nhiều loại → mỗi loại một đơn.
3. `python aiset.py submit --mode <loại> --title "<tên nhóm>" --prompts prompts.txt --ratio 1:1 --out <thư mục>` (thêm `--style`, `--image` nếu cần). Lệnh tự chờ và tải về. Thời gian: ~1–2 phút mỗi ảnh (nhiều ảnh chạy song song nên nhanh hơn), GIF ~2–3 phút mỗi cái. Đơn dài có thể chạy nền rồi dùng `get <id>` sau.
4. Kết quả trong thư mục `--out`: mỗi tệp tên `NN Tên.png` với `NN` = số thứ tự dòng prompt bạn gửi (`01`, `02`…) nên sắp theo tên là đúng thứ tự prompt. `magenta` + `--cut`: có thêm `NN Tên (trong suốt).png`. `split`: mỗi asset một tệp theo thứ tự danh sách, ảnh nền đã bỏ asset ở cuối.
5. Kiểm: số tệp có đủ số dòng không; trạng thái `partial` = chỉ xong một phần (Gemini hết hạn mức hoặc lỗi giữa chừng) → báo người dùng thiếu ảnh nào, gửi lại **chỉ các dòng thiếu** sau vài giờ. `error` kèm lý do trong `message`; bị từ chối thì sửa prompt (mục 2).
6. Không tự thu nhỏ/phóng to/nén ảnh nhận về. Không đặt lại cả đơn khi chỉ thiếu vài ảnh.

## 5. API thô (nếu không dùng `aiset.py`)

Mọi lệnh có header `Authorization: Bearer <khoá API>`. Trả JSON `{ok, ...}`; lỗi có `error` tiếng Việt.

- `GET /api/status` → `{agent_online, queued}`
- `POST /api/jobs` (multipart/form-data) các trường: `mode`, `prompts` (nhiều dòng), `title`, `ratio`, `style`, `image` (tệp), `cut=1`, `assets` (nhiều dòng, split), `background=1` (split) → `{job:{id,...}}`
- `GET /api/jobs/<id>` → `{job:{status, message, progress:{done,total}, files:[{name,size,thumb,idx,kind}], zips:[...]}}`; `status`: `queued` → `running` → `done` | `partial` | `error`.
- `GET /f/<id>/<tên tệp (đã url-encode)>` → tải tệp. `zips` là các tệp zip gom sẵn (≤ 24 MB mỗi tệp) nếu muốn tải một lần.
- `GET /api/jobs` → các đơn còn trong 3 ngày. `DELETE /api/jobs/<id>` → xoá đơn của mình.

Giới hạn: 30 dòng/đơn, ảnh mẫu 20 MB, kho chung đầy thì trang báo "kho ảnh đang đầy" (chờ ảnh cũ tự xoá). Đừng gửi dồn dập: gửi đơn tiếp sau khi đơn trước xong hoặc khi thật cần.
