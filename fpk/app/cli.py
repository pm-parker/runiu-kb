#!/usr/bin/env python3
"""儒牛知识库 · CLI（纯标准库）。

走 unix socket + Bearer token（与 server.py 同一套认证）。
用法：
  runiu-kb health                          # 服务健康
  runiu-kb collections                     # 知识库列表
  runiu-kb documents [--collection ID]     # 文档列表
  runiu-kb search QUERY [--limit N]        # 检索
  runiu-kb ask QUESTION [--collection ID] [--topk N]   # RAG 问答（附引用角标）
  runiu-kb ask-history [--limit N]         # 问答历史
  runiu-kb add FILE [--collection ID]      # 上传文档（支持 PDF/Word/PPT/Excel/EPUB/图片/文本）
  runiu-kb fetch URL [--allow-private]     # 预览网页正文提取（不入库）
  runiu-kb web-add URL [--collection ID] [--allow-private]   # 单网页直接入库
  runiu-kb reparse DOC_ID                  # 重新解析（OCR/解析器变更后）
  runiu-kb folders                        # 已授权目录
  runiu-kb sources                        # 抓取源列表
  runiu-kb source-add --path DIR --collection ID [--label L] [--interval SEC] [--no-recursive] [--exclude GLOBS]
  runiu-kb source-add --url URL --collection ID [--depth 0..2] [--max-pages N] [--allow-private] [--label L] [--interval SEC] [--exclude GLOBS]
  runiu-kb source-scan SRC_ID             # 立即增量扫描
  runiu-kb memories [--kind fact|preference|note] [--collection ID]
  runiu-kb memory-add "内容" [--kind K] [--collection ID]
  runiu-kb memory-del MEM_ID
  runiu-kb threads                        # 会话列表
  runiu-kb thread-save --role user|assistant --content "..." [--thread ID] [--title T]
  runiu-kb token                           # 签发/查看 API token

环境变量：
  RUNIUKB_SOCKET   unix socket 路径（默认 $TRIM_APPDEST/app.sock）
  RUNIUKB_TOKEN    Bearer token（默认自动读库签发）
  TRIM_APPDEST     包目录
  TRIM_PKGVAR      数据目录
"""
import base64
import json
import os
import sys
import urllib.request

APP_DEST = os.environ.get("TRIM_APPDEST", os.path.dirname(os.path.abspath(__file__)))
SOCKET_PATH = os.environ.get("RUNIUKB_SOCKET", os.path.join(APP_DEST, "app.sock"))
DATA_DIR = os.environ.get("TRIM_PKGVAR") or os.path.join(APP_DEST, "var")


def _token() -> str:
    tok = os.environ.get("RUNIUKB_TOKEN", "").strip()
    if tok:
        return tok
    # 自动读库签发默认 token
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from database import Database
    import auth
    db = Database(DATA_DIR)
    return auth.ensure_default_token(db)


def _request(method: str, path: str, body: dict | None = None) -> dict:
    """经 unix socket 发 HTTP 请求。"""
    import socket as _socket
    import http.client

    class UnixHTTPConnection(http.client.HTTPConnection):
        def __init__(self, socket_path):
            super().__init__("localhost")
            self._socket_path = socket_path

        def connect(self):
            s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            s.connect(self._socket_path)
            self.sock = s

    conn = UnixHTTPConnection(SOCKET_PATH)
    headers = {"Authorization": "Bearer %s" % _token(), "Content-Type": "application/json"}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    conn.close()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"_raw": raw, "_status": resp.status}


def _fmt(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _arg(argv: list[str], flag: str, default: str = "") -> str:
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else default


def _qs(**params) -> str:
    from urllib.parse import urlencode
    return "?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})


def _int_or(v, default: int = 0) -> int:
    """宽松转 int（CLI 参数容错）。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 1
    cmd = argv[0]

    if cmd == "health":
        print(_fmt(_request("GET", "/api/health")))
    elif cmd == "collections":
        print(_fmt(_request("GET", "/api/collections")))
    elif cmd == "documents":
        print(_fmt(_request("GET", "/api/documents" + _qs(collectionId=_arg(argv, "--collection"),
                                                           status=_arg(argv, "--status"), limit=_arg(argv, "--limit")))))
    elif cmd == "search":
        if len(argv) < 2:
            print("用法: runiu-kb search QUERY [--limit N] [--collection ID] [--no-knowledge]", file=sys.stderr)
            return 1
        qs = _qs(q=argv[1], limit=_arg(argv, "--limit", "20"),
                 collectionId=_arg(argv, "--collection"))
        if "--no-knowledge" in argv:
            qs += "&knowledge=0"
        print(_fmt(_request("GET", "/api/search" + qs)))
    elif cmd == "ask":
        if len(argv) < 2:
            print("用法: runiu-kb ask QUESTION [--collection ID ...] [--topk N]", file=sys.stderr)
            return 1
        cols = []
        for i, a in enumerate(argv):
            if a == "--collection" and i + 1 < len(argv):
                cols.append(argv[i + 1])
        body = {"question": argv[1], "collectionIds": [_int_or(c) for c in cols if str(c).isdigit()]}
        tk = _arg(argv, "--topk")
        if tk:
            body["topK"] = _int_or(tk)
        out = _request("POST", "/api/ask", body)
        if out.get("degraded"):
            print("[检索摘要模式]" + out.get("reason", ""))
        elif out.get("answer"):
            print(out["answer"])
            print()
            print("模型：%s · %s ms" % (out.get("model", ""), out.get("tookMs", "")))
        elif out.get("noResult"):
            print("资料中未找到相关内容")
        for c in out.get("citations", []):
            print("  [%s] %s · 文档 %s 分块 %s" % (c.get("n"), c.get("filename"), c.get("documentId"), c.get("seq")))
            print("        %s" % (c.get("snippet", "")[:100]))
    elif cmd == "ask-history":
        print(_fmt(_request("GET", "/api/ask/history" + _qs(limit=_arg(argv, "--limit", "10")))))
    elif cmd == "knowledge":
        print(_fmt(_request("GET", "/api/knowledge" + _qs(collectionId=_arg(argv, "--collection"),
                                                          kind=_arg(argv, "--kind"), limit=_arg(argv, "--limit", "50")))))
    elif cmd == "kg":
        ent = _arg(argv, "--entity")
        if ent:
            print(_fmt(_request("GET", "/api/kg/entity/" + ent)))
        else:
            print(_fmt(_request("GET", "/api/kg/graph" + _qs(collectionId=_arg(argv, "--collection"),
                                                             limit=_arg(argv, "--limit", "60")))))
    elif cmd == "batch-add":
        paths = [a for a in argv[1:] if not a.startswith("--")]
        if not paths:
            print("用法: runiu-kb batch-add PATH [PATH...] --collection ID [--no-recursive]", file=sys.stderr)
            return 1
        print(_fmt(_request("POST", "/api/batch/sources",
                            {"paths": paths, "collectionId": int(_arg(argv, "--collection", "1")),
                             "recursive": "--no-recursive" not in argv})))
    elif cmd == "add":
        if len(argv) < 2:
            print("用法: runiu-kb add FILE [--collection ID]", file=sys.stderr)
            return 1
        path = argv[1]
        cid = int(_arg(argv, "--collection", "1"))
        if not os.path.isfile(path):
            print("文件不存在: %s" % path, file=sys.stderr)
            return 1
        with open(path, "rb") as f:
            data = f.read()
        print(_fmt(_request("POST", "/api/documents", {
            "collectionId": cid, "filename": os.path.basename(path),
            "content": base64.b64encode(data).decode("ascii")})))
    elif cmd == "fetch":
        if len(argv) < 2:
            print("用法: runiu-kb fetch URL [--allow-private]", file=sys.stderr)
            return 1
        print(_fmt(_request("POST", "/api/fetch", {
            "url": argv[1], "allowPrivate": "--allow-private" in argv})))
    elif cmd == "web-add":
        if len(argv) < 2:
            print("用法: runiu-kb web-add URL [--collection ID] [--allow-private]", file=sys.stderr)
            return 1
        cid = int(_arg(argv, "--collection", "1"))
        print(_fmt(_request("POST", "/api/documents", {
            "collectionId": cid, "url": argv[1], "allowPrivate": "--allow-private" in argv})))
    elif cmd == "reparse":
        if len(argv) < 2:
            print("用法: runiu-kb reparse DOC_ID", file=sys.stderr)
            return 1
        print(_fmt(_request("POST", "/api/documents/%s/reparse" % int(argv[1]))))
    elif cmd == "redistill":
        print(_fmt(_request("POST", "/api/ai/redistill")))
    elif cmd == "distill-events":
        print(_fmt(_request("POST", "/api/ai/distill-events")))
    elif cmd == "llm-test":
        print(_fmt(_request("POST", "/api/llm/test")))
    elif cmd == "folders":
        print(_fmt(_request("GET", "/api/folders")))
    elif cmd == "sources":
        print(_fmt(_request("GET", "/api/sources" + _qs(collectionId=_arg(argv, "--collection")))))
    elif cmd == "source-add":
        path, url, cid = _arg(argv, "--path"), _arg(argv, "--url"), _arg(argv, "--collection")
        if (not path and not url) or not cid:
            print("用法: runiu-kb source-add (--path DIR | --url URL) --collection ID [--label L] [--interval SEC]", file=sys.stderr)
            return 1
        if url:
            body = {
                "collectionId": int(cid), "kind": "web", "url": url, "label": _arg(argv, "--label"),
                "intervalSec": int(_arg(argv, "--interval", "0")),
                "depth": int(_arg(argv, "--depth", "1")),
                "maxPages": int(_arg(argv, "--max-pages", "30")),
                "allowPrivate": "--allow-private" in argv,
                "excludeGlob": _arg(argv, "--exclude", ""),
            }
        else:
            body = {
                "collectionId": int(cid), "kind": "folder", "path": path, "label": _arg(argv, "--label"),
                "intervalSec": int(_arg(argv, "--interval", "3600")), "recursive": 0 if "--no-recursive" in argv else 1,
                "excludeGlob": _arg(argv, "--exclude", ""),
            }
        print(_fmt(_request("POST", "/api/sources", body)))
    elif cmd == "source-scan":
        if len(argv) < 2:
            print("用法: runiu-kb source-scan SRC_ID", file=sys.stderr)
            return 1
        print(_fmt(_request("POST", "/api/sources/%s/scan" % int(argv[1]))))
    elif cmd == "memories":
        print(_fmt(_request("GET", "/api/memories" + _qs(kind=_arg(argv, "--kind"), collectionId=_arg(argv, "--collection")))))
    elif cmd == "memory-add":
        if len(argv) < 2:
            print("用法: runiu-kb memory-add \"内容\" [--kind K] [--collection ID]", file=sys.stderr)
            return 1
        cid = _arg(argv, "--collection")
        print(_fmt(_request("POST", "/api/memories", {
            "content": argv[1], "kind": _arg(argv, "--kind", "fact"), "collectionId": int(cid) if cid else None})))
    elif cmd == "memory-del":
        if len(argv) < 2:
            print("用法: runiu-kb memory-del MEM_ID", file=sys.stderr)
            return 1
        print(_fmt(_request("DELETE", "/api/memories/%s" % int(argv[1]))))
    elif cmd == "event":
        if len(argv) < 2:
            print("用法: runiu-kb event ACTION [--object-type T] [--object-ref R] [--session S] [--collection ID] [--result ok|error] [--detail D]", file=sys.stderr)
            return 1
        cid = _arg(argv, "--collection")
        print(_fmt(_request("POST", "/api/events", {
            "action": argv[1], "objectType": _arg(argv, "--object-type"),
            "objectRef": _arg(argv, "--object-ref"), "sessionId": _arg(argv, "--session"),
            "collectionId": int(cid) if cid else None,
            "result": _arg(argv, "--result", "ok"), "detail": _arg(argv, "--detail"),
            "channel": "cli"})))
    elif cmd == "events":
        print(_fmt(_request("GET", "/api/events" + _qs(
            action=_arg(argv, "--action"), sessionId=_arg(argv, "--session"),
            collectionId=_arg(argv, "--collection"), limit=_arg(argv, "--limit", "30")))))
    elif cmd == "event-stats":
        print(_fmt(_request("GET", "/api/events/stats" + _qs(days=_arg(argv, "--days", "30")))))
    elif cmd == "feedback":
        used, helpful = _arg(argv, "--used", "1"), _arg(argv, "--helpful", "1")
        if used not in ("0", "1") or helpful not in ("0", "1"):
            print("用法: runiu-kb feedback --used 1|0 --helpful 1|0 [--memory ID] [--experiment TAG] [--note N]", file=sys.stderr)
            return 1
        mid = _arg(argv, "--memory")
        print(_fmt(_request("POST", "/api/feedback", {
            "memoryId": int(mid) if mid else None, "used": used == "1", "helpful": helpful == "1",
            "experiment": _arg(argv, "--experiment"), "note": _arg(argv, "--note")})))
    elif cmd == "feedback-stats":
        print(_fmt(_request("GET", "/api/feedback/stats" + _qs(experiment=_arg(argv, "--experiment")))))
    elif cmd == "threads":
        print(_fmt(_request("GET", "/api/threads" + _qs(collectionId=_arg(argv, "--collection")))))
    elif cmd == "thread-save":
        role, content = _arg(argv, "--role"), _arg(argv, "--content")
        if role not in ("user", "assistant", "system") or not content:
            print("用法: runiu-kb thread-save --role user|assistant --content \"...\" [--thread ID] [--title T] [--collection ID]", file=sys.stderr)
            return 1
        tid, cid = _arg(argv, "--thread"), _arg(argv, "--collection")
        body = {"role": role, "content": content}
        if tid:
            path = "/api/threads/%s/messages" % int(tid)
        else:
            path = "/api/threads"
            body = {"role": role, "content": content, "title": _arg(argv, "--title"),
                    "collectionId": int(cid) if cid else None}
        print(_fmt(_request("POST", path, body)))
    elif cmd == "token":
        print(_fmt(_request("GET", "/api/tokens")))
    elif cmd == "me":
        print(_fmt(_request("GET", "/api/users/me")))
    elif cmd == "users":
        print(_fmt(_request("GET", "/api/users")))
    elif cmd == "user-set":
        # user-set UID --role R | --disabled 0/1
        if len(argv) < 2:
            print("用法: runiu-kb user-set UID --role owner|admin|member [--disabled 0|1]", file=sys.stderr)
            return 1
        body = {}
        if _arg(argv, "--role"):
            body["role"] = _arg(argv, "--role")
        if _arg(argv, "--disabled") in ("0", "1"):
            body["disabled"] = _arg(argv, "--disabled") == "1"
        if not body:
            print("至少指定 --role 或 --disabled", file=sys.stderr)
            return 1
        print(_fmt(_request("PATCH", "/api/users/%s" % int(argv[1]), body)))
    elif cmd == "members":
        cid = _arg(argv, "--collection")
        if not cid:
            print("用法: runiu-kb members --collection ID", file=sys.stderr)
            return 1
        print(_fmt(_request("GET", "/api/collections/%s/members" % int(cid))))
    elif cmd == "member-add":
        cid, uid = _arg(argv, "--collection"), _arg(argv, "--uid")
        if not cid or not uid:
            print("用法: runiu-kb member-add --collection ID --uid UID [--role reader|editor|admin]", file=sys.stderr)
            return 1
        print(_fmt(_request("POST", "/api/collections/%s/members" % int(cid),
                           {"uid": int(uid), "role": _arg(argv, "--role", "reader")})))
    elif cmd == "member-del":
        cid, uid = _arg(argv, "--collection"), _arg(argv, "--uid")
        if not cid or not uid:
            print("用法: runiu-kb member-del --collection ID --uid UID", file=sys.stderr)
            return 1
        print(_fmt(_request("DELETE", "/api/collections/%s/members?uid=%s" % (int(cid), int(uid)))))
    else:
        print("未知命令: %s" % cmd, file=sys.stderr)
        print(__doc__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))