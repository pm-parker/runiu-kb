#!/usr/bin/env python3
"""儒牛知识库 · MCP server（纯标准库，stdio 传输）。

MCP（Model Context Protocol）：JSON-RPC 2.0 over stdio。
工具清单（对齐设计文档 §3 扩展能力）：
- kb.health          服务健康 + 统计
- kb.list_collections 知识库列表
- kb.list_documents  文档列表（可按知识库过滤）
- kb.get_document    文档详情 + 分块预览
- kb.search          FTS5/语义检索
- kb.add_document    上传文档（base64 content）

认证：启动时读环境变量 RUNIUKB_TOKEN（Bearer token），或自动签发默认 token。
数据目录：TRIM_PKGVAR 或包内 var/（与 server.py 一致）。
"""
import base64
import json
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from database import Database  # noqa: E402
import search as searchmod  # noqa: E402
import auth  # noqa: E402
import event_distill  # noqa: E402
import llm  # noqa: E402

APP_DEST = os.environ.get("TRIM_APPDEST", os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("TRIM_PKGVAR") or os.path.join(APP_DEST, "var")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "runiu-kb", "version": "0.13.0"}

TOOLS = [
    {
        "name": "kb.ask",
        "description": "基于知识库的 RAG 问答：严格依据勾选来源回答，回答附 [n] 引用角标（已校验真实性）。未配置 LLM 时降级返回最相关片段",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "用户问题"},
                "collectionIds": {"type": "array", "items": {"type": "integer"}, "description": "限定来源知识库 id 列表（可选，空=全库）"},
                "topK": {"type": "integer", "description": "引用片段数上限，默认 8，最大 12"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "kb.ask_history",
        "description": "查看问答历史（最近 N 条，含回答与引用）",
        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "description": "默认 10"}}},
    },
    {
        "name": "kb.list_users",
        "description": "列出已建档的飞牛用户及角色（owner/admin/member）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.list_members",
        "description": "列出某知识库的成员及角色",
        "inputSchema": {"type": "object", "required": ["collectionId"], "properties": {"collectionId": {"type": "integer"}}},
    },
    {
        "name": "kb.add_member",
        "description": "邀请成员到知识库（role: reader 只读 / editor 可写 / admin 可管理）",
        "inputSchema": {"type": "object", "required": ["collectionId", "uid"], "properties": {
            "collectionId": {"type": "integer"}, "uid": {"type": "integer"},
            "role": {"type": "string", "enum": ["reader", "editor", "admin"]}}},
    },
    {
        "name": "kb.remove_member",
        "description": "移除知识库成员",
        "inputSchema": {"type": "object", "required": ["collectionId", "uid"], "properties": {
            "collectionId": {"type": "integer"}, "uid": {"type": "integer"}}},
    },
    {
        "name": "kb.health",
        "description": "服务健康检查 + 统计（collections/documents/queue）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.list_collections",
        "description": "列出所有知识库（空间）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.list_documents",
        "description": "列出文档，可按知识库过滤",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "知识库 ID（可选）"},
                "status": {"type": "string", "description": "状态过滤 queued|processing|ready|failed（可选）"},
                "limit": {"type": "integer", "description": "最大条数，默认 200"},
            },
        },
    },
    {
        "name": "kb.get_document",
        "description": "文档详情 + 分块预览",
        "inputSchema": {
            "type": "object",
            "properties": {"documentId": {"type": "integer", "description": "文档 ID"}},
            "required": ["documentId"],
        },
    },
    {
        "name": "kb.search",
        "description": "全文检索（FTS5）+ 可选语义检索；附带提炼的知识条目（含原始文件引用）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词"},
                "collectionId": {"type": "integer", "description": "限定知识库（可选）"},
                "limit": {"type": "integer", "description": "最大条数，默认 20"},
                "semantic": {"type": "boolean", "description": "是否语义检索，默认 true"},
                "includeKnowledge": {"type": "boolean", "description": "附带知识条目，默认 true"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "kb.add_document",
        "description": "入库文档：传 filename+content（base64，支持 PDF/Word/PPT/Excel/EPUB/图片/文本）或传 url（抓取网页正文入库），均入解析队列",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "知识库 ID"},
                "filename": {"type": "string", "description": "文件名（与 content 同传）"},
                "content": {"type": "string", "description": "文件内容 base64"},
                "contentType": {"type": "string", "description": "MIME 类型（可选）"},
                "url": {"type": "string", "description": "网页 URL（与 filename/content 二选一）"},
                "allowPrivate": {"type": "boolean", "description": "url 模式允许访问内网地址（防 SSRF，谨慎）"},
            },
            "required": ["collectionId"],
        },
    },
    {
        "name": "kb.reparse",
        "description": "重新解析文档（改了 OCR/解析器后重跑；文件保留）",
        "inputSchema": {
            "type": "object",
            "properties": {"documentId": {"type": "integer", "description": "文档 ID"}},
            "required": ["documentId"],
        },
    },
    {
        "name": "kb.knowledge_search",
        "description": "知识检索：在自动提炼的知识条目上做 FTS 检索，返回知识 + 关联的原始文档（doc_id/title）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词"},
                "collectionId": {"type": "integer", "description": "限定知识库（可选）"},
                "limit": {"type": "integer", "description": "最大条数，默认 10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "kb.kg_query",
        "description": "知识图谱查询：传 collectionId 返回节点/边概览；再传 entity（实体名）返回该实体的详情（关联文档/邻居/知识条目）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "知识库 ID"},
                "entity": {"type": "string", "description": "实体名（可选，传则返回实体详情）"},
            },
            "required": ["collectionId"],
        },
    },
    {
        "name": "kb.redistill",
        "description": "重新提炼全部知识库（解析器/提炼器升级后重跑；文档状态重入队列）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.distill_events",
        "description": "蒸馏会话工作事件：把最近的工作记录（检索/阅读/收藏）沉淀为可检索的会话摘要知识，幂等；已配置 LLM 时生成真摘要",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.llm_test",
        "description": "测试远端 LLM（智能摘要）连通性；需已在设置页配置 llmBaseUrl/llmModel",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.list_sources",
        "description": "列出授权目录抓取源（飞牛文件夹定时同步）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.add_source",
        "description": "新建抓取源：kind=folder（已授权目录）需 path；kind=web（网站 BFS 同站抓取）需 url。两者都要目标知识库 collectionId。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "目标知识库 ID"},
                "kind": {"type": "string", "enum": ["folder", "web"], "description": "folder（默认）或 web"},
                "path": {"type": "string", "description": "folder：已授权目录绝对路径"},
                "url": {"type": "string", "description": "web：起始网址 http(s)://"},
                "depth": {"type": "integer", "description": "web：抓取深度 0-2，默认 1"},
                "maxPages": {"type": "integer", "description": "web：单次最大页数 1-100，默认 30"},
                "allowPrivate": {"type": "boolean", "description": "web：允许访问内网/环回地址（防 SSRF，谨慎）"},
                "label": {"type": "string", "description": "标签（可选）"},
                "intervalSec": {"type": "integer", "description": "扫描间隔秒，默认 0（仅手动）"},
                "recursive": {"type": "boolean", "description": "folder：递归子目录，默认 true"},
                "excludeGlob": {"type": "string", "description": "排除模式，逗号分隔（folder 匹配相对路径/文件名；web 匹配整条 URL）"},
            },
            "required": ["collectionId"],
        },
    },
    {
        "name": "kb.fetch_url",
        "description": "抓取一个网页并提取正文（只预览不入库）。入库请用 kb.add_document 传 url。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网页地址"},
                "allowPrivate": {"type": "boolean", "description": "允许内网/环回地址"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "kb.scan_source",
        "description": "立即扫描一个抓取源（增量，返回 added/skipped/ignored 统计）",
        "inputSchema": {
            "type": "object",
            "properties": {"sourceId": {"type": "integer", "description": "抓取源 ID"}},
            "required": ["sourceId"],
        },
    },
    {
        "name": "kb.list_memories",
        "description": "列出记忆（fact/preference/note，供 AI 长期引用）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "限定知识库（可选）"},
                "kind": {"type": "string", "description": "fact|preference|note（可选）"},
                "limit": {"type": "integer", "description": "默认 200"},
            },
        },
    },
    {
        "name": "kb.add_memory",
        "description": "保存一条记忆",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "记忆内容"},
                "kind": {"type": "string", "description": "fact|preference|note，默认 fact"},
                "collectionId": {"type": "integer", "description": "归属知识库（可选）"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "kb.delete_memory",
        "description": "删除记忆",
        "inputSchema": {
            "type": "object", "properties": {"memoryId": {"type": "integer"}},
            "required": ["memoryId"],
        },
    },
    {
        "name": "kb.list_threads",
        "description": "列出会话线程（多轮对话保存）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb.save_thread",
        "description": "保存/追加一轮对话到线程（无 threadId 则新建；role: user|assistant|system）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "threadId": {"type": "integer", "description": "线程 ID（可选，空则新建）"},
                "title": {"type": "string", "description": "新线程标题（可选）"},
                "collectionId": {"type": "integer", "description": "归属知识库（可选）"},
                "role": {"type": "string", "description": "user|assistant|system"},
                "content": {"type": "string", "description": "消息内容"},
            },
            "required": ["role", "content"],
        },
    },
    {
        "name": "kb.report_event",
        "description": "上报一条工作事件（统一工作事件层）：Agent 主动记录一次操作/协作/交付。自动上报已覆盖内置工具，此工具用于补录 Agent 外的工作（如线下沟通、文档传递）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "search|read|write|upload|delete|collect|distill|source_scan|ocr|recall|feedback"},
                "sessionId": {"type": "string", "description": "会话标识（可选，跨会话关联用）"},
                "objectType": {"type": "string", "description": "对象类型：document/url/memory/person/work_item（可选）"},
                "objectRef": {"type": "string", "description": "对象引用：文件名/URL/人名/事项名（元数据级，勿存正文）"},
                "collectionId": {"type": "integer", "description": "归属知识库（可选）"},
                "result": {"type": "string", "description": "ok|error，默认 ok"},
                "detail": {"type": "string", "description": "元数据摘要（如工具名/协作对方/交付物名），勿存 prompt 原文"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "kb.feedback",
        "description": "记忆使用反馈：召回的记忆是否被实际采用、是否有帮助（评价指标埋点：有效复用率/正负增益率）。experiment 用于 ±记忆对照实验分组。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memoryId": {"type": "integer", "description": "被评估的记忆 ID（可选）"},
                "used": {"type": "boolean", "description": "是否被实际采用"},
                "helpful": {"type": "boolean", "description": "是否有帮助（负增益=used但helpful=false）"},
                "experiment": {"type": "string", "description": "对照实验分组标识（如 exp20260101-on / -off）"},
                "note": {"type": "string", "description": "备注"},
            },
            "required": ["used", "helpful"],
        },
    },
]


def _cid(args: dict, key: str = "collectionId"):
    v = args.get(key)
    return int(v) if v not in (None, "") else None


def _tool_sources(db: Database, name: str, args: dict):
    if name == "kb.list_sources":
        return {"items": db.list_sources()}
    if name == "kb.fetch_url":
        import webfetch
        try:
            page = webfetch.fetch(str(args["url"]).strip(), allow_private=bool(args.get("allowPrivate", False)))
        except webfetch.WebError as e:
            return {"error": str(e), "url": args.get("url")}
        return {"url": page["url"], "title": page["title"], "contentType": page["content_type"],
                "text": page["text"][:20000], "textLength": len(page["text"]),
                "links": page["links"][:100], "linkCount": len(page["links"])}
    if name == "kb.add_source":
        cid = int(args["collectionId"])
        if not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        kind = str(args.get("kind") or "folder").strip().lower()
        if kind == "web":
            return _mcp_add_web_source(db, cid, args)
        path = str(args.get("path") or "").strip().rstrip("/")
        if not path:
            return {"error": "folder 类型必须传 path", "collectionId": cid}
        try:
            from crawler import authorized_roots, is_under, readable_dir
            roots = authorized_roots()
            if not any(is_under(path, r) for r in roots):
                return {"error": "目录不在授权范围内", "path": path, "authorizedRoots": roots}
            if not readable_dir(path):
                return {"error": "目录不存在或无读权限", "path": path}
        except ImportError:
            pass
        sid = db.create_source(cid, path, str(args.get("label") or ""),
                               int(args.get("intervalSec") or 0), int(bool(args.get("recursive", True))),
                               exclude_glob=str(args.get("excludeGlob") or ""))
        return db.get_source(sid)
    # kb.scan_source
    sid = int(args["sourceId"])
    src = db.get_source(sid)
    if not src:
        return {"error": "抓取源不存在", "sourceId": sid}
    if src.get("kind") == "web":
        import webfetch
        return {"stat": webfetch.crawl_source(db, src, data_dir=DATA_DIR), "source": db.get_source(sid)}
    import crawler
    return {"stat": crawler.scan_source(db, src), "source": db.get_source(sid)}


def _mcp_add_web_source(db: Database, cid: int, args: dict) -> dict | None:
    import webfetch
    url = str(args.get("url") or "").strip()
    if not url:
        return {"error": "web 类型必须传 url", "collectionId": cid}
    try:
        url = webfetch.safe_url(url, allow_private=bool(args.get("allowPrivate", False)))
    except webfetch.WebError as e:
        return {"error": str(e), "url": url}
    depth = max(0, min(int(args.get("depth") or 1), webfetch.MAX_DEPTH))
    max_pages = max(1, min(int(args.get("maxPages") or 30), webfetch.MAX_PAGES_PER_CRAWL))
    label = str(args.get("label") or "").strip() or urllib.parse.urlsplit(url).netloc
    sid = db.create_source(cid, url, label, 1, int(args.get("intervalSec") or 0), kind="web",
                           depth=depth, max_pages=max_pages,
                           allow_private=int(bool(args.get("allowPrivate", False))))
    return db.get_source(sid)


def _tool_memories(db: Database, name: str, args: dict):
    if name == "kb.list_memories":
        return {"items": db.list_memories(collection_id=_cid(args), kind=args.get("kind"),
                                          limit=int(args.get("limit", 200)))}
    if name == "kb.add_memory":
        cid = _cid(args)
        if cid is not None and not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        mid = db.create_memory(args["content"], kind=str(args.get("kind") or "fact"), collection_id=cid)
        return db.get_memory(mid)
    mid = int(args["memoryId"])
    if not db.get_memory(mid):
        return {"error": "记忆不存在", "memoryId": mid}
    db.delete_memory(mid)
    return {"deleted": True, "memoryId": mid}


def _tool_threads(db: Database, name: str, args: dict):
    if name == "kb.list_threads":
        return {"items": db.list_threads()}
    tid = _cid(args, "threadId")
    if tid is None:
        cid = _cid(args)
        if cid is not None and not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        tid = db.create_thread(str(args.get("title") or ""), collection_id=cid)
    elif not db.get_thread(tid):
        return {"error": "线程不存在", "threadId": tid}
    role = str(args.get("role") or "user")
    if role not in ("user", "assistant", "system"):
        return {"error": "role 必须是 user|assistant|system", "role": role}
    mid = db.add_message(tid, role, args["content"])
    return {"threadId": tid, "messageId": mid, "thread": db.get_thread(tid)}


def _tool_acl(db: Database, name: str, args: dict):
    """v0.4.0 团队权限：用户与知识库成员（MCP 走 Bearer/本地 = 超级视角）。"""
    if name == "kb.list_users":
        return {"items": db.list_users()}
    cid = _cid(args)
    if name == "kb.list_members":
        if not cid:
            return {"error": "collectionId 必填"}
        return {"ownerUid": (db.get_collection(cid) or {}).get("owner_uid"), "items": db.list_members(cid)}
    uid = _cid(args, "uid")
    if not cid or not uid:
        return {"error": "collectionId 与 uid 必填"}
    if name == "kb.add_member":
        role = args.get("role") or "reader"
        if role not in ("reader", "editor", "admin"):
            return {"error": "role 必须是 reader/editor/admin"}
        try:
            db.add_member(cid, uid, role)
        except ValueError as e:
            return {"error": str(e)}
        return {"ok": True, "collectionId": cid, "uid": uid, "role": role}
    if name == "kb.remove_member":
        db.remove_member(cid, uid)
        return {"ok": True, "collectionId": cid, "uid": uid}
    return {"error": "unknown tool %s" % name}


def _ensure_token(db: Database) -> str:
    """确保有默认 token（供远端接入/CLI/MCP 使用）。"""
    return auth.ensure_default_token(db)


# v0.10 工作事件层：工具名 → action 自动上报映射（愿景文档第十节「统一工作事件层」）
_TOOL_ACTION = {
    "kb.search": "search", "kb.get_document": "read", "kb.add_document": "write",
    "kb.upload_document": "write", "kb.delete_document": "delete",
    "kb.list_memories": "recall", "kb.add_memory": "write",
    "kb.fetch_url": "collect", "kb.scan_source": "source_scan",
    "kb.reparse": "write", "kb.distill": "distill",
}


def _event_target(action: str, args: dict) -> tuple[str, str, int | None]:
    """从工具参数提取 (object_type, object_ref, collection_id)。"""
    if action == "search":
        return "", str(args.get("query") or "")[:200], _event_cid(args)
    if action in ("read", "delete"):
        return "document", str(args.get("documentId") or ""), _event_cid(args)
    if action == "write":
        ref = str(args.get("filename") or args.get("url") or args.get("documentId") or "")[:200]
        return "document", ref, _event_cid(args)
    if action == "recall":
        return "memory", str(args.get("q") or args.get("query") or "")[:200], _event_cid(args)
    if action == "collect":
        return "url", str(args.get("url") or "")[:200], _event_cid(args)
    return "", "", _event_cid(args)


def _event_cid(args: dict) -> int | None:
    if args.get("collectionId") is None:
        return None
    try:
        return int(args["collectionId"])
    except (TypeError, ValueError):
        return None


def _report_tool_event(db: Database, tool_name: str, args: dict, ok: bool, session_id: str) -> None:
    """工具调用后自动追加工作事件；上报失败静默吞掉（不能影响主流程）。"""
    action = _TOOL_ACTION.get(tool_name)
    if not action:
        return
    try:
        obj_type, obj_ref, cid = _event_target(action, args)
        db.add_event(0, session_id, "mcp", action, obj_type, obj_ref, cid,
                     "ok" if ok else "error", tool_name)
    except Exception:  # noqa: BLE001
        pass


def _int_arg(v, default: int) -> int:
    """宽容 int 转换（MCP args 可信度低，防 None/字符串）。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _handle_tool(db: Database, name: str, args: dict):
    if name == "kb.health":
        import sqlite3
        fts5_ok = True
        try:
            conn = db._conn()
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts5_probe USING fts5(x)")
            conn.execute("DROP TABLE _fts5_probe")
            conn.commit()
        except Exception:  # noqa: BLE001
            fts5_ok = False
        return {
            "status": "ok",
            "service": "runiu-kb",
            "version": SERVER_INFO["version"],
            "sqlite": {"version": sqlite3.sqlite_version, "fts5": fts5_ok},
            "dataDir": DATA_DIR,
            "collections": db.count_collections(),
            "documents": db.count_documents(),
            "readyDocuments": db.count_documents("ready"),
        }
    if name == "kb.list_collections":
        return {"items": db.list_collections()}
    if name == "kb.list_documents":
        cid = args.get("collectionId")
        cid = int(cid) if cid is not None else None
        return {"items": db.list_documents(collection_id=cid, status=args.get("status"),
                                           limit=int(args.get("limit", 200)))}
    if name == "kb.get_document":
        doc_id = int(args["documentId"])
        doc = db.get_document(doc_id)
        if not doc:
            return {"error": "文档不存在", "documentId": doc_id}
        doc["chunks"] = db.list_chunks(doc_id, limit=100)
        return doc
    if name == "kb.search":
        out = searchmod.search(db, args["query"],
                               collection_id=int(args["collectionId"]) if args.get("collectionId") else None,
                               limit=int(args.get("limit", 20)),
                               semantic=bool(args.get("semantic", True)), uid=-1)
        if args.get("includeKnowledge", True) and str(args["query"]).strip():
            try:
                out["knowledge"] = db.knowledge_search(str(args["query"]).strip(), uid_scope=None, limit=5)
            except Exception:  # noqa: BLE001 - 知识路失败不影响检索
                pass
        return out
    if name == "kb.ask":
        import ask as _ask
        try:
            return _ask.ask(db, str(args["question"]),
                            collection_ids=[int(x) for x in (args.get("collectionIds") or [])][:20] or None,
                            topk=_int_arg(args.get("topK"), 8), uid=-1)
        except _ask.AskError as e:
            out = {"error": e.message, "code": e.code}
            out.update(getattr(e, "extra", {}))
            return out
        except llm.LlmError as e:
            chunks = _ask._retrieve(db, str(args["question"]),
                                    [int(x) for x in (args.get("collectionIds") or [])][:20] or None, 6)
            return {"degraded": True, "answer": "",
                    "reason": "问答模型调用失败：%s；以下为最相关片段" % e,
                    "citations": [{"n": i, "documentId": c["documentId"], "filename": c["filename"],
                                   "collectionId": c["collectionId"], "chunkId": c["chunkId"],
                                   "seq": c["seq"], "snippet": c["text"][:160]}
                                  for i, c in enumerate(chunks, 1)]}
    if name == "kb.ask_history":
        return {"items": db.list_ask_logs(uid=0, limit=_int_arg(args.get("limit"), 10))}
    if name == "kb.add_document":
        cid = int(args["collectionId"])
        if not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        if args.get("url"):
            return _mcp_add_url_doc(db, cid, args)
        if not args.get("filename") or not args.get("content"):
            return {"error": "必须传 filename+content 或 url"}
        try:
            data = base64.b64decode(args["content"], validate=True)
        except Exception:  # noqa: BLE001 — 非法 base64 输入
            return {"error": "content 不是合法的 base64"}
        sha = hashlib_sha256(data)
        # 幂等
        for d in db.list_documents(collection_id=cid, limit=1000):
            if d["sha256"] == sha:
                return d
        doc_id = db.create_document(cid, args["filename"], args.get("contentType") or "", len(data), sha)
        # 存文件到 uploads/
        updir = os.path.join(DATA_DIR, "uploads")
        try:
            os.makedirs(updir, exist_ok=True)
            prefix = sha[:12]
            path = os.path.join(updir, "%s_%s" % (prefix, os.path.basename(args["filename"])))
            # 纵深防御：filename 来自远端 MCP 输入，确保不跳出 uploads/
            if os.path.realpath(path).startswith(os.path.realpath(updir) + os.sep) is False:
                return {"error": "文件名非法", "documentId": doc_id}
            with open(path, "wb") as f:
                f.write(data)
        except OSError as e:
            db.set_document_status(doc_id, "failed", error="写入文件失败: %s" % e)
            return {"error": "写入文件失败: %s" % e, "documentId": doc_id}
        db.set_document_status(doc_id, "queued")
        return db.get_document(doc_id)
    if name == "kb.reparse":
        doc_id = int(args["documentId"])
        if not db.get_document(doc_id):
            return {"error": "文档不存在", "documentId": doc_id}
        db.set_document_status(doc_id, "queued", error="")
        conn = db._conn()
        conn.execute("UPDATE documents SET note = ? WHERE id = ?", ("重新解析", doc_id))
        conn.commit()
        return {"documentId": doc_id, "status": "queued"}
    if name == "kb.knowledge_search":
        q = str(args.get("query") or "").strip()
        if not q:
            return {"error": "query 必填"}
        cid = args.get("collectionId")
        scope = [int(cid)] if cid else None
        return {"items": db.knowledge_search(q, uid_scope=scope, limit=int(args.get("limit", 10)))}
    if name == "kb.kg_query":
        cid = int(args["collectionId"])
        if not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        ent = str(args.get("entity") or "").strip()
        if ent:
            # 按实体名找节点（同库唯一），再取详情
            g = db.kg_graph(collection_id=cid, uid_scope=None, top=500)
            node = next((n for n in g["nodes"] if n["name"] == ent), None)
            if not node:
                return {"error": "实体不存在", "entity": ent, "collectionId": cid}
            return db.kg_entity(node["id"], uid_scope=None)
        return db.kg_graph(collection_id=cid, uid_scope=None, top=200)
    if name == "kb.redistill":
        n = 0
        for c in db.list_collections():
            for d in db.list_documents(collection_id=c["id"], limit=10000):
                if int(d.get("chunk_count") or 0) > 0 and db.requeue_document(d["id"]):
                    n += 1
        return {"queued": n}
    if name == "kb.distill_events":
        return event_distill.distill_events(db, get_setting=db.get_setting)
    if name == "kb.llm_test":
        return llm.ping(db.get_setting)
    if name in ("kb.list_sources", "kb.add_source", "kb.scan_source", "kb.fetch_url"):
        return _tool_sources(db, name, args)
    if "memory" in name or "memories" in name:
        return _tool_memories(db, name, args)
    if "thread" in name:
        return _tool_threads(db, name, args)
    if name in ("kb.list_users", "kb.list_members", "kb.add_member", "kb.remove_member"):
        return _tool_acl(db, name, args)
    if name in ("kb.report_event", "kb.feedback"):
        return _tool_events(db, name, args)
    return {"error": "未知工具", "tool": name}


def _tool_events(db: Database, name: str, args: dict):
    """v0.10 工作事件层 + 记忆反馈（MCP 显式工具）。"""
    if name == "kb.report_event":
        try:
            eid = db.add_event(0, str(args.get("sessionId") or ""), "mcp",
                               str(args.get("action") or ""), str(args.get("objectType") or ""),
                               str(args.get("objectRef") or ""),
                               int(args["collectionId"]) if args.get("collectionId") else None,
                               str(args.get("result") or "ok"), str(args.get("detail") or ""))
            return {"ok": True, "id": eid}
        except ValueError as e:
            return {"error": str(e)}
    if name == "kb.feedback":
        # 悬空引用宽容：记忆可能已删除，反馈本身仍有效（SET NULL 由外键处理，先显式置空避免 500）
        mid = args.get("memoryId")
        if mid and not db.get_memory(int(mid)):
            mid = None
        fid = db.add_feedback(0,
                              int(mid) if mid else None,
                              int(args["eventId"]) if args.get("eventId") else None,
                              bool(args.get("used")), bool(args.get("helpful")),
                              str(args.get("experiment") or ""), str(args.get("note") or ""))
        return {"ok": True, "id": fid}
    return {"error": "未知工具", "tool": name}


def _mcp_add_url_doc(db: Database, cid: int, args: dict):
    """MCP 侧单 URL 入库：先落副本再建行（与 server.add_url_document 同逻辑）。"""
    import time
    import webfetch
    url = str(args["url"]).strip()
    try:
        page = webfetch.fetch(url, allow_private=bool(args.get("allowPrivate", False)))
    except webfetch.WebError as e:
        return {"error": str(e), "url": url}
    content = "# %s\n\n来源：%s\n\n%s" % (page["title"] or page["url"], page["url"], page["text"])
    if len(content.strip()) < 30:
        return {"error": "页面未提取到正文", "url": page["url"]}
    sha = hashlib_sha256(content.encode("utf-8"))
    norm = webfetch.normalize_url(page["url"])
    for d in db.web_documents(cid):
        if d.get("source_url") == norm or d.get("source_path") == norm:
            path = webfetch.store_web_copy(DATA_DIR, norm, content)
            db.set_document_source_path(d["id"], path)
            db.set_document_sha(d["id"], sha, int(time.time()), len(content.encode("utf-8")))
            if d.get("status") != "queued":
                db.requeue_document(d["id"])
            return db.get_document(d["id"])
    path = webfetch.store_web_copy(DATA_DIR, norm, content)
    did = db.create_web_document(cid, webfetch._doc_name(page["title"], norm),
                                 len(content.encode("utf-8")), sha, norm, path)
    return db.get_document(did)


def hashlib_sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _send(obj: dict):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    db = Database(DATA_DIR)
    token = _ensure_token(db)
    print("runiu-kb MCP server ready (token=%s...)" % token[:8], file=sys.stderr)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue

        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params", {})

        if method == "initialize":
            _send({
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            })
        elif method == "notifications/initialized":
            pass  # no response needed
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})
            session_id = str((params.get("_meta") or {}).get("sessionId") or "")
            try:
                result = _handle_tool(db, tool_name, arguments)
                _report_tool_event(db, tool_name, arguments, True, session_id)
                _send({
                    "jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]},
                })
            except Exception as e:  # noqa: BLE001
                _report_tool_event(db, tool_name, arguments, False, session_id)
                _send({
                    "jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": json.dumps({"error": str(e)})}], "isError": True},
                })
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found: %s" % method}})


if __name__ == "__main__":
    main()