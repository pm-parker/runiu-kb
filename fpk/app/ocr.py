#!/usr/bin/env python3
"""儒牛知识库 · OCR（远端接入，纯标准库 urllib）。

飞牛原生 FPK 只有系统 python3.11，测试机实测无 tesseract / poppler，
飞牛 ai_manager gRPC socket 为 root-only 不可用 → OCR 走远端 HTTP（与 embedder 同模式）。

- 配置存 settings 表：ocr_base_url（如 http://192.168.11.179:8008）
- 协议：POST {base}/ocr/raw  Content-Type: image/png|jpeg  body=图片原始字节
        → {"model":..., "results":[{"text":..., "confidence":..., "box":[[x,y]...]}], "timing":{...}}
  （实测 pod-right pp-ocrv6 PaddleX serving；/ocr/raw 比基 PaddleX JSON 协议简单）
- 兼容：若 /ocr/raw 404/405 则回退 PaddleX JSON 协议 POST {base}/ocr {"file": b64, "fileType": 1}
- 图片来源：
  * 图片文件（png/jpg/bmp/tiff/webp）→ 原样送 OCR
  * 扫描版 PDF → 提取内嵌图片对象：DCTDecode 原样是 JPEG；FlateDecode 位图需按 /Width /Height
    /ColorSpace /BitsPerComponent 组装成 PNG 再送（纯标准库 zlib + struct 编码）
- 按阅读顺序拼文本：同页按 y 再 x 排序；多页按对象在 PDF 中出现顺序
"""
import json
import re
import struct
import urllib.error
import urllib.request
import zlib

DEFAULT_TIMEOUT = 60.0
MAX_PAGES_PER_DOC = 200       # 单文档最多 OCR 页数（防超长扫描书拖死队列）
MIN_CONFIDENCE = 0.30         # 低于此置信度的行丢弃

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif")
IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".webp": "image/webp", ".gif": "image/gif",
}


class OcrError(Exception):
    pass


# ------------------------------------------------------------------ 配置
def configured(settings_get) -> bool:
    return bool((settings_get("ocr_base_url") or "").strip())


def is_image(filename: str, content_type: str = "") -> bool:
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    return name.endswith(IMAGE_EXTS) or ct.startswith("image/")


# ------------------------------------------------------------------ 远端调用
def _post(url: str, body: bytes, headers: dict, timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise OcrError("OCR 请求失败：%r" % e) from e


def _lines_from_raw(obj: dict) -> list:
    """/ocr/raw 返回 → [(text, conf, cx, cy)]"""
    out = []
    for r in (obj.get("results") or []):
        txt = (r.get("text") or "").strip()
        if not txt:
            continue
        box = r.get("box") or []
        xs = [p[0] for p in box] if box else [0]
        ys = [p[1] for p in box] if box else [0]
        out.append((txt, float(r.get("confidence") or 0.0), sum(xs) / len(xs), sum(ys) / len(ys)))
    return out


def _lines_from_paddlex(obj: dict) -> list:
    """PaddleX JSON 协议返回 → [(text, conf, cx, cy)]"""
    res = (((obj.get("result") or {}).get("ocrResults") or [{}])[0].get("prunedResult") or {})
    texts = res.get("rec_texts") or []
    scores = res.get("rec_scores") or []
    polys = res.get("rec_polys") or []
    out = []
    for i, txt in enumerate(texts):
        txt = (txt or "").strip()
        if not txt:
            continue
        conf = float(scores[i]) if i < len(scores) else 0.0
        poly = polys[i] if i < len(polys) else []
        xs = [p[0] for p in poly] or [0]
        ys = [p[1] for p in poly] or [0]
        out.append((txt, conf, sum(xs) / len(xs), sum(ys) / len(ys)))
    return out


def recognize(image: bytes, mime: str, settings_get) -> list:
    """识别一张图 → [(text, conf, cx, cy)]（已按阅读顺序排序，已过滤低置信度）。"""
    base = (settings_get("ocr_base_url") or "").rstrip("/")
    if not base:
        raise OcrError("未配置 OCR 服务（ocr_base_url）")
    key = (settings_get("ocr_api_key") or "").strip()
    hdr = {"Content-Type": mime}
    if key:
        hdr["Authorization"] = "Bearer %s" % key
    status, body = _post(base + "/ocr/raw", image, hdr, DEFAULT_TIMEOUT)
    lines = None
    if status == 200:
        try:
            lines = _lines_from_raw(json.loads(body.decode("utf-8")))
        except ValueError:
            lines = None
    if lines is None:
        # 回退 PaddleX JSON 协议
        import base64
        hdr["Content-Type"] = "application/json"
        payload = json.dumps({"file": base64.b64encode(image).decode("ascii"), "fileType": 1}).encode("utf-8")
        status, body = _post(base + "/ocr", payload, hdr, DEFAULT_TIMEOUT)
        if status != 200:
            raise OcrError("OCR 服务返回 HTTP %s：%s" % (status, body.decode("utf-8", "replace")[:200]))
        try:
            obj = json.loads(body.decode("utf-8"))
        except ValueError:
            raise OcrError("OCR 服务返回非 JSON") from None
        if obj.get("errorCode", 0) not in (0, None):
            raise OcrError("OCR 服务报错：%s" % (obj.get("errorMsg") or obj.get("errorCode")))
        lines = _lines_from_paddlex(obj)
    # 阅读顺序：按 y 聚行（容差 = 行高近似 12px）再按 x
    lines = [l for l in lines if l[1] >= MIN_CONFIDENCE]
    lines.sort(key=lambda l: (round(l[3] / 12), l[2]))
    return lines


def lines_to_text(lines: list) -> str:
    """[(text,conf,cx,cy)] → 按行拼接的纯文本。y 相近（<12px）的合并到同一行。"""
    out, cur, cur_y = [], [], None
    for txt, _c, _x, y in lines:
        if cur_y is None or abs(y - cur_y) < 12:
            cur.append(txt)
            cur_y = y if cur_y is None else cur_y
        else:
            out.append(" ".join(cur))
            cur, cur_y = [txt], y
    if cur:
        out.append(" ".join(cur))
    return "\n".join(out)


def ocr_image(image: bytes, mime: str, settings_get) -> str:
    return lines_to_text(recognize(image, mime, settings_get))


# ------------------------------------------------------------------ PDF 内嵌图片提取
_OBJ_RE = re.compile(rb"(\d+)\s+(\d+)\s+obj(.*?)endobj", re.S)


def _pdf_image_objects(data: bytes, max_pages: int = MAX_PAGES_PER_DOC) -> list:
    """按对象出现顺序返回 [(mime, bytes)]。只取顶层 /Subtype /Image 的 XObject。
    跳过过小图片（<64px 宽或高，通常是 logo/线条）与 SMask（透明蒙版）。"""
    out = []
    for m in _OBJ_RE.finditer(data):
        body = m.group(3)
        if b"/Image" not in body or b"stream" not in body:
            continue
        head = body.split(b"stream", 1)[0]
        if b"/Subtype" not in head or b"/Image" not in head:
            continue
        if b"/SMask" in head and b"/Subtype /Image" not in head:
            continue
        if re.search(rb"/Subtype\s*/SMask", head) or re.search(rb"/Subtype\s*/Mask", head):
            continue
        wm = re.search(rb"/Width\s+(\d+)", head)
        hm = re.search(rb"/Height\s+(\d+)", head)
        w = int(wm.group(1)) if wm else 0
        h = int(hm.group(1)) if hm else 0
        if w < 64 or h < 64:
            continue
        sm = re.search(rb"stream\r?\n?(.*?)\r?\n?endstream", body, re.S)
        if not sm:
            continue
        raw = sm.group(1)
        if raw.endswith(b"\r\n"):
            raw = raw[:-2]
        elif raw.endswith(b"\n") or raw.endswith(b"\r"):
            raw = raw[:-1]
        if b"/DCTDecode" in head:
            out.append(("image/jpeg", raw))
        elif b"/FlateDecode" in head:
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                continue
            png = _bitmap_to_png(raw, head, w, h)
            if png:
                out.append(("image/png", png))
        elif b"/JPXDecode" in head:
            out.append(("image/jp2", raw))
        if len(out) >= max_pages:
            break
    return out


def _bitmap_to_png(raw: bytes, head: bytes, w: int, h: int):
    """FlateDecode 解出的位图 → PNG。支持 DeviceRGB(3)/DeviceGray(1) 8bit；
    ICCBased/Indexed 等按 N 推断；其它情况返回 None。"""
    bm = re.search(rb"/BitsPerComponent\s+(\d+)", head)
    bpc = int(bm.group(1)) if bm else 8
    if bpc != 8:
        return None
    ncomp = 0
    if b"/DeviceRGB" in head:
        ncomp = 3
    elif b"/DeviceGray" in head:
        ncomp = 1
    elif b"/DeviceCMYK" in head:
        ncomp = 4
    else:
        im = re.search(rb"\/N\s+(\d+)", head)
        if im:
            ncomp = int(im.group(1))
        elif re.search(rb"\[\s*/ICCBased\s+\d+\s+0\s+R", head):
            ncomp = 3
    if ncomp not in (1, 3, 4):
        return None
    # 预测器 PNG预测 (Predictor >= 10)：按 PNG 过滤行还原
    pm = re.search(rb"/Predictor\s+(\d+)", head)
    if pm and int(pm.group(1)) >= 10:
        unr = _unpredict_png(raw, w, h, ncomp, int(pm.group(1)))
        if unr is None:
            return None
        raw = unr
    stride = w * ncomp
    if len(raw) < stride * h:
        return None
    raw = raw[:stride * h]
    if ncomp == 4:  # CMYK → RGB 粗转
        rgb = bytearray(w * h * 3)
        for i in range(0, len(raw), 4):
            c, mg, y, k = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
            j = i // 4 * 3
            rgb[j] = 255 - min(255, c + k)
            rgb[j + 1] = 255 - min(255, mg + k)
            rgb[j + 2] = 255 - min(255, y + k)
        raw = bytes(rgb)
        ncomp = 3
    color_type = {1: 0, 3: 2}[ncomp]
    # PNG 编码：每行前置 filter 0
    scan = bytearray()
    for y in range(h):
        scan.append(0)
        scan += raw[y * stride:(y + 1) * stride]
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(scan), 6))
            + chunk(b"IEND", b""))


def _unpredict_png(raw: bytes, w: int, h: int, ncomp: int, predictor: int):
    """PNG 预测器还原（Predictor 12=Up, 10-15 通用：每行首字节为 filter 类型）。"""
    stride = w * ncomp
    if predictor == 12:  # Fixed Up：每行加前一行
        if len(raw) < stride * h:
            return None
        out = bytearray(raw[:stride * h])
        for y in range(1, h):
            base = y * stride
            for i in range(stride):
                out[base + i] = (out[base + i] + out[base - stride + i]) & 0xFF
        return bytes(out)
    if predictor == 11:  # Fixed Sub
        if len(raw) < stride * h:
            return None
        out = bytearray(raw[:stride * h])
        for y in range(h):
            base = y * stride
            for i in range(ncomp, stride):
                out[base + i] = (out[base + i] + out[base + i - ncomp]) & 0xFF
        return bytes(out)
    # 通用：行首 filter 字节
    rowlen = stride + 1
    if len(raw) < rowlen * h:
        return None
    out = bytearray(stride * h)
    prev = bytearray(stride)
    for y in range(h):
        off = y * rowlen
        ft = raw[off]
        cur = bytearray(raw[off + 1:off + rowlen])
        if ft == 1:
            for i in range(ncomp, stride):
                cur[i] = (cur[i] + cur[i - ncomp]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                a = cur[i - ncomp] if i >= ncomp else 0
                cur[i] = (cur[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = cur[i - ncomp] if i >= ncomp else 0
                b = prev[i]
                c = prev[i - ncomp] if i >= ncomp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 0xFF
        out[y * stride:(y + 1) * stride] = cur
        prev = cur
    return bytes(out)


def ocr_pdf(data: bytes, settings_get, max_pages: int = MAX_PAGES_PER_DOC) -> tuple:
    """扫描版 PDF → (text, pages_ocr'd, pages_total)。无内嵌图片返回 ('', 0, 0)。"""
    imgs = _pdf_image_objects(data, max_pages=max_pages)
    if not imgs:
        return "", 0, 0
    pages = []
    for i, (mime, img) in enumerate(imgs):
        try:
            lines = recognize(img, mime, settings_get)
            pages.append(lines_to_text(lines))
        except OcrError as e:
            pages.append("")
            if i == 0:
                raise  # 第一页就失败说明服务不可用，直接抛
    text = "\n\n".join(p for p in pages if p.strip())
    return text, len(pages), len(imgs)


def test_connection(settings_get) -> dict:
    """连通性测试：送一张内置 1x1 PNG，只看服务是否 200 响应（不校验识别结果）。"""
    base = (settings_get("ocr_base_url") or "").rstrip("/")
    if not base:
        return {"ok": False, "error": "未配置 OCR 服务地址", "model": ""}
    png = (b"\x89PNG\r\n\x1a\n"
           + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
           + struct.pack(">I", zlib.crc32(b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)) & 0xFFFFFFFF)
           + struct.pack(">I", 11) + b"IDAT" + zlib.compress(b"\x00\x00") + struct.pack(">I", zlib.crc32(b"IDAT" + zlib.compress(b"\x00\x00")) & 0xFFFFFFFF)
           + struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF))
    key = (settings_get("ocr_api_key") or "").strip()
    hdr = {"Content-Type": "image/png"}
    if key:
        hdr["Authorization"] = "Bearer %s" % key
    try:
        status, body = _post(base + "/ocr/raw", png, hdr, 10.0)
    except OcrError as e:
        return {"ok": False, "error": str(e), "model": ""}
    if status == 200:
        try:
            model = (json.loads(body.decode("utf-8")) or {}).get("model", "")
        except ValueError:
            model = ""
        return {"ok": True, "error": "", "model": model}
    # 1x1 可能被服务判为 Invalid or oversized image（400）——服务在线也算连通
    if status in (400, 422):
        return {"ok": True, "error": "", "model": ""}
    return {"ok": False, "error": "HTTP %s：%s" % (status, body.decode("utf-8", "replace")[:160]), "model": ""}
