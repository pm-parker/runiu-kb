#!/usr/bin/env python3
"""儒牛知识库 · 检索层（纯标准库）。

双路检索：
- FTS5 关键词检索（永远可用，用户要求④）
- 语义向量检索（配置了远端 embedding 才可用）
混合策略：两路结果按文档分组合并，语义命中加权置顶；未配置 embedding 时纯 FTS5。
"""
import json

from embedder import cosine, configured, embed_one


def _group_by_doc(rows: list) -> dict:
    """chunk 命中 → {document_id: [chunk行]}，按文档聚合（一个文档只占一个结果位）。"""
    out = {}
    for r in rows:
        out.setdefault(r["document_id"], []).append(r)
    return out


def search(db, query: str, collection_id=None, limit: int = 20, semantic: bool = True,
           parsed: "dict | None" = None, uid: int = 0) -> dict:
    """返回 {items: [{documentId, filename, collectionId, hits: [{chunkId, seq, text, score, source}]}], total}。

    source: 'fts' | 'semantic' | 'both'
    parsed: query_parser.parse(query) 结果（None 时内部解析），支持 Qsirch 式运算符。
    """
    import query_parser as _qp
    p = parsed if parsed is not None else _qp.parse(query)
    query = (p.get("raw") or "").strip()
    if not query and not p["fts"] and not p["filters"] and not p["excluded"]:
        return {"items": [], "total": 0}

    # ---- FTS5 路（关键词 + 过滤 + 排除） ----
    fts_rows = db.fts_search(query, collection_id=collection_id, limit=limit * 3, parsed=p)
    fts_by_doc = _group_by_doc(fts_rows)

    # ---- 语义路（有检索词才跑；纯过滤查询无语义意义） ----
    sem_by_doc = {}
    sem_available = semantic and configured(db.get_setting) and bool(p["words"])
    if sem_available:
        try:
            qvec = embed_one(" ".join(p["words"]), db.get_setting)
            # 对所有有 embedding 的 chunk 算相似度（小规模够用；大规模后续加向量索引）
            rows = db._conn().execute(
                "SELECT id, document_id, seq, text, embedding FROM document_chunks WHERE embedding IS NOT NULL"
            ).fetchall()
            scored = []
            for r in rows:
                try:
                    vec = json.loads(r["embedding"])
                except (ValueError, TypeError):
                    continue
                sim = cosine(qvec, vec)
                if sim > 0.3:  # 阈值过滤
                    scored.append({"chunk_id": r["id"], "document_id": r["document_id"],
                                   "seq": r["seq"], "text": r["text"], "score": sim})
            scored.sort(key=lambda x: -x["score"])
            sem_by_doc = _group_by_doc(scored[:limit * 3])
        except Exception:  # noqa: BLE001 - embedding 失败降级纯 FTS5
            sem_available = False

    # ---- 合并 ----
    all_docs = set(fts_by_doc) | set(sem_by_doc)
    items = []
    for doc_id in all_docs:
        fts_hits = fts_by_doc.get(doc_id, [])
        sem_hits = sem_by_doc.get(doc_id, [])
        # 文档元信息
        d = db.get_document(doc_id)
        if not d:
            continue
        hits = []
        seen_chunks = set()
        # 语义命中优先（更相关），再补 FTS 命中
        for h in sem_hits:
            hits.append({"chunkId": h["chunk_id"], "seq": h["seq"], "text": h["text"],
                         "score": round(h["score"], 4), "source": "semantic"})
            seen_chunks.add(h["chunk_id"])
        for h in fts_hits:
            if h["chunk_id"] in seen_chunks:
                continue
            hits.append({"chunkId": h["chunk_id"], "seq": h["seq"], "text": h["text"],
                         "score": round(-h["score"], 4), "source": "fts"})  # bm25 越小越相关，取负
        # 文档排序分：语义命中数×2 + FTS 命中数
        rank = len(sem_hits) * 2 + len(fts_hits)
        items.append({
            "documentId": doc_id,
            "filename": d["filename"],
            "collectionId": d["collection_id"],
            "status": d["status"],
            "hits": hits[:5],
            "_rank": rank,
        })
    items.sort(key=lambda x: -x["_rank"])
    items = items[:limit]
    for it in items:
        it.pop("_rank", None)

    db.log_search(query, collection_id, len(items), uid=uid)
    return {"items": items, "total": len(items), "semantic": sem_available,
            "mode": "semantic+fts" if (semantic and sem_available) else "fts"}