"""Khử watermark ngôi sao Gemini bằng đảo alpha-blend: out = (in - a*255) / (1 - a).

Tự dò thay vì tin vào kích thước ảnh: thử mọi bố cục đã biết (cỡ sao, lề, mẫu alpha), chấm điểm bằng biên
của ảnh so với mẫu, rồi ước lượng độ đậm. Không đủ bằng chứng thì KHÔNG sửa ảnh.
Mẫu alpha 96px: github.com/GargantuaX/gemini-watermark-remover (MIT, gốc từ allenk/GeminiWatermarkTool)."""
import functools
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

# (cỡ sao, lề phải = lề dưới, mẫu)  - "std": sao đậm ~0.5 · "soft": sao nhạt ~0.36
LAYOUTS = (
    (96, 64, "std"), (96, 192, "soft"),                      # ảnh lớn
    (48, 32, "std"), (48, 96, "free"), (48, 96, "soft"), (48, 96, "std"), (48, 89, "std"),
    (36, 96, "soft"), (46, 32, "std"), (42, 82, "free"),     # ảnh nhỏ
)
FILES = {"std": "wm_alpha_96.png", "soft": "wm_alpha_96_soft.png", "free": "star_1376_alpha.png"}
SEARCH = 4            # dò lệch ±px quanh vị trí chuẩn
MIN_SCORE = 1.9       # tối đa 4; đo thật: vùng không có sao ≤ 1.73, ảnh có sao phần lớn ≥ 2.1
# Khoảng độ đậm cho phép theo mẫu: đỉnh alpha thật đo được chỉ quanh 0.30 / 0.36 / 0.50, để rộng hơn là nền tối chi tiết kéo
# độ đậm lên và để lại bóng sao đen.
GAIN_RANGE = {"std": (0.57, 1.12), "soft": (0.8, 1.15), "free": (0.88, 1.1)}
_PAD = 3
MAX_CORNER = max(s + m for s, m, _ in LAYOUTS) + SEARCH + _PAD + 8


def _templates(tool_dir: Path):
    out = {}
    for kind, name in FILES.items():
        out[kind] = Image.open(tool_dir / name).convert("RGB")
    return out


def _alpha(tpl: Image.Image, size: int) -> np.ndarray:
    if tpl.width != size:
        tpl = tpl.resize((size, size), Image.BOX)
    a = np.asarray(tpl, dtype=np.float32).max(axis=2) / 255.0
    a[a < 0.012] = 0                                          # nền mẫu không đen tuyệt đối
    return a


def _windows(x: np.ndarray, k: int) -> np.ndarray:
    return sliding_window_view(np.pad(x, k // 2, mode="edge"), (k, k))


def _sobel(x: np.ndarray):
    w = _windows(x, 3)
    smooth = np.array([1.0, 2.0, 1.0], dtype=np.float32)
    return (w[..., :, 2] - w[..., :, 0]) @ smooth, (w[..., 2, :] - w[..., 0, :]) @ smooth


def _grad(x: np.ndarray) -> np.ndarray:
    """Độ lớn biên (Sobel)."""
    return np.hypot(*_sobel(x))


def _dilate(mask: np.ndarray) -> np.ndarray:
    w = _windows(mask, 3)
    return w[..., 1, :].any(axis=-1) | w[..., :, 1].any(axis=-1)      # hình chữ thập


def _median5(img: np.ndarray) -> np.ndarray:
    return np.stack([np.median(_windows(img[..., c], 5), axis=(-1, -2)) for c in range(img.shape[2])], axis=2)


@functools.lru_cache(maxsize=4)
def _compiled_layouts(tool_dir_str: str) -> tuple:
    """Đọc và tiền xử lý toàn bộ template/gradient một lần cho mỗi thư mục tool."""
    tpls = _templates(Path(tool_dir_str))
    compiled = []
    for size, margin, kind in LAYOUTS:
        alpha = _alpha(tpls[kind], size)
        ax, ay = _sobel(np.pad(alpha, _PAD))
        tg = np.hypot(ax, ay)
        edge = _dilate(tg > tg.max() * 0.15)
        tx, ty, tm = ax[edge], ay[edge], tg[edge]
        tc = tm - tm.mean()
        compiled.append({
            "size": size, "margin": margin, "kind": kind, "alpha": alpha,
            "edge": edge, "tx": tx, "ty": ty, "tm": tm,
            "strong": tm > tm.max() * 0.3,
            "tc": tc, "tm_sq": float((tm * tm).sum()), "tc_sq": float((tc * tc).sum()),
            "n": size + 2 * _PAD,
        })
    return tuple(compiled)


def detect(gray: np.ndarray, tool_dir: Path):
    """Ứng viên tốt nhất {score, x, y, size, margin, kind, alpha} hoặc None.

    Điểm = tổng 4 dấu hiệu trên dải viền sao (mỗi cái ≤ 1): tương quan độ lớn biên, tương quan CÓ HƯỚNG của gradient
    (sao trắng làm sáng nên hướng phải trùng mẫu), trung vị cos góc lệch, và tỉ lệ pixel cùng hướng trừ ngược hướng."""
    h, w = gray.shape
    layouts = _compiled_layouts(str(Path(tool_dir).resolve()))
    best = None
    for lt in layouts:
        size, margin, kind = lt["size"], lt["margin"], lt["kind"]
        x0, y0 = w - margin - size, h - margin - size
        if x0 < SEARCH + _PAD or y0 < SEARCH + _PAD:
            continue
        n = lt["n"]
        span = n + 2 * SEARCH
        region = gray[y0 - SEARCH - _PAD:y0 - SEARCH - _PAD + span, x0 - SEARCH - _PAD:x0 - SEARCH - _PAD + span]
        region = np.pad(region, ((0, span - region.shape[0]), (0, span - region.shape[1])), mode="edge")
        gx, gy = _sobel(region)
        edge = lt["edge"]
        tx, ty, tm = lt["tx"], lt["ty"], lt["tm"]
        gx = sliding_window_view(gx, (n, n))[..., edge]
        gy = sliding_window_view(gy, (n, n))[..., edge]
        mag = np.sqrt(gx * gx + gy * gy)
        dot = gx * tx + gy * ty
        mc = mag - mag.mean(-1, keepdims=True)
        shape = (mc @ lt["tc"]) / np.sqrt((mc * mc).sum(-1) * lt["tc_sq"] + 1e-9)
        signed = dot.sum(-1) / np.sqrt((mag * mag).sum(-1) * lt["tm_sq"] + 1e-9)
        cos = (dot / (mag * tm + 1e-6))[..., lt["strong"]]
        score = shape + signed + np.median(cos, axis=-1) + (cos > 0.7).mean(-1) - (cos < -0.7).mean(-1)
        dy, dx = np.unravel_index(int(score.argmax()), score.shape)
        if best is None or score[dy, dx] > best["score"]:
            best = {"score": float(score[dy, dx]), "x": x0 + int(dx) - SEARCH, "y": y0 + int(dy) - SEARCH,
                    "size": size, "margin": margin, "kind": kind, "alpha": lt["alpha"]}
    return best


def _restore(roi: np.ndarray, alpha: np.ndarray, gain: float) -> np.ndarray:
    a = np.clip(alpha * gain, 0, 0.99)[..., None]
    return (roi - a * 255.0) / (1.0 - a)


def _restore_gray(roi_gray: np.ndarray, alpha: np.ndarray, gain: float) -> np.ndarray:
    a = np.clip(alpha * gain, 0, 0.99)
    return (roi_gray - a * 255.0) / (1.0 - a)


def _best_gain(rgb: np.ndarray, hit: dict) -> float:
    """Độ đậm sao cho dọc viền không còn bước sáng/tối theo hình sao: trung vị của (gradient ảnh đã khử · gradient mẫu)
    gần 0 nhất. Dùng trung vị CÓ DẤU nên chi tiết nền (hướng ngẫu nhiên) không kéo độ đậm lên quá tay."""
    x, y, s, alpha = hit["x"], hit["y"], hit["size"], hit["alpha"]
    roi = rgb[y - _PAD:y + s + _PAD, x - _PAD:x + s + _PAD].astype(np.float32)
    roi_gray = roi.mean(axis=2)
    al = np.pad(alpha, _PAD)[:roi.shape[0], :roi.shape[1]]
    tx, ty = _sobel(al)
    tm = np.hypot(tx, ty)
    edge = tm > tm.max() * 0.3
    tx_e, ty_e, tm_sq_e = tx[edge], ty[edge], tm[edge] ** 2
    lo, hi = GAIN_RANGE[hit["kind"]]
    if s <= 48:      # sao nhỏ có cả loại nhạt (~0.30) lẫn đậm (~0.50) cùng hình, cùng chỗ: dò đỉnh alpha trong cả dải
        peak = float(alpha.max())
        lo, hi = 0.28 / peak, 0.53 / peak

    def eval_gain(g: float) -> float:
        gx, gy = _sobel(_restore_gray(roi_gray, al, g))
        step = (gx[edge] * tx_e + gy[edge] * ty_e) / tm_sq_e
        return abs(float(np.median(step)))

    coarse = np.arange(lo, hi + 1e-6, 0.04)
    g0 = float(coarse[int(np.argmin([eval_gain(float(g)) for g in coarse]))])
    f_lo, f_hi = max(lo, g0 - 0.04), min(hi, g0 + 0.04)
    fine = np.arange(f_lo, f_hi + 1e-6, 0.01)
    return float(fine[int(np.argmin([eval_gain(float(g)) for g in fine]))])


def _clean(rgb: np.ndarray, hit: dict):
    """Đảo alpha vùng sao của mảng (h, w, kênh). Trả (khối đã khử, độ đậm)."""
    gain = _best_gain(rgb, hit)
    x, y, s = hit["x"], hit["y"], hit["size"]
    out = np.clip(_restore(rgb[y:y + s, x:x + s], hit["alpha"], gain), 0, 255)
    # Viền sao còn sót do nén/thu phóng: làm mượt NHẸ đúng dải viền, chỉ ở pixel lệch ít khỏi trung vị lân cận.
    tg = _grad(hit["alpha"])
    band = _dilate(tg > tg.max() * 0.2)
    med = _median5(out)
    fix = band & (np.abs(out - med).max(axis=2) < 24)
    out[fix] = med[fix]
    return out, gain


def remove(src: Path, dst: Path = None, tool_dir: Path = None):
    """Khử sao trong ảnh tĩnh PNG/JPG/WebP, tự phân loại:
      • "opaque"      ảnh đục, hoặc dấu đóng vào màu trước khi tách nền → chỉ sửa kênh màu
      • "transparent" dấu nằm ĐÈ lên nền trong suốt (thấy cả trong kênh alpha) → sửa màu và alpha
    Trả thông tin đã khử, hoặc None (không thấy sao, không ghi gì)."""
    src = Path(src)
    tool_dir = Path(tool_dir) if tool_dir else Path(__file__).resolve().parent / "tools"
    im = Image.open(src)
    if getattr(im, "is_animated", False):
        return None
    im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
    arr = np.array(im)
    h, w = arr.shape[:2]
    cy = max(0, h - MAX_CORNER)
    cx = max(0, w - MAX_CORNER)
    corner = arr[cy:h, cx:w]
    rgb = corner[..., :3].astype(np.float32)
    kind, hit = "opaque", detect(rgb.mean(axis=2), tool_dir)
    if im.mode == "RGBA" and corner[..., 3].min() < 255:
        # Đè "over" lên ảnh có alpha: màu nhân sẵn alpha và chính kênh alpha đều theo công thức out = a*255 + (1-a)*gốc.
        al = corner[..., 3].astype(np.float32)
        pre = rgb * al[..., None] / 255.0
        for plane in (pre.mean(axis=2), al):
            other = detect(plane, tool_dir)
            if other and (hit is None or other["score"] > hit["score"] + 0.05):
                kind, hit = "transparent", other
    if hit is None or hit["score"] < MIN_SCORE:
        return None
    lx, ly, s = hit["x"], hit["y"], hit["size"]
    if kind == "opaque":
        out, gain = _clean(rgb, hit)
        arr[cy + ly:cy + ly + s, cx + lx:cx + lx + s, :3] = np.round(out).astype(np.uint8)
    else:
        out, gain = _clean(np.dstack([pre, al]), hit)
        a_new = out[..., 3:4]
        colour = np.clip(out[..., :3] * 255.0 / np.maximum(a_new, 1.0), 0, 255)
        colour[a_new[..., 0] < 1.0] = 0
        touched = hit["alpha"] > 0
        block = arr[cy + ly:cy + ly + s, cx + lx:cx + lx + s]
        block[touched] = np.round(np.dstack([colour, a_new])).astype(np.uint8)[touched]
    Image.fromarray(arr, im.mode).save(dst or src)
    return {"type": kind, "score": round(hit["score"], 3), "gain": round(gain, 2), "x": cx + lx, "y": cy + ly,
            "size": s, "margin": hit["margin"], "layout": hit["kind"]}
