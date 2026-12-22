#!/usr/bin/env python3
"""儒牛知识库 · 文档提取（纯标准库）。

支持格式：
- txt / md / text/*  → 直接读
- html / htm         → 去标签提取正文
- pdf                 → 纯标准库 PDF 文本提取（FlateDecode + 内容流解析）
- docx                → zip + word/document.xml 解析
- 其它                → 尝试 utf-8 读，失败报错

设计约束：零第三方依赖（飞牛原生 FPK 只有系统 python3.11）。
PDF 提取是尽力而为：覆盖文本型 PDF；扫描版（图片型）返回空并标记 needs_ocr。
"""
import io
import re
import zipfile
import zlib

MAX_EXTRACT_BYTES = 64 * 1024 * 1024  # 64 MiB 上限，防超大文件撑爆内存


class ExtractError(Exception):
    pass


# ------------------------------------------------------------------ 纯文本
def _extract_text(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "big5", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


# ------------------------------------------------------------------ HTML
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_WS_RE = re.compile(r"\n{3,}")


def _extract_html(data: bytes) -> str:
    text = _extract_text(data)
    text = _SCRIPT_RE.sub(" ", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.I)
    text = _TAG_RE.sub(" ", text)
    # 实体
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&#39;", "'"))
    text = _WS_RE.sub("\n\n", text)
    return text.strip()


# ------------------------------------------------------------------ DOCX
def _extract_docx(data: bytes) -> str:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ExtractError("docx 解析失败（非 zip）：%r" % e) from e
    try:
        xml = zf.read("word/document.xml").decode("utf-8", "replace")
    except KeyError as e:
        raise ExtractError("docx 缺少 word/document.xml") from e
    except OSError as e:
        raise ExtractError("docx 读取失败：%r" % e) from e
    # 段落 <w:p> 与换行 <w:br/>/<w:cr/>
    xml = re.sub(r"<w:br\s*/?>", "\n", xml)
    xml = re.sub(r"<w:cr\s*/?>", "\n", xml)
    # 段落边界
    xml = re.sub(r"</w:p>", "\n", xml)
    # 提取 <w:t> 文本
    parts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", xml, re.S)
    # 上面按标签提取会丢段落结构；改用逐段解析
    out = []
    for para in xml.split("\n"):
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S)
        if texts:
            out.append("".join(texts))
    text = "\n".join(out)
    text = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&apos;", "'"))
    return text.strip()


# ------------------------------------------------------------------ PDF
def _pdf_objects(data: bytes) -> dict:
    """解析 PDF 对象表：返回 {objnum: (gen, body_bytes)}。"""
    objs = {}
    for m in re.finditer(rb"(\d+)\s+(\d+)\s+obj(.*?)endobj", data, re.S):
        objs[int(m.group(1))] = (int(m.group(2)), m.group(3))
    return objs


def _decode_stream(body: bytes) -> bytes:
    """解压 stream（FlateDecode）。无 filter 或解压失败则原样返回。"""
    sm = re.search(rb"stream\r?\n?(.*?)endstream", body, re.S)
    if not sm:
        return b""
    raw = sm.group(1)
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    if b"FlateDecode" in body:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            try:
                return zlib.decompressobj().decompress(raw)
            except zlib.error:
                return raw
    return raw


def _pdf_text_from_stream(stream: bytes) -> str:
    """从内容流提取文本：Tj / TJ / ' / " 操作符里的字符串。"""
    out = []
    # (string) Tj  或  [(s1)(s2)] TJ  或  (s) '  或  (s) "
    for m in re.finditer(rb"\(((?:\\.|[^\\()])*)\)\s*(Tj|TJ|'|\")", stream, re.S):
        s = m.group(1)
        # PDF 字符串转义
        s = re.sub(rb"\\([nrtbf()\\])", lambda mm: {b"n": b"\n", b"r": b"\r", b"t": b"\t",
                                                     b"b": b"\b", b"f": b"\f", b"(": b"(",
                                                     b")": b")", b"\\": b"\\"}.get(mm.group(1), mm.group(1)), s)
        s = re.sub(rb"\\(\d{1,3})", lambda mm: bytes([int(mm.group(1), 8)]), s)
        out.append(s.decode("utf-8", "replace"))
    # TJ 数组形式：[(s1) -2 (s2)] TJ
    for m in re.finditer(rb"\[(.*?)\]\s*TJ", stream, re.S):
        arr = m.group(1)
        for sm in re.finditer(rb"\(((?:\\.|[^\\()])*)\)", arr, re.S):
            s = sm.group(1)
            s = re.sub(rb"\\([nrtbf()\\])", lambda mm: {b"n": b"\n", b"r": b"\r", b"t": b"\t",
                                                         b"b": b"\b", b"f": b"\f", b"(": b"(",
                                                         b")": b")", b"\\": b"\\"}.get(mm.group(1), mm.group(1)), s)
            s = re.sub(rb"\\(\d{1,3})", lambda mm: bytes([int(mm.group(1), 8)]), s)
            out.append(s.decode("utf-8", "replace"))
    return " ".join(out)


def _extract_pdf(data: bytes) -> str:
    if not data.lstrip().startswith(b"%PDF"):
        raise ExtractError("非 PDF 文件")
    objs = _pdf_objects(data)
    texts = []
    for _num, (_gen, body) in objs.items():
        if b"stream" not in body:
            continue
        stream = _decode_stream(body)
        if b"Tj" not in stream and b"TJ" not in stream and b"BT" not in stream:
            continue
        texts.append(_pdf_text_from_stream(stream))
    text = "\n".join(t for t in texts if t.strip())
    return text.strip()


# ------------------------------------------------------------------ 入口
def extract(data: bytes, filename: str = "", content_type: str = "") -> tuple:
    """返回 (text, needs_ocr)。needs_ocr=True 表示提取为空且可能是扫描版。"""
    if len(data) > MAX_EXTRACT_BYTES:
        raise ExtractError("文件超过 %d MiB 上限" % (MAX_EXTRACT_BYTES // (1024 * 1024)))
    name = (filename or "").lower()
    ct = (content_type or "").lower()

    if name.endswith(".pdf") or ct == "application/pdf":
        text = _extract_pdf(data)
        return text, (not text)

    if name.endswith(".docx") or ct == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return _extract_docx(data), False

    if name.endswith((".html", ".htm")) or "html" in ct:
        return _extract_html(data), False

    if name.endswith((".txt", ".md", ".markdown", ".json", ".csv", ".log", ".xml", ".yml", ".yaml")) \
            or ct.startswith("text/"):
        return _extract_text(data), False

    # 兜底：尝试文本读
    return _extract_text(data), False