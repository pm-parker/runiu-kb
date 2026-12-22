#!/usr/bin/env python3
"""生成儒牛知识库图标（无外部素材时的兜底方案）：深紫蓝渐变圆角方块 + 「儒牛知识库」语义图形。

图形语义：知识 = 堆叠的书页/文档 + 检索放大镜。主色对齐前端 UI（--accent #4f8cff + #7c5cff 渐变）。
输出 fpk/ICON.PNG（64x64）与 fpk/ICON_256.PNG（256x256），飞牛应用中心要求大写 .PNG。
用法：python3 scripts/make_icons.py
"""
import math
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "fpk")


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def draw(size):
    """返回 size*size RGBA 像素（逐行扫描线）。"""
    px = bytearray(size * size * 4)
    cx = cy = size / 2.0
    radius = size * 0.46          # 圆角方块外接圆
    corner = size * 0.22          # 圆角半径
    for y in range(size):
        for x in range(size):
            dx, dy = x - cx, y - cy
            # 圆角方块 SDF：到中心矩形边的距离
            ex, ey = abs(dx) - (radius - corner), abs(dy) - (radius - corner)
            d = math.hypot(max(ex, 0), max(ey, 0)) + min(max(ex, ey), 0) - corner
            if d > 0:
                continue  # 方块外透明
            # 渐变：左上紫 → 右下蓝
            t = (x + y) / (2.0 * size)
            r, g, b = lerp((124, 92, 255), (79, 140, 255), t)
            # 边缘抗锯齿
            alpha = 255 if d < -1.0 else max(0, min(255, int(255 * (-d) / 1.0)))
            i = (y * size + x) * 4
            px[i], px[i + 1], px[i + 2], px[i + 3] = r, g, b, alpha

    # 图形层：三本堆叠的书（知识）+ 放大镜（检索），白色半透明
    def rect(x0, y0, x1, y1, a):
        for y in range(max(0, int(y0)), min(size, int(y1))):
            for x in range(max(0, int(x0)), min(size, int(x1))):
                i = (y * size + x) * 4
                if px[i + 3] == 0:
                    continue
                px[i] = px[i + 1] = px[i + 2] = 255
                px[i + 3] = max(px[i + 3], a)

    def circle(cx2, cy2, rad, a, ring=False, thick=0.0):
        for y in range(max(0, int(cy2 - rad - 1)), min(size, int(cy2 + rad + 2))):
            for x in range(max(0, int(cx2 - rad - 1)), min(size, int(cx2 + rad + 2))):
                i = (y * size + x) * 4
                if px[i + 3] == 0:
                    continue
                dd = math.hypot(x - cx2, y - cy2)
                inside = dd <= rad and (not ring or dd >= rad - thick)
                if inside:
                    px[i] = px[i + 1] = px[i + 2] = 255
                    px[i + 3] = max(px[i + 3], a)

    s = size / 256.0  # 以 256 为基准缩放
    # 三本书（底部堆叠，逐层错位）
    for k, (bw, bh, oy) in enumerate([(150, 26, 150), (130, 24, 118), (110, 22, 88)]):
        x0 = cx - bw * s / 2
        y0 = oy * s
        rect(x0, y0, x0 + bw * s, y0 + bh * s, 210)
        # 书脊线（深色分隔）
        rect(x0 + 6 * s, y0, x0 + 9 * s, y0 + bh * s, 90)
    # 放大镜（右上，检索语义）
    mx, my, mr = cx + 62 * s, cy - 58 * s, 34 * s
    circle(mx, my, mr, 235, ring=True, thick=9 * s)
    # 放大镜手柄
    for t in range(0, 30):
        hx = mx + (mr * 0.72 + t * s) * 0.707
        hy = my + (mr * 0.72 + t * s) * 0.707
        circle(hx, hy, 7 * s, 235)
    return bytes(px)


def write_png(path, size, px):
    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filter none
        raw += px[y * size * 4:(y + 1) * size * 4]
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    try:
        with open(path, "wb") as f:
            f.write(png)
    except OSError as exc:
        raise SystemExit(f"icon write failed: {path}: {exc}")
    print(f"wrote {path} ({size}x{size}, {os.path.getsize(path)} bytes)")


if __name__ == "__main__":
    write_png(os.path.join(OUT, "ICON.PNG"), 64, draw(64))
    write_png(os.path.join(OUT, "ICON_256.PNG"), 256, draw(256))