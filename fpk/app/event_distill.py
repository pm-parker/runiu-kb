"""会话工作蒸馏：把 work_events 原始事件沉淀为可检索的组织知识。

设计（对齐组织记忆平台愿景 L1 蒸馏层）：
- 按会话聚类原始事件 → 每会话生成一条「工作摘要」知识（kind=session_digest）
- 摘要优先走远端 LLM 真摘要（llm.py，v0.12）；未配置/失败回落内置词频统计（元数据级）
- 元数据级描述（时间/成员/动作分布/检索词/对象），不含 prompt/正文原文（隐私边界）
- 写入 knowledge 表（engine=events）+ FTS5 回溯表，检索时与文档知识同权召回
- 幂等：同一 session 重跑先清旧条（knowledge.source_ref='event:<session>'）
- 蒸馏后标记 events.distilled=1，增量蒸馏只处理未蒸馏会话
"""
from __future__ import annotations

import re
from collections import Counter

_WORD = re.compile(r"[\w\u4e00-\u9fff]{2,24}")
_STOP = {"http", "https", "api", "com", "www", "null", "true", "false", "ok",
         "search", "read", "write", "upload", "delete", "collect", "distill",
         "source_scan", "ocr", "recall", "feedback", "mcp", "http", "cli"}


def _session_actions(events: list[dict]) -> dict:
    """聚合单会话事件：动作分布 / 涉及对象 / 时间跨度。"""
    actions = Counter(e["action"] for e in events)
    objects = []
    seen = set()
    for e in events:
        ref = (e.get("object_ref") or "").strip()
        if ref and ref not in seen and len(ref) > 1:
            seen.add(ref)
            objects.append(ref)
    ts = sorted(e["ts"] for e in events if e.get("ts"))
    return {
        "actions": dict(actions),
        "objects": objects[:12],
        "span": (ts[-1], ts[0]) if ts else ("", ""),  # (最早, 最晚) ISO 字符串字典序即可
        "channels": sorted({e.get("channel") or "?" for e in events}),
    }


def _extract_query_terms(events: list[dict]) -> list[str]:
    """从 search/recall 事件的 object_ref（查询词/文件名）提取主题词。"""
    terms = Counter()
    for e in events:
        if e["action"] not in ("search", "recall", "read", "collect"):
            continue
        ref = (e.get("object_ref") or "").strip()
        for w in _WORD.findall(ref):
            wl = w.lower()
            if wl not in _STOP and len(w) >= 2:
                terms[w] += 1
    return [t for t, _n in terms.most_common(8)]


_LLM_PROMPT = """你是知识库管理员，把下面这条 AI 工作会话记录浓缩为 2~4 句话的中文摘要，供日后全文检索。
要求：只使用记录中出现的信息，不要编造；点明做了什么事、围绕什么主题、有什么结果；不要套话。

会话记录：
{record}"""


def _llm_digest(events: list[dict], uid_label: str, get_setting) -> dict | None:
    """远端 LLM 真摘要；未配置或失败返回 None（调用方回落词频统计）。"""
    try:
        import llm
    except ImportError:
        return None
    if not llm.configured(get_setting):
        return None
    agg = _session_actions(events)
    terms = _extract_query_terms(events)
    total = len(events)
    start, end = agg["span"][0][:16], agg["span"][1][:16]
    when = start if start == end else f"{start} ~ {end}"
    who = uid_label or f"uid {events[0].get('uid', '?')}"
    chan = "/".join(agg["channels"])
    record = (f"成员 {who}，时间 {when}，渠道 {chan}，共 {total} 次操作。"
              f"动作分布：{dict(agg['actions'])}。"
              f"检索词：{'、'.join(terms) or '无'}。"
              f"涉及对象：{'、'.join(agg['objects'][:10]) or '无'}。")
    try:
        content = llm.chat([{"role": "user", "content": _LLM_PROMPT.replace("{record}", record)}], get_setting)
    except Exception:  # noqa: BLE001 — LLM 不可用即回落，不阻塞蒸馏
        return None
    if not content:
        return None
    return {
        "title": (f"会话摘要 {start[:10]} {who}" + (f" {terms[0]}" if terms else ""))[:80],
        "content": content[:2000],
        "terms": terms,
        "engine": "llm:%s" % (get_setting("llm_model") or ""),
        "source_ref": f"event:{events[0].get('session_id', '')}",
    }


def digest_session(events: list[dict], uid_label: str = "") -> dict | None:
    """单会话 → 摘要 dict；事件 <3 条返回 None（噪声，不蒸馏）。"""
    if not events or len(events) < 3:
        return None
    agg = _session_actions(events)
    terms = _extract_query_terms(events)
    total = len(events)
    act_parts = [f"{a}×{n}" for a, n in sorted(agg["actions"].items(), key=lambda x: -x[1])]
    start, end = agg["span"][0][:16], agg["span"][1][:16]
    when = start if start == end else f"{start} ~ {end}"
    who = uid_label or f"uid {events[0].get('uid', '?')}"
    chan = "/".join(agg["channels"])
    lines = [f"{who} 于 {when}（{chan}）完成 {total} 次操作：{'、'.join(act_parts)}"]
    if terms:
        lines.append(f"关注主题：{'、'.join(terms)}")
    if agg["objects"]:
        lines.append(f"涉及对象：{'、'.join(agg['objects'][:8])}")
    content = "\n".join(lines)
    title = f"会话摘要 {start[:10]} {who}" + (f" {terms[0]}" if terms else "")
    return {
        "title": title[:80],
        "content": content,
        "terms": terms,
        "engine": "events",
        "source_ref": f"event:{events[0].get('session_id', '')}",
    }


GLOBAL_COLLECTION_ID = 0


def _ensure_global_collection(db) -> None:
    """确保 0 号哨兵库存在（knowledge.collection_id FK 指向 collections.id）。"""
    if db.get_collection(GLOBAL_COLLECTION_ID) is not None:
        return
    conn = db._conn()
    with db._write_lock:
        conn.execute(
            "INSERT INTO collections(id, name, description, owner_uid, visibility) "
            "VALUES (0, '__global__', '会话蒸馏的全局知识（不属于任何用户知识库）', 0, 'shared')"
        )
        conn.commit()


def distill_events(db, get_setting=None, limit_sessions: int = 20) -> dict:
    """增量蒸馏未处理的会话事件 → knowledge(kind=session_digest)。

    返回 {sessions, knowledge, skipped}。
    """
    # 1. 找未蒸馏且有足够事件的会话
    rows = db.undistilled_sessions(limit=limit_sessions)
    made = 0
    skipped = 0
    engines: dict[str, int] = {}
    done_sessions: list[str] = []
    gs = get_setting or (lambda k, d="": d)
    for sid in rows:
        events = db.events_for_session(sid)
        uid = events[0].get("uid") if events else None
        # uid 标签：尽量用 username，拿不到退回 uid
        u = db.get_user(uid) if uid is not None else None
        who = (u or {}).get("username") or (f"uid {uid}" if uid is not None else "")
        # 优先 LLM 真摘要；未配置/失败回落词频统计
        dig = _llm_digest(events, who, gs) or digest_session(events, uid_label=who)
        if dig is None:
            skipped += 1
            db.mark_session_distilled(sid, made=False)
            continue
        # 2. 幂等：清同会话旧条，再写新条（复用 knowledge 表 + FTS 回溯）
        #    collection_id=0 表示“不属于任何知识库”的全局知识；knowledge.collection_id 有 FK，
        #    因此先确保 0 号哨兵库存在（id=0 在 SQLite AUTOINCREMENT 下可显式插入）
        _ensure_global_collection(db)
        db.knowledge_delete_by_source(dig["source_ref"])
        db.knowledge_add(collection_id=0, content=dig["content"], title=dig["title"],
                         kind="session_digest", doc_id=None,
                         source_ref=dig["source_ref"], score=0.5, engine=dig.get("engine", "events"))
        db.mark_session_distilled(sid, made=True)
        made += 1
        engines[dig.get("engine", "events")] = engines.get(dig.get("engine", "events"), 0) + 1
        done_sessions.append(sid)
    return {"sessions": len(rows), "knowledge": made, "skipped": skipped, "engines": engines}
