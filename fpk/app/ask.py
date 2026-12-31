#!/usr/bin/env python3
"""ask.py — RAG 问答管线（v0.13）。

流程：多知识库检索 top-K chunk → 编号上下文 → LLM 生成带 [n] 角标回答 →
引用校验（只放行真实 chunk 编号，删无效角标）→ citations。

设计约束（docs/redesign-v1.md）：
- 严格围绕勾选来源：prompt 硬约束 + 只把勾选库的 chunk 喂给模型
- 无 LLM 配置时降级「检索模式」：直接返回 top chunks（degraded=True）
- 引用校验是技术兜底，比 prompt 约束硬：回答里的 [n] 只放行真实存在的编号
"""
import json
import re
import time

import database  # noqa: F401  (类型引用)
import llm
import query_parser

MAX_TOPK = 12          # 喂给 LLM 的最大 chunk 数
MAX_CHARS_PER_CHUNK = 700   # 单块截断（chunker 512 字切块，此为兜底）
MAX_CONTEXT_CHARS = 9000    # 上下文总长兜底（约 6k 汉字）
MAX_ANSWER_TOKENS = 1200

_PROMPT_SYSTEM = (
    "你是知识库问答助手。严格依据提供的资料回答用户问题，禁止使用资料之外的任何知识自由发挥。\n"
    "规则：\n"
    "1. 回答中每个来自资料的论断都必须紧跟引用角标，格式如 [1] 或 [2][3]，编号必须使用资料块的编号。\n"
    "2. 资料不足以回答时，明确说明「资料中未找到相关内容」，不要编造。\n"
    "3. 回答用简体中文，简洁分点，不要复述资料原文段落。\n"
    "4. 不要输出角标以外的任何标记语法。"
)


class AskError(Exception):
    """问答失败（带 HTTP 状态码语义）。"""

    def __init__(self, code: str, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra


def _retrieve(db, question: str, collection_ids: "list | None", topk: int):
    """跨多库检索，返回扁平 chunk 列表（按 score 降序，最多 topk）。

    collection_ids 为空/None = 用户可见全库。复用 search.search()（FTS+语义融合）。
    """
    import search as searchmod
    parsed = query_parser.parse(question)
    items = searchmod.search(db, question, collection_id=None, limit=topk * 2,
                             semantic=True, parsed=parsed, uid=0)
    allowed = set(collection_ids) if collection_ids else None
    flat = []
    for it in items.get("items", []):
        cid = it.get("collectionId")
        if allowed is not None and cid not in allowed:
            continue
        for h in it.get("hits", []):
            flat.append({
                "chunkId": h["chunkId"], "seq": h["seq"], "text": h["text"],
                "score": h.get("score") or 0.0, "source": h.get("source"),
                "documentId": it["documentId"], "filename": it["filename"],
                "collectionId": cid,
            })
    flat.sort(key=lambda x: -x["score"])
    # 相邻合并：同文档相邻 seq 视为一片，避免上下文被切碎浪费名额
    merged = []
    for c in flat:
        if merged and c["documentId"] == merged[-1]["documentId"] and c["seq"] == merged[-1]["seq"] + 1:
            merged[-1]["text"] = (merged[-1]["text"].rstrip() + "\n" + c["text"].lstrip())[:MAX_CHARS_PER_CHUNK * 2]
            merged[-1]["seq"] = c["seq"]
        else:
            merged.append(dict(c))
    return merged[:topk]


def _build_context(chunks: list) -> "tuple[str, list]":
    """编号上下文 + 编号→元数据映射。"""
    parts = []
    index = []   # [{n, chunk...}]，n 从 1 起
    total = 0
    for i, c in enumerate(chunks, 1):
        piece = c["text"][:MAX_CHARS_PER_CHUNK]
        if total + len(piece) > MAX_CONTEXT_CHARS and index:
            break
        total += len(piece)
        parts.append("[%d] （%s）\n%s" % (i, c["filename"], piece))
        c2 = dict(c)
        c2["n"] = i
        index.append(c2)
    return "\n\n".join(parts), index


_CITE_RE = re.compile(r"\[(\d{1,2})\]")


def _safe_int(v, default: int) -> int:
    """宽松转 int：None/非数字返回 default（对治 ast-grep unchecked-numeric-parse）。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _validate_citations(answer: str, index: list) -> "tuple[str, list]":
    """引用校验：只保留真实存在的编号；无效角标从文本中删除。返回 (净化后回答, citations)。"""
    valid = {c["n"] for c in index}
    by_n = {c["n"]: c for c in index}
    seen: "list" = []

    def _sub(m: "re.Match") -> str:
        n = _safe_int(m.group(1), -1)
        if n in valid:
            if n not in seen:
                seen.append(n)
            return m.group(0)
        return ""  # 幻觉角标：直接删除

    cleaned = _CITE_RE.sub(_sub, answer)
    citations = []
    for n in seen:
        c = by_n[n]
        citations.append({
            "n": n, "documentId": c["documentId"], "filename": c["filename"],
            "collectionId": c["collectionId"], "chunkId": c["chunkId"], "seq": c["seq"],
            "snippet": c["text"][:160],
        })
    # 角标重排为从 1 连续（删无效后可能出现跳号）
    if seen and seen != list(range(1, len(seen) + 1)):
        remap = {old: new for new, old in enumerate(seen, 1)}
        cleaned = _CITE_RE.sub(lambda m: "[%d]" % remap.get(_safe_int(m.group(1), -1), 1), cleaned)
        for i, cit in enumerate(citations, 1):
            cit["n"] = i
    return cleaned.strip(), citations


def ask(db, question: str, collection_ids=None, topk: int = 8, uid: int = 0):
    """问答主入口。返回 {answer, citations, degraded, tookMs, usedChunks, model?}。

    无 LLM 配置 → degraded=True，answer 为空，citations 携带 top chunks（前端显示检索摘要模式）。
    """
    question = (question or "").strip()
    if not question:
        raise AskError("EMPTY_QUESTION", "问题不能为空", 400)
    # 勾选的库必须存在（防手滑 id/已删除库静默变空结果）
    for cid in collection_ids or []:
        if not db.get_collection(_safe_int(cid, -1)):
            raise AskError("NOT_FOUND", "知识库不存在：%s" % cid, 404)
    topk = max(2, min(_safe_int(topk, 8), MAX_TOPK))
    t0 = time.time()

    chunks = _retrieve(db, question, collection_ids, topk)
    if not chunks:
        return {"answer": "", "citations": [], "degraded": False,
                "noResult": True, "tookMs": round((time.time() - t0) * 1000, 1),
                "question": question}

    if not llm.configured(db.get_setting):
        # 降级检索模式：不给空错误，直接把最相关的块作为「检索摘要」返回
        cits = []
        for i, c in enumerate(chunks[:6], 1):
            cits.append({"n": i, "documentId": c["documentId"], "filename": c["filename"],
                         "collectionId": c["collectionId"], "chunkId": c["chunkId"],
                         "seq": c["seq"], "snippet": c["text"][:160]})
        return {"answer": "", "degraded": True,
                "reason": "未配置问答模型（设置 → 模型服务）。以下为最相关的资料片段。",
                "citations": cits, "tookMs": round((time.time() - t0) * 1000, 1),
                "question": question}

    context, index = _build_context(chunks)
    messages = [
        {"role": "system", "content": _PROMPT_SYSTEM},
        {"role": "user", "content": "资料：\n%s\n\n问题：%s" % (context, question)},
    ]
    answer = llm.chat(messages, db.get_setting, timeout=120, max_tokens=MAX_ANSWER_TOKENS, temperature=0.2)
    cleaned, citations = _validate_citations(answer, index)
    out = {"answer": cleaned, "citations": citations, "degraded": False,
           "noResult": False, "usedChunks": len(index),
           "model": llm.active_model(db.get_setting),
           "tookMs": round((time.time() - t0) * 1000, 1), "question": question}
    return out
