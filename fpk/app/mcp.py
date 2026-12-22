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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from database import Database  # noqa: E402
import search as searchmod  # noqa: E402
import auth  # noqa: E402

APP_DEST = os.environ.get("TRIM_APPDEST", os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("TRIM_PKGVAR") or os.path.join(APP_DEST, "var")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "runiu-kb", "version": "0.1.0"}

TOOLS = [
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
        "description": "全文检索（FTS5）+ 可选语义检索",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词"},
                "collectionId": {"type": "integer", "description": "限定知识库（可选）"},
                "limit": {"type": "integer", "description": "最大条数，默认 20"},
                "semantic": {"type": "boolean", "description": "是否语义检索，默认 true"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "kb.add_document",
        "description": "上传文档（base64 content），入解析队列",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectionId": {"type": "integer", "description": "知识库 ID"},
                "filename": {"type": "string", "description": "文件名"},
                "content": {"type": "string", "description": "文件内容 base64"},
                "contentType": {"type": "string", "description": "MIME 类型（可选）"},
            },
            "required": ["collectionId", "filename", "content"],
        },
    },
]


def _ensure_token(db: Database) -> str:
    """确保有默认 token（供远端接入/CLI/MCP 使用）。"""
    return auth.ensure_default_token(db)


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
        return searchmod.search(db, args["query"],
                                collection_id=int(args["collectionId"]) if args.get("collectionId") else None,
                                limit=int(args.get("limit", 20)),
                                semantic=bool(args.get("semantic", True)))
    if name == "kb.add_document":
        cid = int(args["collectionId"])
        if not db.get_collection(cid):
            return {"error": "知识库不存在", "collectionId": cid}
        data = base64.b64decode(args["content"])
        sha = hashlib_sha256(data)
        # 幂等
        for d in db.list_documents(collection_id=cid, limit=1000):
            if d["sha256"] == sha:
                return d
        doc_id = db.create_document(cid, args["filename"], args.get("contentType") or "", len(data), sha)
        # 存文件到 uploads/
        updir = os.path.join(DATA_DIR, "uploads")
        os.makedirs(updir, exist_ok=True)
        prefix = sha[:12]
        path = os.path.join(updir, "%s_%s" % (prefix, os.path.basename(args["filename"])))
        with open(path, "wb") as f:
            f.write(data)
        db.set_document_status(doc_id, "queued")
        return db.get_document(doc_id)
    return {"error": "未知工具", "tool": name}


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
            try:
                result = _handle_tool(db, tool_name, arguments)
                _send({
                    "jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]},
                })
            except Exception as e:  # noqa: BLE001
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