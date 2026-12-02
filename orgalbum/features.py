"""이미지 한 장에서 비교용 특징값을 뽑아내는 모듈.

- sha256: 파일 바이트 해시 (완전 동일 파일 판별)
- phash / dhash: 64비트 지각 해시 (유사 이미지 판별)
- color: 4x4 RGB 축소본 (색감 비교, 흑백 구조만 같은 오탐 방지)
- sharp: 라플라시안 분산 (선명도, 베스트 컷 선택용)
- taken: EXIF 촬영 시각 (epoch, 로컬 시간 기준)
"""

from __future__ import annotations

import hashlib
import io
import os
from datetime import datetime
from typing import Optional

import numpy as np
from PIL import Image, ImageOps

FEATURE_VERSION = 3
ANALYSIS_EDGE = 1024  # 선명도 계산 시 긴 변을 이 크기로 맞춘다

Image.MAX_IMAGE_PIXELS = 400_000_000

_HEIF_READY = False


def ensure_heif() -> None:
    """HEIC/HEIF(아이폰 사진) 및 AVIF 디코더 등록."""
    global _HEIF_READY
    if _HEIF_READY:
        return
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        if hasattr(pillow_heif, "register_avif_opener"):
            try:
                pillow_heif.register_avif_opener()
            except Exception:
                pass
    except ImportError:
        pass
    _HEIF_READY = True


def _dct_matrix(n: int) -> np.ndarray:
    k = np.arange(n)[:, None]
    i = np.arange(n)[None, :]
    m = np.cos(np.pi * (2 * i + 1) * k / (2 * n))
    m[0, :] *= 1 / np.sqrt(2)
    return m * np.sqrt(2 / n)


_D32 = _dct_matrix(32)


def _bits_to_int(bits: np.ndarray) -> int:
    return int.from_bytes(np.packbits(bits.astype(np.uint8).ravel()).tobytes(), "big")


def phash(gray: Image.Image) -> int:
    a = np.asarray(gray.resize((32, 32), Image.LANCZOS), dtype=np.float64)
    d = _D32 @ a @ _D32.T
    low = d[:8, :8]
    med = np.median(low.ravel()[1:])  # DC 성분 제외한 중앙값
    return _bits_to_int(low > med)


def dhash(gray: Image.Image) -> int:
    a = np.asarray(gray.resize((9, 8), Image.LANCZOS), dtype=np.int16)
    return _bits_to_int(a[:, 1:] > a[:, :-1])


def _resize_long(gray: Image.Image, edge: int) -> Image.Image:
    w, h = gray.size
    scale = edge / max(w, h)
    if abs(scale - 1) > 1e-3:
        gray = gray.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BILINEAR)
    return gray


def _laplacian(g: np.ndarray) -> np.ndarray:
    return g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:] - 4.0 * g[1:-1, 1:-1]


def sharpness(gray: Image.Image) -> float:
    g = np.asarray(_resize_long(gray, ANALYSIS_EDGE), dtype=np.float32)
    if g.shape[0] < 3 or g.shape[1] < 3:
        return 0.0
    return float(_laplacian(g).var())


def quality_stats(gray: Image.Image) -> dict:
    """선명도/초점/노출 지표.
    - focus: 8x8 타일 중 가장 선명한 상위 25% 타일의 라플라시안 분산 평균
      (배경 흐림(보케)이 있어도 피사체가 선명하면 높게 나온다)
    - tile_max: 가장 선명한 타일 값 (이것조차 낮으면 사진 전체가 흔들림/초점 없음)
    - exposure: 0~1, 검게 뭉개지거나 하얗게 날아간 영역이 많을수록 낮음
    """
    g = np.asarray(_resize_long(gray, ANALYSIS_EDGE), dtype=np.float32)
    out = {"sharp": 0.0, "focus": 0.0, "tile_max": 0.0}
    if g.shape[0] >= 16 and g.shape[1] >= 16:
        lap = _laplacian(g)
        out["sharp"] = float(lap.var())
        h, w = lap.shape
        ty, tx = h // 8, w // 8
        tiles = lap[: ty * 8, : tx * 8].reshape(8, ty, 8, tx).swapaxes(1, 2).reshape(64, -1)
        tv = np.sort(tiles.var(axis=1))[::-1]
        out["focus"] = float(tv[:16].mean())
        out["tile_max"] = float(tv[0])
    mean = float(g.mean())
    dark = float((g < 16).mean())
    bright = float((g > 240).mean())
    out.update(
        luma=round(mean, 2),
        luma_std=round(float(g.std()), 2),
        p1=float(np.percentile(g, 1)),
        p99=float(np.percentile(g, 99)),
        exposure=round(max(0.0, 1.0 - 1.5 * (max(0.0, dark - 0.05) + max(0.0, bright - 0.05))), 3),
    )
    for k in ("sharp", "focus", "tile_max"):
        out[k] = round(out[k], 3)
    return out


def _parse_exif_dt(value) -> Optional[float]:
    if not value:
        return None
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    s = str(value).strip().replace("\x00", "")
    for fmt, n in (("%Y:%m:%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19), ("%Y:%m:%d %H:%M", 16)):
        try:
            dt = datetime.strptime(s[:n], fmt)
            if dt.year < 1980:
                return None
            return dt.timestamp()
        except (ValueError, OverflowError, OSError):
            continue
    return None


def exif_taken(im: Image.Image) -> Optional[float]:
    try:
        exif = im.getexif()
    except Exception:
        return None
    try:
        sub = exif.get_ifd(0x8769)
    except Exception:
        sub = {}
    for tag in (36867, 36868):  # DateTimeOriginal, DateTimeDigitized
        t = _parse_exif_dt(sub.get(tag))
        if t is not None:
            return t
    return _parse_exif_dt(exif.get(306))  # DateTime


def open_image(data: bytes) -> Image.Image:
    ensure_heif()
    return Image.open(io.BytesIO(data))


def to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        return bg
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):
        a = np.asarray(im, dtype=np.float64)
        mx = a.max() or 1
        return Image.fromarray((a / mx * 255).astype(np.uint8)).convert("RGB")
    return im.convert("RGB")


def analyze_bytes(data: bytes, decode: bool = True) -> dict:
    """파일 내용(bytes)으로 특징값 dict 를 만든다."""
    out: dict = {"sha256": hashlib.sha256(data).hexdigest()}
    if not decode:
        return out
    im = open_image(data)
    w, h = im.size
    taken = exif_taken(im)
    orientation = 1
    try:
        orientation = int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        pass
    if orientation in (5, 6, 7, 8):
        w, h = h, w
    try:
        im.draft("RGB", (ANALYSIS_EDGE, ANALYSIS_EDGE))
    except Exception:
        pass
    im = ImageOps.exif_transpose(im)
    im = to_rgb(im)
    if max(im.size) > 2 * ANALYSIS_EDGE:
        im.thumbnail((2 * ANALYSIS_EDGE, 2 * ANALYSIS_EDGE), Image.BILINEAR)
    gray = im.convert("L")
    color = np.asarray(im.resize((4, 4), Image.BOX), dtype=np.uint8).ravel()
    out.update(
        width=int(w),
        height=int(h),
        phash=format(phash(gray), "016x"),
        dhash=format(dhash(gray), "016x"),
        color=color.tobytes().hex(),
        taken=taken,
    )
    out.update(quality_stats(gray))
    return out


def analyze_path(path: str, decode: bool = True) -> dict:
    """워커 프로세스에서 호출. 실패해도 예외 대신 error 필드를 돌려준다."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return {"error": f"read: {e}"}
    try:
        return analyze_bytes(data, decode=decode)
    except Exception as e:  # 손상/미지원 포맷: 완전 중복 판별만 가능
        return {"sha256": hashlib.sha256(data).hexdigest(), "error": f"decode: {type(e).__name__}: {e}"}


def make_thumbnail(src: str, dst: str, edge: int = 240) -> bool:
    try:
        ensure_heif()
        with Image.open(src) as im:
            try:
                im.draft("RGB", (edge * 2, edge * 2))
            except Exception:
                pass
            im = ImageOps.exif_transpose(im)
            im = to_rgb(im)
            im.thumbnail((edge, edge), Image.LANCZOS)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            im.save(dst, "JPEG", quality=80)
        return True
    except Exception:
        return False
