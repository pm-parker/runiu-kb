#!/usr/bin/env python3
"""儒牛知识库 · 服务端（纯标准库）。

架构约束（对齐飞牛原生 FPK 红线 + runiu-security 范式）：
- 只监听 unix socket（$TRIM_APPDEST/app.sock），零 TCP 端口，经飞牛统一网关访问
- 非 root：启动期校验 euid≠0、数据目录在数据卷
- 纯标准库：http.server + sqlite3 + urllib，零 pip 依赖
- 数据目录：$TRIM_PKGVAR（飞牛数据卷）或包内 var/
- 认证：Bearer token 或飞牛网关 X-Trim-Userid（见 auth.py）
"""
import atexit
import hashlib
import json
import os
import signal
import socket
import sys
import threading
import time
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingMixIn, UnixStreamServer
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auth  # noqa: E402
import embedder  # noqa: E402
import fnos_api  # noqa: E402
import ingest  # noqa: E402
import ocr  # noqa: E402
import search as searchmod  # noqa: E402
from database import Database  # noqa: E402

APP_DEST = os.environ.get("TRIM_APPDEST", os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("TRIM_PKGVAR") or os.path.join(APP_DEST, "var")
SOCKET_PATH = os.environ.get("RUNIUKB_SOCKET", os.path.join(APP_DEST, "app.sock"))
UI_DIR = os.path.join(APP_DEST, "ui")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")

MAX_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MiB


def _pkg_version() -> str:
    try:
        with open(os.path.join(APP_DEST, "VERSION"), encoding="utf-8") as fh:
            v = fh.read().strip()
            return v or "unknown"
    except OSError:
        return "unknown"


def _pkg_build_time():
    try:
        with open(os.path.join(APP_DEST, "BUILD_TIME"), encoding="utf-8") as fh:
            v = fh.read().strip()
            return v or None
    except OSError:
        return None


# ------------------------------------------------------------------ 全局单例
_lock = threading.RLock()
_db = Database(DATA_DIR)
_queue = ingest.IngestQueue(_db, DATA_DIR)
_default_token = ""


def _init():
    global _default_token
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
    except OSError as e:
        raise RuntimeError("无法创建数据目录：%r" % e) from e
    _default_token = auth.ensure_default_token(_db)
    _queue.start()


_init()
atexit.register(_db.close)


# ------------------------------------------------------------------ 业务函数（契约层复用）
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _save_upload(data: bytes, filename: str, sha: str) -> str:
    """存上传文件到 uploads/，返回路径。文件名做安全清洗。"""
    safe = os.path.basename(filename.replace("\\", "/")) or "untitled"
    # 去控制字符与路径分隔
    safe = "".join(c for c in safe if c.isprintable() and c not in "/\\")
    if not safe:
        safe = "untitled"
    prefix = sha[:12]
    path = os.path.join(UPLOAD_DIR, "%s_%s" % (prefix, safe))
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError as e:
        raise ApiError("UPLOAD_FAILED", "保存上传文件失败：%r" % e, 500) from e
    return path


def _content_type(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    ct = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".html": "text/html", ".htm": "text/html",
        ".md": "text/markdown", ".txt": "text/plain",
        ".json": "application/json", ".csv": "text/csv",
    }.get(ext)
    if ct:
        return ct
    if ext in ocr.IMAGE_MIME:
        return ocr.IMAGE_MIME[ext]
    return "application/octet-stream"


# ------------------------------------------------------------------ collections
def list_collections():
    return _db.list_collections()


def create_collection(body: dict):
    name = (body.get("name") or "").strip()
    if not name:
        raise ApiError("VALIDATION", "name 必填", 422)
    if len(name) > 200:
        raise ApiError("VALIDATION", "name 过长（≤200）", 422)
    cid = _db.create_collection(name, body.get("description") or "")
    return _db.get_collection(cid), 201


def get_collection(cid: int):
    c = _db.get_collection(cid)
    if not c:
        raise ApiError("COLLECTION_NOT_FOUND", "知识库不存在", 404, collectionId=cid)
    return c


def patch_collection(cid: int, body: dict):
    if not _db.update_collection(cid, body.get("name"), body.get("description")):
        raise ApiError("VALIDATION", "无可更新字段", 422)
    return _db.get_collection(cid)


def delete_collection(cid: int):
    if not _db.get_collection(cid):
        raise ApiError("COLLECTION_NOT_FOUND", "知识库不存在", 404, collectionId=cid)
    _db.delete_collection(cid)


# ------------------------------------------------------------------ documents
def list_documents(q: dict):
    cid = q.get("collectionId")
    cid = int(cid) if cid else None
    return {
        "items": _db.list_documents(collection_id=cid, status=q.get("status"),
                                    limit=int(q.get("limit", 200)), offset=int(q.get("offset", 0))),
    }


def get_document(doc_id: int):
    d = _db.get_document(doc_id)
    if not d:
        raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
    return d


def delete_document(doc_id: int):
    d = _db.get_document(doc_id)
    if not d:
        raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
    _db.delete_document(doc_id)
    _remove_upload_file(d)


def _remove_upload_file(d: dict):
    """删除文档时同步清理 uploads/ 原文件（找不到就静默）。"""
    sha = d.get("sha256") or ""
    safe = "".join(c for c in (d.get("filename") or "") if c.isprintable() and c not in "/\\") or "untitled"
    for path in (os.path.join(UPLOAD_DIR, "%s_%s" % (sha[:12], safe)), os.path.join(UPLOAD_DIR, safe)):
        try:
            os.remove(path)
            return
        except OSError:
            continue


def reparse_document(doc_id: int):
    """重新解析：重置为 queued，队列重跑（解析器升级 / 配了 OCR 后重试扫描版）。"""
    d = _db.get_document(doc_id)
    if not d:
        raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
    if d["status"] == "queued":
        return d, 200
    if not _db.requeue_document(doc_id):
        raise ApiError("CONFLICT", "文档状态不允许重新解析", 409, documentId=doc_id)
    _queue.kick()
    return _db.get_document(doc_id), 202


def document_chunks(doc_id: int, q: dict):
    d = _db.get_document(doc_id)
    if not d:
        raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
    return {"items": _db.list_chunks(doc_id, limit=int(q.get("limit", 100)))}


def upload_document(body: dict):
    """body: {collectionId, filename, content(base64), contentType}。
    也支持 multipart（见 Handler._read_multipart）。"""
    cid = body.get("collectionId")
    try:
        cid = int(cid) if cid is not None else None
    except (TypeError, ValueError):
        cid = None
    if cid is None or not _db.get_collection(cid):
        raise ApiError("VALIDATION", "collectionId 必填且知识库须存在", 422)
    filename = (body.get("filename") or "").strip()
    if not filename:
        raise ApiError("VALIDATION", "filename 必填", 422)
    import base64
    data_b64 = body.get("content") or ""
    if not data_b64:
        raise ApiError("VALIDATION", "content 必填（base64）", 422)
    try:
        data = base64.b64decode(data_b64)
    except (ValueError, TypeError) as e:
        raise ApiError("VALIDATION", "content base64 解码失败：%r" % e, 422) from e
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError("VALIDATION", "文件超过 64 MiB 上限", 422)
    sha = _sha256(data)
    # 幂等：同 collection + 同 sha 已存在则直接返回
    for d in _db.list_documents(collection_id=cid, limit=1000):
        if d["sha256"] == sha:
            return d, 200
    _save_upload(data, filename, sha)
    doc_id = _db.create_document(cid, filename, body.get("contentType") or _content_type(filename),
                                 len(data), sha)
    _queue.kick()
    return _db.get_document(doc_id), 202


# ------------------------------------------------------------------ search
def do_search(q: dict):
    query = q.get("q") or ""
    cid = q.get("collectionId")
    cid = int(cid) if cid else None
    limit = int(q.get("limit", 20))
    semantic = q.get("semantic", "1") != "0"
    return searchmod.search(_db, query, collection_id=cid, limit=limit, semantic=semantic)


# ------------------------------------------------------------------ settings / embedding
def get_settings():
    s = _db.all_settings()
    return {
        "embedBaseUrl": s.get("embed_base_url", ""),
        "embedModel": s.get("embed_model", ""),
        "embedApiKey": "***" if s.get("embed_api_key") else "",
        "embedDim": int(s.get("embed_dim", 0) or 0),
        "semanticEnabled": embedder.configured(_db.get_setting),
        "ocrBaseUrl": s.get("ocr_base_url", ""),
        "ocrApiKey": "***" if s.get("ocr_api_key") else "",
        "ocrEnabled": ocr.configured(_db.get_setting),
    }


def put_settings(body: dict):
    if "embedBaseUrl" in body:
        _db.set_setting("embed_base_url", str(body.get("embedBaseUrl") or "").strip())
    if "embedModel" in body:
        _db.set_setting("embed_model", str(body.get("embedModel") or "").strip())
    if "embedApiKey" in body and body["embedApiKey"]:
        _db.set_setting("embed_api_key", str(body["embedApiKey"]).strip())
    if "embedDim" in body:
        try:
            _db.set_setting("embed_dim", str(int(body["embedDim"])))
        except (TypeError, ValueError):
            pass
    if "ocrBaseUrl" in body:
        url = str(body.get("ocrBaseUrl") or "").strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            raise ApiError("VALIDATION", "OCR 地址必须以 http:// 或 https:// 开头", 422)
        _db.set_setting("ocr_base_url", url)
    if "ocrApiKey" in body:
        # 空字符串表示清除
        _db.set_setting("ocr_api_key", str(body.get("ocrApiKey") or "").strip())
    return get_settings()


def test_embedding():
    return embedder.test_connection(_db.get_setting)


def test_ocr():
    return ocr.test_connection(_db.get_setting)


# ------------------------------------------------------------------ tokens
def list_tokens():
    return {"items": _db.list_tokens()}


def create_token(body: dict):
    label = (body.get("label") or "").strip()
    token = auth.issue_token(_db, label)
    return {"token": token, "label": label}, 201


def delete_token(tid: int):
    _db.delete_token(tid)


# ------------------------------------------------------------------ overview / health
def overview():
    return {
        "collections": _db.count_collections(),
        "documents": _db.count_documents(),
        "readyDocuments": _db.count_documents("ready"),
        "queuedDocuments": _db.count_documents("queued"),
        "failedDocuments": _db.count_documents("failed"),
        "queue": _queue.status(),
        "semanticEnabled": embedder.configured(_db.get_setting),
        "ocrEnabled": ocr.configured(_db.get_setting),
        "version": _pkg_version(),
        "buildTime": _pkg_build_time(),
    }


def health():
    return {
        "status": "ok",
        "service": "runiu-kb",
        "version": _pkg_version(),
        "sqlite": {"version": sqlite_version(), "fts5": fts5_available()},
        "dataDir": DATA_DIR,
        "collections": _db.count_collections(),
        "documents": _db.count_documents(),
        "readyDocuments": _db.count_documents("ready"),
        "ocr": {"enabled": ocr.configured(_db.get_setting)},
        "queue": _queue.status(),
    }


def sqlite_version() -> str:
    import sqlite3
    return sqlite3.sqlite_version


def fts5_available() -> bool:
    try:
        conn = _db._conn()
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE _fts5_probe")
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ 错误类型
class ApiError(Exception):
    def __init__(self, code, message, http=400, **fields):
        super().__init__(message)
        self.code, self.message, self.http, self.fields = code, message, http, fields


# ------------------------------------------------------------------ HTTP Handler
class Handler(BaseHTTPRequestHandler):
    server_version = "runiu-kb/" + _pkg_version()
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 120

    _PREFIXES = tuple(f"/app/{n}" for n in {
        os.environ.get("TRIM_APPNAME") or "runiu-kb",
        "runiu-kb",
    })

    @classmethod
    def _norm_path(cls, raw: str) -> str:
        p = urlparse(raw).path or "/"
        p = unquote(p)
        for pre in cls._PREFIXES:
            if p == pre:
                return "/"
            if p.startswith(pre + "/"):
                return p[len(pre):] or "/"
        return p

    def log_message(self, format, *args):  # noqa: A002
        pass

    def _uid(self):
        v = self.headers.get("X-Trim-Userid") or self.headers.get("X-Trim-Uid") or ""
        try:
            return int(v) if v else None
        except ValueError:
            return None

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype.startswith("application/json"):
            cc = "no-store"
        elif "text/html" in ctype:
            cc = "no-cache"
        else:
            cc = "public, max-age=604800, immutable"
        self.send_header("Cache-Control", cc)
        self.send_header("X-Content-Type-Options", "nosniff")
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _json(self, obj, code=200):
        self._send(code, obj)

    def _read_body(self):
        """统一读请求体一次。返回 (raw_bytes, ctype)。multipart 时 _read_multipart 复用 raw。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return b"", ""
        ctype = self.headers.get("Content-Type") or ""
        try:
            raw = self.rfile.read(n)
        except OSError:
            return b"", ctype
        return raw, ctype

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 2 * 1024 * 1024:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _read_multipart(self, raw: bytes, ctype: str):
        """解析 multipart/form-data 上传。返回 {filename, contentType, data}。raw/ctype 由 _read_body 传入。"""
        if "multipart/form-data" not in ctype:
            return None
        if not raw:
            return None
        # 简化解析：找 boundary
        bm = ctype.find("boundary=")
        if bm < 0:
            return None
        boundary = ctype[bm + 9:].strip().strip('"').encode("utf-8")
        parts = raw.split(b"--" + boundary)
        for part in parts:
            if b"filename=" not in part:
                continue
            head, _, body = part.partition(b"\r\n\r\n")
            if body.endswith(b"\r\n"):
                body = body[:-2]
            # filename
            fm = head.decode("utf-8", "replace")
            fname = ""
            fctype = "application/octet-stream"
            for line in fm.split("\r\n"):
                if line.lower().startswith("content-disposition"):
                    for kv in line.split(";"):
                        kv = kv.strip()
                        if kv.startswith("filename="):
                            fname = kv[9:].strip().strip('"')
                elif line.lower().startswith("content-type"):
                    fctype = line.split(":", 1)[1].strip()
            if fname:
                return {"filename": fname, "contentType": fctype, "data": body}
        return None

    def handle(self):
        try:
            super().handle()
        except OSError:
            self.close_connection = True

    # ---------------- 路由 ----------------
    def _dispatch(self, method):
        path = self._norm_path(self.path)
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}

        # 认证（/api/health 免认证：探活端点，对齐喵喵知识库语义）
        hdrs = {k.lower(): v for k, v in self.headers.items()}
        ok, uid, reason = auth.check_auth(_db, hdrs)
        if not ok and path.startswith("/api/") and path != "/api/health":
            self._json({"error": {"code": "UNAUTHORIZED", "message": reason}}, HTTPStatus.UNAUTHORIZED)
            return

        # API 路由
        if path.startswith("/api/"):
            self._api(method, path[5:].strip("/").split("/"), q, uid)
            return

        # 静态文件（UI）
        self._serve_static(path)

    def _api(self, method, seg, q, uid):
        r0 = seg[0] if seg else ""
        r1 = seg[1] if len(seg) > 1 else ""
        r2 = seg[2] if len(seg) > 2 else ""
        # 统一读一次 body（multipart 和 JSON 共用，避免读两次阻塞）
        raw_body, ctype = self._read_body() if method in ("POST", "PUT", "PATCH", "DELETE") else (b"", "")
        if "multipart/form-data" in ctype:
            body = {}
        else:
            try:
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (ValueError, UnicodeDecodeError):
                body = {}

        try:
            if r0 == "health" and method == "GET":
                return self._json(health())
            if r0 == "overview" and method == "GET":
                return self._json(overview())

            if r0 == "collections":
                if not r1 and method == "GET":
                    return self._json({"items": list_collections()})
                if not r1 and method == "POST":
                    out, code = create_collection(body)
                    return self._json(out, code)
                if r1 and not r2:
                    cid = int(r1)
                    if method == "GET":
                        return self._json(get_collection(cid))
                    if method == "PATCH":
                        return self._json(patch_collection(cid, body))
                    if method == "DELETE":
                        delete_collection(cid)
                        return self._json({"ok": True})
                if r1 and r2 == "documents" and method == "GET":
                    q["collectionId"] = r1
                    return self._json(list_documents(q))

            if r0 == "documents":
                if not r1 and method == "GET":
                    return self._json(list_documents(q))
                if not r1 and method == "POST":
                    # multipart 上传 或 JSON base64 上传
                    mp = self._read_multipart(raw_body, ctype)
                    if mp:
                        import base64
                        body = {"collectionId": q.get("collectionId"),
                                "filename": mp["filename"],
                                "contentType": mp["contentType"],
                                "content": base64.b64encode(mp["data"]).decode("ascii")}
                    out, code = upload_document(body)
                    return self._json(out, code)
                if r1 and not r2:
                    doc_id = int(r1)
                    if method == "GET":
                        return self._json(get_document(doc_id))
                    if method == "DELETE":
                        delete_document(doc_id)
                        return self._json({"ok": True})
                if r1 and r2 == "chunks" and method == "GET":
                    return self._json(document_chunks(int(r1), q))
                if r1 and r2 == "reparse" and method == "POST":
                    out, code = reparse_document(int(r1))
                    return self._json(out, code)

            if r0 == "search" and method == "GET":
                return self._json(do_search(q))

            if r0 == "settings":
                if method == "GET":
                    return self._json(get_settings())
                if method == "PUT":
                    return self._json(put_settings(body))

            if r0 == "embedding" and r1 == "test" and method == "POST":
                return self._json(test_embedding())

            if r0 == "ocr" and r1 == "test" and method == "POST":
                return self._json(test_ocr())

            if r0 == "tokens":
                if not r1 and method == "GET":
                    return self._json(list_tokens())
                if not r1 and method == "POST":
                    out, code = create_token(body)
                    return self._json(out, code)
                if r1 and method == "DELETE":
                    delete_token(int(r1))
                    return self._json({"ok": True})

            if r0 == "queue" and method == "GET":
                return self._json(_queue.status())

            self._json({"error": {"code": "NOT_FOUND", "message": "资源不存在"}}, HTTPStatus.NOT_FOUND)
        except ApiError as e:
            self._json({"error": {"code": e.code, "message": e.message, "fields": e.fields}}, e.http)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": {"code": "INTERNAL", "message": repr(e)[:200]}}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _serve_static(self, path):
        """UI 静态文件。/ → index.html；带 hash 资源长缓存。"""
        if path in ("/", ""):
            path = "/index.html"
        fp = os.path.normpath(os.path.join(UI_DIR, path.lstrip("/")))
        if not fp.startswith(os.path.normpath(UI_DIR)):
            self._json({"error": {"code": "NOT_FOUND", "message": "资源不存在"}}, HTTPStatus.NOT_FOUND)
            return
        if not os.path.isfile(fp):
            # SPA fallback
            fp = os.path.join(UI_DIR, "index.html")
            if not os.path.isfile(fp):
                self._json({"error": {"code": "NOT_FOUND", "message": "UI 未构建"}}, HTTPStatus.NOT_FOUND)
                return
        ctype = "text/html; charset=utf-8"
        if fp.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif fp.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif fp.endswith((".png", ".jpg", ".svg", ".ico", ".woff2")):
            ctype = {"png": "image/png", "jpg": "image/jpeg", "svg": "image/svg+xml",
                     "ico": "image/x-icon", "woff2": "font/woff2"}[os.path.splitext(fp)[1].lstrip(".")]
        try:
            with open(fp, "rb") as f:
                self._send(HTTPStatus.OK, f.read(), ctype)
        except OSError:
            self._json({"error": {"code": "NOT_FOUND", "message": "资源不存在"}}, HTTPStatus.NOT_FOUND)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32


_srv = None


def _graceful(signum, frame):  # noqa: ARG001
    def _exit_now():
        time.sleep(3.0)
        os._exit(0)
    if _srv is not None:
        threading.Thread(target=_srv.shutdown, daemon=True).start()
    threading.Thread(target=_exit_now, daemon=True).start()


def main():
    global _srv
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except OSError as e:
        print("runiu-kb: 无法创建数据目录 %s: %r" % (DATA_DIR, e), file=sys.stderr)
        return 1
    try:
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)
    except OSError:
        pass
    _queue.start()  # 幂等：已启动则直接返回
    _srv = Server(SOCKET_PATH, Handler)
    try:
        os.chmod(SOCKET_PATH, 0o660)
    except OSError:
        pass
    signal.signal(signal.SIGTERM, _graceful)
    signal.signal(signal.SIGINT, _graceful)
    print("runiu-kb %s listening on %s (euid=%d, data=%s)" % (_pkg_version(), SOCKET_PATH, os.geteuid(), DATA_DIR), file=sys.stderr)
    try:
        _srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _queue.stop()
        _db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())