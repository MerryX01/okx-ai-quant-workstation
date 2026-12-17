"""生成 Tauri 应用图标（纯标准库，无 Pillow 依赖）。

产物：apps/desktop/src-tauri/icons/{32x32.png,128x128.png,128x128@2x.png,icon.ico}
图案：深色圆角底板 + 橙色/绿色 K 线柱（品牌主色与前端 CSS 一致）。
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "apps" / "desktop" / "src-tauri" / "icons"

BG_TOP = (20, 25, 38)
BG_BOTTOM = (12, 15, 23)
ORANGE = (247, 147, 26)
GREEN = (22, 199, 132)
BORDER = (61, 125, 255)


def _rounded_rect_alpha(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float) -> float:
    """返回点 (x,y) 在圆角矩形内的覆盖率（0~1，简单抗锯齿）。"""
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    d = math.hypot(x - cx, y - cy)
    if x0 <= x <= x1 and y0 <= y <= y1:
        if cx == x or cy == y:
            return 1.0
    return max(0.0, min(1.0, 1.0 - (d - r) + 0.5))


def _candle(x: float, y: float, cx: float, body_top: float, body_bot: float, half_w: float, wick_top: float, wick_bot: float, wick_w: float = 0.0) -> bool:
    if body_top <= y <= body_bot and abs(x - cx) <= half_w:
        return True
    if wick_top <= y <= wick_bot and abs(x - cx) <= (wick_w or half_w * 0.18):
        return True
    return False


def render(size: int) -> bytes:
    """生成 size×size 的 RGBA 像素。"""
    s = float(size)
    pixels = bytearray()
    pad = s * 0.06
    radius = s * 0.22
    candles = [
        # (中心x, 实体顶, 实体底, 半宽, 影线顶, 影线底, 颜色)
        (0.30, 0.56, 0.74, 0.070, 0.48, 0.80, GREEN),
        (0.50, 0.34, 0.62, 0.075, 0.24, 0.70, ORANGE),
        (0.70, 0.22, 0.46, 0.070, 0.14, 0.54, ORANGE),
    ]
    for py in range(size):
        for px in range(size):
            x = px + 0.5
            y = py + 0.5
            a = _rounded_rect_alpha(x, y, pad, pad, s - pad, s - pad, radius)
            if a <= 0.0:
                pixels += bytes((0, 0, 0, 0))
                continue
            # 背景垂直渐变
            t = py / max(1, size - 1)
            r = BG_TOP[0] + (BG_BOTTOM[0] - BG_TOP[0]) * t
            g = BG_TOP[1] + (BG_BOTTOM[1] - BG_TOP[1]) * t
            b = BG_TOP[2] + (BG_BOTTOM[2] - BG_TOP[2]) * t
            # 顶部细高光边
            if pad <= y <= pad + max(1.0, s * 0.012):
                r, g, b = BORDER
            # K 线柱
            for cx, bt, bb, hw, wt, wb, col in candles:
                if _candle(x / s, y / s, cx, bt, bb, hw, wt, wb):
                    r, g, b = col
                    break
            pixels += bytes((int(r), int(g), int(b), int(round(a * 255))))
    return bytes(pixels)


def png_bytes(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # filter type 0
        raw += rgba[y * stride:(y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def ico_bytes(entries: list[tuple[int, bytes]]) -> bytes:
    """entries: [(size, png_bytes)] -> 多尺寸 ICO（PNG 压缩条目，Vista+ 支持）。"""
    n = len(entries)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    dir_entries = b""
    blobs = b""
    for size, data in entries:
        w = 0 if size >= 256 else size
        dir_entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return header + dir_entries + blobs


def main() -> None:
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    targets = {"32x32.png": 32, "128x128.png": 128, "128x128@2x.png": 256}
    png_cache: dict[int, bytes] = {}
    for name, size in targets.items():
        data = png_bytes(size, size, render(size))
        png_cache[size] = data
        (ICON_DIR / name).write_bytes(data)
        print(f"wrote {name} ({size}x{size}, {len(data)} bytes)")
    ico = ico_bytes([(32, png_cache[32]), (128, png_cache[128]), (256, png_cache[256])])
    (ICON_DIR / "icon.ico").write_bytes(ico)
    print(f"wrote icon.ico ({len(ico)} bytes)")


if __name__ == "__main__":
    main()