"""Cắt nền magenta (#FF00FF) thành trong suốt, tách phần magenta trộn ở mép (unmix) để không còn viền hồng.
Không đổi kích thước ảnh; luôn ghi ra tệp MỚI."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

MAGENTA = np.array([255.0, 0.0, 255.0])


def cut(src: Path, dst: Path) -> int:
    """Ghi PNG RGBA vào dst. Trả về số điểm còn ánh hồng (min(R,B)-G>20 ở alpha>20); 0 = sạch."""
    rgb = np.asarray(Image.open(src).convert("RGB"), dtype=np.float32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    f = np.clip((np.minimum(r, b) - g - 8.0) / 200.0, 0.0, 1.0)
    f[f > 0.85] = 1.0
    keep = np.maximum(1.0 - f, 1e-3)[..., None]
    col = np.clip((rgb - f[..., None] * MAGENTA) / keep, 0, 255)
    alpha = (1.0 - f) * 255.0
    # Dải 6px quanh nền: kéo R,B xuống G nếu còn dư (vết hồng mỏng còn sót ở mép).
    bg = Image.fromarray(((f >= 1.0) * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(13))
    band = (np.asarray(bg) > 0) & (f < 1.0)
    cr, cg, cb = col[..., 0], col[..., 1], col[..., 2]
    excess = np.minimum(cr, cb) - cg
    fix = band & (excess > 0)
    cr[fix] -= excess[fix]
    cb[fix] -= excess[fix]
    out = np.dstack([col, alpha]).round().clip(0, 255).astype(np.uint8)
    Image.fromarray(out, "RGBA").save(dst)
    o = out.astype(np.int16)
    return int(((np.minimum(o[..., 0], o[..., 2]) - o[..., 1] > 20) & (o[..., 3] > 20)).sum())
