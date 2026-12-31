#!/usr/bin/env python3
"""儒牛知识库 · 文档提取（纯标准库）。

支持格式：
- txt / md / text/*  → 直接读
- html / htm         → 去标签提取正文
- pdf                 → 纯标准库 PDF 文本提取（FlateDecode + 内容流解析）
- docx                → zip + word/document.xml 解析
- pptx / xlsx / epub  → v0.5.0 新增：zip + xml 解析（纯标准库）
- 其它                → 尝试 utf-8 读，失败报错

设计约束：零第三方依赖（飞牛原生 FPK 只有系统 python3.11）。
PDF 提取是尽力而为：覆盖文本型 PDF；扫描版（图片型）返回空并标记 needs_ocr。
"""
import io
import os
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


# ------------------------------------------------------------------ OOXML（pptx / xlsx）
# 都是 zip + xml，纯标准库可解。只提取文字，不还原版式。

def _open_zip(data: bytes, label: str):
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ExtractError("%s 解析失败（非 zip）：%r" % (label, e)) from e


def _xml_unescape(s: str) -> str:
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
             .replace("&apos;", "'").replace("&amp;", "&"))


def _extract_pptx(data: bytes) -> str:
    """每张幻灯片 → 「# 幻灯片 N」+ 所有 <a:t> 文本。按 slideN.xml 的 N 排序。"""
    zf = _open_zip(data, "pptx")
    names = [n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)]
    if not names:
        raise ExtractError("pptx 缺少 ppt/slides/*.xml")
    names.sort(key=lambda n: int(re.search(r"slide(\d+)", n).group(1)))  # type: ignore[union-attr]
    out = []
    for i, n in enumerate(names, 1):
        try:
            xml = zf.read(n).decode("utf-8", "replace")
        except OSError as e:
            raise ExtractError("pptx 读取失败：%r" % e) from e
        # 段落边界 <a:p/> </a:p> → 换行
        xml = re.sub(r"</a:p>", "\n", xml)
        texts = []
        for line in xml.split("\n"):
            t = "".join(_xml_unescape(x) for x in re.findall(r"<a:t[^>]*>(.*?)</a:t>", line, re.S))
            if t.strip():
                texts.append(t)
        out.append("# 幻灯片 %d\n%s" % (i, "\n".join(texts)))
    return "\n\n".join(out).strip()


def _extract_xlsx(data: bytes) -> str:
    """每个 sheet → 「## 工作表：<名>」+ 逐行单元格（制表符分隔）。
    处理 sharedStrings（绝大多数 xlsx 文本都在这里）、inlineStr、数值直接存 <v>。"""
    zf = _open_zip(data, "xlsx")
    shared: list = []
    if "xl/sharedStrings.xml" in zf.namelist():
        xml = zf.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        for si in re.findall(r"<si>(.*?)</si>", xml, re.S):
            shared.append(_xml_unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S))))
    # sheet 名映射
    sheet_names: dict = {}
    if "xl/workbook.xml" in zf.namelist():
        wb = zf.read("xl/workbook.xml").decode("utf-8", "replace")
        rels = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rx = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
            for rid, target in re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rx):
                rels[rid] = target.lstrip("/")
            if not rels:  # 属性顺序可能反
                for target, rid in re.findall(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rx):
                    rels[rid] = target.lstrip("/")
        for name, rid in re.findall(r'<sheet[^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wb):
            t = rels.get(rid, "")
            if t and not t.startswith("xl/"):
                t = "xl/" + t
            sheet_names[t] = _xml_unescape(name)
        if not sheet_names:  # 属性顺序可能反
            for rid, name in re.findall(r'<sheet[^>]*r:id="([^"]+)"[^>]*name="([^"]+)"', wb):
                t = rels.get(rid, "")
                if t and not t.startswith("xl/"):
                    t = "xl/" + t
                sheet_names[t] = _xml_unescape(name)
    sheets = sorted(n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
    if not sheets:
        raise ExtractError("xlsx 缺少 xl/worksheets/*.xml")
    out = []
    for n in sheets:
        xml = zf.read(n).decode("utf-8", "replace")
        title = sheet_names.get(n) or os.path.basename(n)
        rows = []
        for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
            cells = []
            for attrs, inner in re.findall(r"<c([^>]*)>(.*?)</c>", row, re.S):
                if "t=\"s\"" in attrs:
                    v = re.search(r"<v>(.*?)</v>", inner, re.S)
                    try:
                        cells.append(shared[int(v.group(1))] if v else "")
                    except (ValueError, IndexError):
                        cells.append("")
                elif "t=\"inlineStr\"" in attrs:
                    cells.append(_xml_unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", inner, re.S))))
                else:
                    v = re.search(r"<v>(.*?)</v>", inner, re.S)
                    cells.append(_xml_unescape(v.group(1)) if v else "")
            rows.append("\t".join(cells))
        out.append("## 工作表：%s\n%s" % (title, "\n".join(rows)))
    return "\n\n".join(out).strip()


# ------------------------------------------------------------------ EPUB
def _extract_epub(data: bytes) -> str:
    """EPUB = zip + XHTML。按 spine 顺序读 ops:manifest 里的 XHTML 文档，去标签提取正文。"""
    zf = _open_zip(data, "epub")
    names = zf.namelist()
    container = "META-INF/container.xml"
    if container not in names:
        raise ExtractError("epub 缺少 META-INF/container.xml")
    cx = zf.read(container).decode("utf-8", "replace")
    m = re.search(r'full-path="([^"]+)"', cx)
    if not m:
        raise ExtractError("epub container.xml 缺少 full-path")
    opf_path = m.group(1)
    opf_dir = os.path.dirname(opf_path)
    opf = zf.read(opf_path).decode("utf-8", "replace")
    # manifest: id → href
    manifest = {}
    for item in re.findall(r"<item[^>]*>", opf):
        mid = re.search(r'\bid="([^"]+)"', item)
        href = re.search(r'\bhref="([^"]+)"', item)
        if mid and href:
            manifest[mid.group(1)] = href.group(1)
    # spine: idref 顺序
    spine = re.findall(r'<itemref[^>]*idref="([^"]+)"', opf)
    if not spine:
        raise ExtractError("epub 缺少 spine")
    out = []
    for i, idref in enumerate(spine, 1):
        href = manifest.get(idref)
        if not href:
            continue
        path = href.lstrip("./") if not opf_dir else opf_dir + "/" + href.lstrip("./")
        path = os.path.normpath(path).replace("\\", "/")
        if path not in names:
            continue
        xhtml = zf.read(path).decode("utf-8", "replace")
        text = _extract_html(xhtml.encode("utf-8"))
        if text.strip():
            out.append("# 第 %d 节\n%s" % (i, text))
    return "\n\n".join(out).strip()


# ------------------------------------------------------------------ PDF
def _pdf_objects(data: bytes) -> dict:
    """解析 PDF 对象表：返回 {objnum: (gen, body_bytes)}。"""
    objs = {}
    for m in re.finditer(rb"(\d+)\s+(\d+)\s+obj(.*?)endobj", data, re.S):
        objs[int(m.group(1))] = (int(m.group(2)), m.group(3))
    return objs


def _decode_stream(body: bytes) -> bytes:
    """解压 stream（FlateDecode）。无 filter 原样返回；解压失败返回空（绝不能把压缩原始字节当内容流，
    否则二进制垃圾里偶现的 Tj/BT 字节会被当文本提取出乱码块污染索引）。"""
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
                return b""
    return raw


def _sane_text(s: str) -> bool:
    """提取结果是否像人类文本：可打印字符占比 ≥ 60%，且替换符/控制符不过多。
    防 CID 字体/未知编码流产出乱码进索引。"""
    if not s:
        return False
    n = len(s)
    bad = sum(1 for ch in s if (ord(ch) < 32 and ch not in "\n\r\t") or ord(ch) == 0xFFFD or (0xE000 <= ord(ch) <= 0xF8FF))
    return (n - bad) / n >= 0.6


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
        # 图片流（JPEG/JPX/CCITT/FlateImage）的二进制熵数据里会碰巧出现 Tj/TJ 字节，
        # 对几 MB 垃圾跑回溯正则可耗数秒 —— 对象字典带图片标记的直接跳过（内容流不可能有这些）。
        head = body.split(b"stream", 1)[0]
        if (b"/Image" in head or b"/DCTDecode" in head or b"/JPXDecode" in head
                or b"/CCITTFaxDecode" in head):
            continue
        stream = _decode_stream(body)
        if not stream or (b"Tj" not in stream and b"TJ" not in stream and b"BT" not in stream):
            continue
        t = _pdf_text_from_stream(stream)
        if _sane_text(t):
            texts.append(t)
    text = "\n".join(t for t in texts if t.strip())
    return text.strip()


def _extract_pdf_pages(data: bytes) -> list:
    """逐页提取：[(page_no, text)]。近似策略：PDF 页对象（/Type /Page）按对象号即文档流出现序，
    内容流归属页 = 对象号落在相邻两个 /Type /Page 对象号之间的所有流。启发式，绝大多数线性化 PDF 准确。"""
    if not data.lstrip().startswith(b"%PDF"):
        raise ExtractError("非 PDF 文件")
    objs = _pdf_objects(data)
    # 页边界：/Type /Page（非 /Pages）的对象号升序
    page_marks = []
    for num, (_gen, body) in objs.items():
        head = body.split(b"stream", 1)[0]
        if re.search(rb"/Type\s*/Page\b", head) and not re.search(rb"/Type\s*/Pages\b", head):
            page_marks.append(num)
    page_marks.sort()
    if not page_marks:
        return [(1, _extract_pdf(data))] if _extract_pdf(data).strip() else []

    def _text_between(lo: int, hi: int) -> str:
        parts = []
        for num in sorted(objs):
            if lo <= num < hi:
                _gen, body = objs[num]
                if b"stream" not in body:
                    continue
                head = body.split(b"stream", 1)[0]
                if (b"/Image" in head or b"/DCTDecode" in head or b"/JPXDecode" in head
                        or b"/CCITTFaxDecode" in head):
                    continue
                stream = _decode_stream(body)
                if not stream or (b"Tj" not in stream and b"TJ" not in stream and b"BT" not in stream):
                    continue
                t = _pdf_text_from_stream(stream)
                if _sane_text(t):
                    parts.append(t)
        return "\n".join(p for p in parts if p.strip()).strip()

    pages = []
    for i, start in enumerate(page_marks):
        hi = page_marks[i + 1] if i + 1 < len(page_marks) else 10 ** 9
        t = _text_between(start, hi)
        if t:
            pages.append((i + 1, t))
    return pages


def extract_pages(data: bytes, filename: str = "", content_type: str = "") -> list:
    """带锚逐段提取：[(anchor, text)]。anchor 为 dict：PDF/OCR → {"page": n}；MD/TXT → {"heading": s}；
    其他格式 → 单段无锚 {"text": 全文}。供 ingest 写 chunk 锚（v0.14）。"""
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    if name.endswith(".pdf") or ct == "application/pdf":
        return [{"page": p, "text": t} for p, t in _extract_pdf_pages(data)]
    if name.endswith((".md", ".markdown", ".mdown")):
        text = _decode_text(data)
        out = []
        cur_h = ""
        buf = []
        for line in text.splitlines():
            m = re.match(r"^(#{1,6})\s+(.{2,80})$", line)
            if m:
                if buf:
                    out.append({"heading": cur_h, "text": "\n\n".join(buf)})
                    buf = []
                cur_h = m.group(2).strip()
            else:
                buf.append(line)
        if buf:
            out.append({"heading": cur_h, "text": "\n\n".join(buf)})
        # 无任何标题：退化为单段无锚
        if len(out) == 1 and not out[0].get("heading"):
            return [{"text": out[0]["text"]}]
        return [o for o in out if (o.get("text") or "").strip()]
    # 其余格式：单段无锚（锚 NULL，优雅降级）
    text, _needs = extract(data, filename, content_type)
    return [{"text": text}] if text.strip() else []


def _decode_text(data: bytes) -> str:
    """bytes → str（utf-8 优先，回落 gbk/latin-1）。"""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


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

    import os as _os
    if name.endswith(".pptx") or ct == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return _extract_pptx(data), False

    if name.endswith(".xlsx") or ct == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return _extract_xlsx(data), False

    if name.endswith(".epub") or ct == "application/epub+zip":
        return _extract_epub(data), False

    if name.endswith((".html", ".htm")) or "html" in ct:
        return _extract_html(data), False

    if name.endswith((".txt", ".md", ".markdown", ".json", ".csv", ".log", ".xml", ".yml", ".yaml")) \
            or ct.startswith("text/"):
        return _extract_text(data), False

    # 图片：无正文可提，标记需要 OCR（禁止把二进制原文当文本兜底）
    if name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")) \
            or ct.startswith("image/"):
        return "", True

    # 兜底：已知二进制魔数直接拒绝；其余尝试文本读且须通过 sane 检查，
    # 否则标记 needs_ocr（宁可多走一次 OCR，不可索引二进制垃圾）
    if data[:4] in (b"PK\x03\x04", b"Rar!", b"\x7fELF", b"%PDF") or data[:8] == b"\x89PNG\r\n\x1a\n" \
            or data[:3] == b"ID3" or data[:2] == b"BM":
        raise ExtractError("不支持的二进制格式")
    t = _extract_text(data)
    return (t, False) if _sane_text(t) else ("", True)