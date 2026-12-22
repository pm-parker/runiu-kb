#!/usr/bin/env python3
"""儒牛知识库 · CLI（纯标准库）。

走 unix socket + Bearer token（与 server.py 同一套认证）。
用法：
  runiu-kb health                          # 服务健康
  runiu-kb collections                     # 知识库列表
  runiu-kb documents [--collection ID]     # 文档列表
  runiu-kb search QUERY [--limit N]        # 检索
  runiu-kb add FILE [--collection ID]      # 上传文档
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
        cid = ""
        if "--collection" in argv:
            cid = "?collectionId=%s" % argv[argv.index("--collection") + 1]
        print(_fmt(_request("GET", "/api/documents" + cid)))
    elif cmd == "search":
        if len(argv) < 2:
            print("用法: runiu-kb search QUERY [--limit N]", file=sys.stderr)
            return 1
        q = argv[1]
        limit = "20"
        if "--limit" in argv:
            limit = argv[argv.index("--limit") + 1]
        from urllib.parse import quote
        print(_fmt(_request("GET", "/api/search?q=%s&limit=%s" % (quote(q), limit))))
    elif cmd == "add":
        if len(argv) < 2:
            print("用法: runiu-kb add FILE [--collection ID]", file=sys.stderr)
            return 1
        path = argv[1]
        cid = 1
        if "--collection" in argv:
            cid = int(argv[argv.index("--collection") + 1])
        with open(path, "rb") as f:
            data = f.read()
        body = {
            "collectionId": cid,
            "filename": os.path.basename(path),
            "content": base64.b64encode(data).decode("ascii"),
        }
        print(_fmt(_request("POST", "/api/documents", body)))
    elif cmd == "token":
        print(_fmt(_request("GET", "/api/tokens")))
    else:
        print("未知命令: %s" % cmd, file=sys.stderr)
        print(__doc__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))