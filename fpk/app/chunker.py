#!/usr/bin/env python3
"""儒牛知识库 · 文本分块（纯标准库）。

对齐喵喵知识库参数：DEFAULT_CHUNK_SIZE=800，DEFAULT_CHUNK_OVERLAP=120。
分块策略：
- 优先按段落（空行）聚合，段落过大再按句子（。！？.!?\n）切，句子过大再按字符硬切
- 块间保留 overlap 字符，保证跨块语义连续
"""
import re

DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 120

_SENT_RE = re.compile(r"(?<=[。！？.!?\n])")


def _split_sentences(text: str) -> list:
    """按句子边界切（保留分隔符）。"""
    parts = _SENT_RE.split(text)
    return [p for p in parts if p.strip()]


def _pack_sentences(sents: list, size: int) -> list:
    """把句子聚合成不超过 size 的块。单句超过 size 时硬切。"""
    chunks = []
    buf = ""
    for s in sents:
        if len(s) > size:
            if buf:
                chunks.append(buf)
                buf = ""
            # 单句硬切
            for i in range(0, len(s), size):
                chunks.append(s[i:i + size])
            continue
        if len(buf) + len(s) > size and buf:
            chunks.append(buf)
            buf = s
        else:
            buf += s
    if buf.strip():
        chunks.append(buf)
    return chunks


def chunk_text(text: str, size: int = DEFAULT_CHUNK_SIZE, overlap: int = DEFAULT_CHUNK_OVERLAP) -> list:
    """文本 → 分块列表。overlap 为相邻块重叠字符数。"""
    text = (text or "").strip()
    if not text:
        return []
    if size <= 0:
        size = DEFAULT_CHUNK_SIZE
    if overlap < 0:
        overlap = 0
    if overlap >= size:
        overlap = size // 4

    # 先按段落聚合
    paras = [p for p in text.split("\n\n") if p.strip()]
    if not paras:
        paras = [text]

    base_chunks = []
    for p in paras:
        sents = _split_sentences(p)
        base_chunks.extend(_pack_sentences(sents, size))

    if not base_chunks:
        return []

    # 加 overlap：相邻块尾部重叠
    if overlap <= 0 or len(base_chunks) <= 1:
        return base_chunks

    out = [base_chunks[0]]
    for i in range(1, len(base_chunks)):
        prev_tail = base_chunks[i - 1][-overlap:]
        cur = base_chunks[i]
        # 避免重叠部分重复出现在块首（去重前缀）
        if cur.startswith(prev_tail):
            out.append(cur)
        else:
            out.append(prev_tail + cur)
    return out

def chunk_segments(segments: list, size: int = DEFAULT_CHUNK_SIZE, overlap: int = DEFAULT_CHUNK_OVERLAP) -> list:
    """带锚分段 → chunk dict 列表 [{text, page?, t_start?, heading?}]。

    segments: [(anchor, text)]，anchor 为 dict（{page}/{heading}）或 None。
    小段（<=size）整段一块保留锚；大段用 chunk_text 切，锚只标首块。
    """
    out = []
    for anchor, text in segments:
        text = (text or "").strip()
        if not text:
            continue
        pieces = chunk_text(text, size, overlap)
        for j, p in enumerate(pieces):
            d = {"text": p}
            # 锚是区间属性：段被切碎时全部块继承页码/时间；标题只在首块标（后续块属于同标题下，无需重复）
            if anchor:
                if anchor.get("page") is not None:
                    d["page"] = anchor["page"]
                if anchor.get("t_start") is not None:
                    d["t_start"] = anchor["t_start"]
                if anchor.get("heading") and j == 0:
                    d["heading"] = anchor["heading"]
            out.append(d)
    return out
