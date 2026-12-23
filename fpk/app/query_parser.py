#!/usr/bin/env python3
"""儒牛知识库 · 搜索运算符解析器（纯标准库）。

Qsirch 风格语法 → 结构化查询。值全部经参数化绑定，解析器本身不拼 SQL。

支持：
- 裸词 / "精确短语"
- -word / -"短语" 排除（文档级：该文档任一 chunk 命中即整篇排除）
- OR 逻辑组（相邻 OR 合并为一组）
- 字段过滤（走 documents 表 WHERE）：name: extension: category: path:
  collection: size: modified: created:
- size 支持 10MB / >10MB / <=5MB / >=1GB
- modified/created 支持 2024-12-01 / 2024-12-01..2024-12-31 /
  today / yesterday / this_week / this_month
"""
import re
import time

FIELDS = ("name", "extension", "category", "size", "modified", "created", "path", "collection")

# category → content_type / 扩展名匹配前缀（与文档页类型徽标一致）
CATEGORY_TYPES = {
    "documents": ("application/pdf", "application/msword", "officedocument", "text/plain", "text/markdown", "rtf"),
    "pdf": ("application/pdf",),
    "office": ("officedocument", "application/msword", "application/vnd.ms-"),
    "images": ("image/",),
    "video": ("video/",),
    "music": ("audio/",),
    "email": ("message/rfc822",),
    "web": ("text/html",),
    "sheets": ("spreadsheet",),
    "slides": ("presentation",),
}

_TOKEN = re.compile(r'-?"[^"]*"|-\S+|\S+')


def parse(query: str) -> dict:
    """→ {fts, excluded, filters, excl_filters, words, raw}

    fts          FTS5 MATCH 片段（空串表示只有过滤条件）
    excluded     排除词列表（chunk 级 LIKE 排除）
    filters      {field: [value, ...]}（SQL WHERE 条件）
    excl_filters {field: [value]}（-field:value 否定过滤，SQL NOT）
    words        检索词值（LIKE 兜底 / 语义检索用）
    """
    q = (query or "").strip()
    seq: list = []  # [(fts片段, 与前一词的关系 'AND'|'OR', 词值)]
    excluded: list = []
    filters: dict = {}
    excl_filters: dict = {}  # -field:value 否定字段过滤
    words: list = []  # 非字段、非排除的检索词（LIKE 兜底 / 语义检索用）
    last_or = False

    for tok in _TOKEN.finditer(q):
        raw_tok = tok.group(0)
        neg = raw_tok.startswith("-")
        body = raw_tok[1:] if neg else raw_tok

        if body.upper() == "OR":
            last_or = True
            continue

        fm = re.match(r"^(\w+):(.*)$", body)
        field = ""
        value = body
        if fm and fm.group(1).lower() in FIELDS:
            field = fm.group(1).lower()
            value = fm.group(2).strip().strip('"')
        if not value:
            continue

        if field:
            # 字段过滤；否定形式 → excl_filters（文档级排除）
            if neg:
                if value:
                    excl_filters.setdefault(field, []).append(value)
            elif value:
                filters.setdefault(field, []).append(value)
            continue

        if neg:
            excluded.append(value.strip().strip('"').replace('"', ''))
            continue

        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            frag = '"%s"' % value[1:-1].replace('"', "")
            value = value[1:-1].replace('"', "")
        else:
            frag = '"%s"' % value.replace('"', '""')
        op = "OR" if (last_or and seq) else "AND"
        last_or = False
        seq.append((frag, op, value))
        words.append(value)

    # 相邻 OR 合并成组
    out: list = []
    i = 0
    while i < len(seq):
        frag, op, _v = seq[i]
        if op == "OR" and out:
            group = [out.pop()]
            while i < len(seq) and seq[i][1] == "OR":
                group.append(seq[i][0])
                i += 1
            out.append("(" + " OR ".join(group) + ")")
        else:
            out.append(frag)
            i += 1

    return {"fts": " ".join(out), "excluded": excluded, "filters": filters,
            "excl_filters": excl_filters, "words": words, "raw": q}


def date_bounds(expr: str) -> "tuple[str, str] | None":
    """日期表达式 → (start, end) UTC 'YYYY-MM-DD HH:MM:SS'；无法解析返 None。"""
    expr = (expr or "").strip().strip('"')
    if not expr:
        return None
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if ".." in expr:
        a, b = expr.split("..", 1)
        if re.match(r"^\d{4}-\d{2}-\d{2}$", a.strip()) and re.match(r"^\d{4}-\d{2}-\d{2}$", b.strip()):
            return (a.strip() + " 00:00:00", b.strip() + " 23:59:59")
        return None
    low = expr.lower()
    if low == "today":
        return (today + " 00:00:00", today + " 23:59:59")
    if low == "yesterday":
        import datetime
        yest = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        return (yest + " 00:00:00", yest + " 23:59:59")
    if low == "this_week":
        import datetime
        dt = datetime.date.today()
        monday = (dt - datetime.timedelta(days=dt.weekday())).isoformat()
        return (monday + " 00:00:00", today + " 23:59:59")
    if low == "this_month":
        return (today[:8] + "01 00:00:00", today + " 23:59:59")
    if re.match(r"^\d{4}-\d{2}-\d{2}$", expr):
        return (expr + " 00:00:00", expr + " 23:59:59")
    return None


_SIZE_RE = re.compile(r"^(>=|<=|>|<|=)?\s*([\d.]+)\s*(KB|MB|GB|B)?$", re.I)
_SIZE_MULT = {"": 1, "B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}


def size_bounds(expr: str) -> "tuple[str, int] | None":
    """size 表达式 → (op, bytes)；op ∈ > >= < <= =；无法解析返 None。"""
    m = _SIZE_RE.match((expr or "").strip())
    if not m:
        return None
    op, num, unit = m.group(1) or "=", m.group(2), (m.group(3) or "B").upper()
    try:
        return (op, int(float(num) * _SIZE_MULT[unit]))
    except (ValueError, KeyError):
        return None
