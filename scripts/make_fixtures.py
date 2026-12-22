#!/usr/bin/env python3
"""生成 E2E 测试素材：真实文字的扫描版 PDF 与 PNG（PIL 渲染中文 + 轻微噪声）。

用法: python3 scripts/make_fixtures.py   → scripts/fixtures/scan.pdf scan.png
依赖: Pillow + 系统中文字体（Noto Sans CJK / WenQuanYi / 文泉驿任一）。
E2E 用它们验证远端 OCR：上传 → OCR → 入库 → 搜索命中独特词根。
"""
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "fixtures"
OUT.mkdir(exist_ok=True)

# 独特词根：搜索时不会撞到其他文档
WORDS = ["儒牛知识库", "扫描件", "光学字符识别", "飞牛私有云"]

CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wenquanyi/wqy-microhei.ttc",
]


def _font(size):
    for p in CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    raise SystemExit("缺中文字体：安装 fonts-noto-cjk 或 fonts-wqy-microhei")


def render(seed, w, h, lines):
    """白底黑字 + 随机噪点 + 轻微倾斜，模拟扫描件。"""
    rnd = random.Random(seed)
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    font = _font(34)
    y = 60
    for ln in lines:
        d.text((70, y), ln, fill=0, font=font)
        y += 58
    # 噪点
    px = img.load()
    assert px is not None
    for _ in range(w * h // 60):
        x, yy = rnd.randrange(w), rnd.randrange(h)
        px[x, yy] = rnd.choice((120, 160, 200))
    # 轻微倾斜 0.6°（Pillow ≥9.1 用 Image.Resampling，旧版用 Image.BILINEAR）
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
    return img.rotate(-0.6, resample=resample, fillcolor=255)


def main():
    pdf_lines = [
        "儒牛知识库 扫描件测试文档",
        "这是一份用于验证光学字符识别的扫描版 PDF。",
        "飞牛私有云 原生应用 不依赖 docker",
        "第一页：OCR 应能识别出以上四行文字。",
    ]
    img1 = render(1, 1240, 1754, pdf_lines)
    img2 = render(2, 1240, 1754, pdf_lines[:2] + ["第二页：多页 PDF 逐页识别。", "词根：银河坐标轴"])
    img1.save(OUT / "scan.pdf", "PDF", resolution=150.0, save_all=True, append_images=[img2])
    img1.save(OUT / "scan.png", "PNG")
    print(f"scan.pdf={ (OUT / 'scan.pdf').stat().st_size }B scan.png={ (OUT / 'scan.png').stat().st_size }B → {OUT}")


if __name__ == "__main__":
    main()
