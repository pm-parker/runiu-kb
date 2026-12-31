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
import urllib.parse
from typing import overload
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingMixIn, UnixStreamServer
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ai_deps  # noqa: E402
import auth  # noqa: E402
import crawler  # noqa: E402
import embedder  # noqa: E402
import event_distill  # noqa: E402
import llm  # noqa: E402
import ask as askmod  # noqa: E402
import fnos_api  # noqa: E402
import ingest  # noqa: E402
import ocr  # noqa: E402
import search as searchmod  # noqa: E402
import query_parser  # noqa: E402
import sysinfo  # noqa: E402
import webfetch  # noqa: E402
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
_crawler = crawler.CrawlScheduler(_db, kick=_queue.kick, data_dir=DATA_DIR)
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
    _crawler.start()


_init()
atexit.register(_db.close)
atexit.register(_crawler.stop)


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
def list_collections(uid: int = 0):
    return _db.list_collections(uid)


def create_collection(body: dict, uid: int = 0):
    name = (body.get("name") or "").strip()
    if not name:
        raise ApiError("VALIDATION", "name 必填", 422)
    if len(name) > 200:
        raise ApiError("VALIDATION", "name 过长（≤200）", 422)
    visibility = str(body.get("visibility")) if body.get("visibility") in ("shared", "private") else "shared"
    cid = _db.create_collection(name, body.get("description") or "", owner_uid=uid, visibility=visibility)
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
    cid = _q_int(q, "collectionId", None)  # 未传 = 全部知识库（不能是 0）
    return {
        "items": _db.list_documents(collection_id=cid, status=q.get("status"),
                                    limit=_q_int(q, "limit", 200), offset=_q_int(q, "offset", 0)),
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
    _db.knowledge_delete_for_doc(doc_id)  # v0.9.0：同步清提炼，避免知识指向已删文档
    _db.delete_document(doc_id)
    # 目录抓取的文档：只删库记录，不动源文件（源文件归用户所有）
    if d.get("source") != "folder":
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
    return {"items": _db.list_chunks(doc_id, limit=_q_int(q, "limit", 100))}


def document_raw_path(doc_id: int) -> str:
    """原件路径：优先 source_path（目录抓取副本/网页副本），回落 uploads/。找不到返回空串。"""
    d = _db.get_document(doc_id)
    if not d:
        raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
    for cand in (d.get("source_path") or "", ""):
        if cand and os.path.isfile(cand):
            return cand
    # uploads/ 兜底：sha 前缀匹配
    sha = d.get("sha256") or ""
    try:
        for fn in os.listdir(UPLOAD_DIR):
            if sha and fn.startswith(sha[:12]):
                return os.path.join(UPLOAD_DIR, fn)
    except OSError:
        pass
    return ""


def document_toc(doc_id: int):
    _db.get_document(doc_id) or (_ for _ in ()).throw(ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id))
    return {"items": _db.document_toc(doc_id)}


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
def do_search(q: dict, uid: int = 0):
    query = q.get("q") or ""
    cid = _q_int(q, "collectionId", None)  # 未传 = 全库检索（不能是 0：collection_id=0 永远无命中）
    limit = _q_int(q, "limit", 20)
    semantic = q.get("semantic", "1") != "0"
    parsed = query_parser.parse(query)
    out = searchmod.search(_db, query, collection_id=cid, limit=limit, semantic=semantic, parsed=parsed,
                           uid=uid)
    # 权限过滤统一在这层做（uid≠0 时只保留可见知识库的结果；uid=0 = Bearer/CLI 全库）
    scope = None
    if uid:
        scope = [c["id"] for c in list_collections(uid)]
        allowed = set(scope)
        out["items"] = [i for i in out["items"] if i.get("collectionId") in allowed]
        out["total"] = len(out["items"])
    if q.get("facets", "1") != "0":
        out["facets"] = _db.search_facets(parsed, collection_id=cid, uid_scope=scope)
    # v0.9.0 知识路：命中提炼条目（FTS 优先，无命中时同样 LIKE 兑底），并带回原始文件引用
    if q.get("knowledge", "1") != "0" and query.strip():
        try:
            kn = _db.knowledge_search(query.strip(), uid_scope=scope, limit=5)
            if kn:
                out["knowledge"] = kn
        except Exception:  # noqa: BLE001 - 知识路失败不影响文档检索
            pass
    return out


# ------------------------------------------------------------------ search history
def search_history_list(uid: int = 0):
    return {"items": _db.search_history(uid=uid)}


def search_history_clear(uid: int = 0):
    _db.search_history_clear(uid=uid)
    return {"ok": True}


# ------------------------------------------------------------------ settings / embedding
def get_settings():
    s = _db.all_settings()
    return {
        "embedBaseUrl": s.get("embed_base_url", ""),
        "embedModel": s.get("embed_model", ""),
        "embedApiKey": "***" if s.get("embed_api_key") else "",
        "embedDim": _q_int(s, "embed_dim", 0),
        "semanticEnabled": embedder.configured(_db.get_setting),
        "ocrBaseUrl": s.get("ocr_base_url", ""),
        "ocrApiKey": "***" if s.get("ocr_api_key") else "",
        "ocrEnabled": ocr.configured(_db.get_setting),
        "ocrEngine": s.get("ocr_engine", ""),  # ''=自动链, 'remote'|'paddleocr-json'|'tesseract'
        "aiMirrorPrefix": s.get("ai_mirror_prefix", ""),
        "aiMirrorHosts": s.get("ai_mirror_hosts", ""),
        "llmBaseUrl": s.get("llm_base_url", ""),
        "llmModel": s.get("llm_model", ""),
        "llmApiKey": "***" if s.get("llm_api_key") else "",
        "llmEnabled": llm.configured(_db.get_setting),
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
    if "ocrEngine" in body:
        eng = str(body.get("ocrEngine") or "").strip()
        if eng and eng not in ("remote", "paddleocr-json", "tesseract"):
            raise ApiError("VALIDATION", "未知 OCR 引擎：%s" % eng, 422)
        _db.set_setting("ocr_engine", eng)
    if "llmBaseUrl" in body:
        url = str(body.get("llmBaseUrl") or "").strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            raise ApiError("VALIDATION", "LLM 地址必须以 http:// 或 https:// 开头", 422)
        _db.set_setting("llm_base_url", url)
    if "llmModel" in body:
        _db.set_setting("llm_model", str(body.get("llmModel") or "").strip())
    if "llmApiKey" in body and body["llmApiKey"]:
        _db.set_setting("llm_api_key", str(body["llmApiKey"]).strip())
    if "aiMirrorPrefix" in body:
        mp = str(body.get("aiMirrorPrefix") or "").strip().rstrip("/")
        if mp and not mp.startswith("https://"):
            raise ApiError("VALIDATION", "镜像前缀必须以 https:// 开头", 422)
        _db.set_setting("ai_mirror_prefix", mp)
    if "aiMirrorHosts" in body:
        _db.set_setting("ai_mirror_hosts", str(body.get("aiMirrorHosts") or "").strip())
    return get_settings()


def test_embedding():
    return embedder.test_connection(_db.get_setting)


def test_ocr():
    """按实际生效的 provider 链测试（远端优先，否则本地 CPU 引擎），与入库时走的链一致。"""
    p = ai_deps.active_provider(_db.get_setting, DATA_DIR)
    if not p:
        return {"ok": False, "error": "未配置 OCR：请先设置远端服务地址，或在 AI 能力中心安装本地 CPU 引擎"}
    out = p.test()
    out.setdefault("engine", p.name)
    return out


def ai_device():
    p = sysinfo.device_profile()
    return {"profile": p, "recommend": sysinfo.recommend(p)}


def _driver_list(profile=None):
    """/api/ai/deps 的 drivers：设备画像 catalog + 应用中心引导（系统级，不自动安装）。"""
    if profile is None:
        profile = sysinfo.device_profile()
    out = []
    for d in profile.get("driver_catalog", []):
        g = ai_deps.DRIVER_GUIDE.get(d["id"], {})
        pkg = d.get("appcenter_pkg") or g.get("appcenter", "")
        out.append({"id": d["id"], "label": d["label"], "installed": d["installed"], "version": d.get("version", ""),
                    "packages": d.get("packages", []), "appcenter": pkg, "appcenter_pkg": pkg,
                    "deep_link": ("trim://appcenter/driver/%s" % pkg) if pkg else "",
                    "needs": g.get("needs", "")})
    return out


def ai_deps_status(profile=None):
    if profile is None:
        profile = sysinfo.device_profile()
    return {"packages": ai_deps.status(DATA_DIR, profile), "runtimes": ai_deps.local_runtimes(DATA_DIR),
            "providers": ai_deps.providers_status(_db.get_setting, DATA_DIR), "drivers": _driver_list(profile),
            "device": {k: profile.get(k) for k in ("arch", "libc", "distro", "mem_mb", "tier", "virtualized", "low_memory", "cpu")},
            "recommend": sysinfo.recommend(profile)}


# ------------------------------------------------------------------ v0.3.0 sources（授权目录抓取）
def list_authorized():
    """飞牛授权给本应用的目录（含展示路径），供 UI 选源。"""
    roots = crawler.authorized_roots()
    labels = fnos_api.semantic_paths(roots) if roots else {}
    out = []
    for r in roots:
        out.append({"path": r, "label": crawler.semantic(labels, r), "readable": crawler.readable_dir(r)})
    fnos_ok = fnos_api.available()
    return {"available": fnos_ok, "roots": out,
            "hint": "" if out else "还没有目录授权给儒牛知识库：打开飞牛文件管理 → 右键文件夹 → 授权应用访问 → 儒牛知识库"}


def list_sources(q: dict):
    cid = q.get("collectionId")
    try:
        cid = int(cid) if cid else None
    except ValueError:
        cid = None
    return {"items": _db.list_sources(cid)}


def create_source(body: dict):
    try:
        cid = int(body["collectionId"])
    except (KeyError, TypeError, ValueError):
        raise ApiError("VALIDATION", "collectionId 必填", 422) from None
    if not _db.get_collection(cid):
        raise ApiError("COLLECTION_NOT_FOUND", "知识库不存在", 404, collectionId=cid)
    kind = str(body.get("kind") or "folder").strip().lower()
    if kind == "web":
        return _create_web_source(cid, body)
    if kind != "folder":
        raise ApiError("VALIDATION", "kind 只能是 folder 或 web", 422)
    path = str(body.get("path") or "").strip().rstrip("/")
    if not path:
        raise ApiError("VALIDATION", "path 必填", 422)
    roots = crawler.authorized_roots()
    if not any(crawler.is_under(path, r) for r in roots):
        raise ApiError("FORBIDDEN_PATH", "目录不在授权范围内，请先在飞牛文件管理授权", 403, path=path)
    if not path.startswith("/") or ".." in path.split("/"):
        raise ApiError("VALIDATION", "非法路径", 422)
    labels = fnos_api.semantic_paths([path])
    sid = _db.create_source(cid, path, str(body.get("label") or crawler.semantic(labels, path)),
                             int(bool(body.get("recursive", True))), _q_int(body, "intervalSec", 0),
                             exclude_glob=str(body.get("excludeGlob") or ""))
    return _db.get_source(sid), 201


def _create_web_source(cid: int, body: dict) -> tuple:
    """网站抓取源：kind='web'，path 存起点 URL（sources.path 复用，加 https:// 前缀区分）。"""
    url = str(body.get("url") or body.get("path") or "").strip()
    if not url:
        raise ApiError("VALIDATION", "url 必填", 422)
    try:
        url = webfetch.safe_url(url, allow_private=bool(body.get("allowPrivate", False)))
    except webfetch.WebError as e:
        raise ApiError("INVALID_URL", str(e), 422, url=url) from e
    depth = max(0, min(_q_int(body, "depth", 1), webfetch.MAX_DEPTH))
    max_pages = max(1, min(_q_int(body, "maxPages", 30), webfetch.MAX_PAGES_PER_CRAWL))
    label = str(body.get("label") or "").strip() or urllib.parse.urlsplit(url).netloc
    sid = _db.create_source(cid, url, label, 1, _q_int(body, "intervalSec", 0), kind="web",
                             depth=depth, max_pages=max_pages,
                             allow_private=int(bool(body.get("allowPrivate", False))),
                             exclude_glob=str(body.get("excludeGlob") or ""))
    return _db.get_source(sid), 201


def fetch_url(body: dict):
    """单 URL 抓取预览（不入库）：POST /api/fetch {url} → {url,title,text,links}。"""
    url = str(body.get("url") or "").strip()
    if not url:
        raise ApiError("VALIDATION", "url 必填", 422)
    try:
        page = webfetch.fetch(url, allow_private=bool(body.get("allowPrivate", False)))
    except webfetch.WebError as e:
        raise ApiError("FETCH_FAILED", str(e), 502, url=url) from e
    return {"url": page["url"], "title": page["title"], "contentType": page["content_type"],
            "text": page["text"][:20000], "textLength": len(page["text"]),
            "links": page["links"][:100], "linkCount": len(page["links"])}, 200


def add_url_document(body: dict):
    """单 URL 直接入库：POST /api/documents {collectionId, url} → 抓正文落 web/<sha24>.md，入解析队列。
    顺序硬约束：**先落盘副本，再建 documents 行**（source_path 指向已存在文件），否则队列线程可能在
    文件写入前捞到 queued 文档而报「源文件不存在」（v0.5.0 实测竞态）。"""
    try:
        cid = int(body["collectionId"])
    except (KeyError, TypeError, ValueError):
        raise ApiError("VALIDATION", "collectionId 必填", 422) from None
    if not _db.get_collection(cid):
        raise ApiError("COLLECTION_NOT_FOUND", "知识库不存在", 404, collectionId=cid)
    url = str(body.get("url") or "").strip()
    if not url:
        raise ApiError("VALIDATION", "url 必填", 422)
    try:
        page = webfetch.fetch(url, allow_private=bool(body.get("allowPrivate", False)))
    except webfetch.WebError as e:
        raise ApiError("FETCH_FAILED", str(e), 502, url=url) from e
    content = "# %s\n\n来源：%s\n\n%s" % (page["title"] or page["url"], page["url"], page["text"])
    if len(content.strip()) < 30:
        raise ApiError("EMPTY_PAGE", "页面未提取到正文", 422, url=page["url"])
    import hashlib
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    norm = webfetch.normalize_url(page["url"])
    # 幂等：同库同 URL 已有 → 覆盖副本 + reparse
    for d in _db.web_documents(cid):
        if d["source_url"] == norm or d["source_path"] == norm:
            path = webfetch.store_web_copy(DATA_DIR, norm, content)
            _db.set_document_source_path(d["id"], path)
            _db.set_document_sha(d["id"], sha, int(time.time()), len(content.encode("utf-8")))
            if d.get("status") != "queued":
                _db.requeue_document(d["id"])
            _queue.kick()
            return _db.get_document(d["id"]), 200
    filename = webfetch._doc_name(page["title"], norm)
    path = webfetch.store_web_copy(DATA_DIR, norm, content)
    did = _db.create_web_document(cid, filename, len(content.encode("utf-8")), sha, norm, path)
    _queue.kick()
    return _db.get_document(did), 202


def patch_source(sid: int, body: dict):
    if not _db.get_source(sid):
        raise ApiError("SOURCE_NOT_FOUND", "抓取源不存在", 404, sourceId=sid)
    fields = {k: v for k, v in body.items() if k in ("label", "enabled", "recursive", "depth", "maxPages", "allowPrivate")}
    if "maxPages" in fields:
        fields["max_pages"] = fields.pop("maxPages")
    if "allowPrivate" in fields:
        fields["allow_private"] = fields.pop("allowPrivate")
    if "excludeGlob" in body:
        fields["exclude_glob"] = str(body["excludeGlob"] or "")
    elif "exclude_glob" in body:
        fields["exclude_glob"] = str(body["exclude_glob"] or "")
    if "intervalSec" in body:
        fields["interval_sec"] = body["intervalSec"]
    elif "interval_sec" in body:
        fields["interval_sec"] = body["interval_sec"]
    return _db.update_source(sid, **fields)


def delete_source(sid: int, q: dict):
    if not _db.get_source(sid):
        raise ApiError("SOURCE_NOT_FOUND", "抓取源不存在", 404, sourceId=sid)
    _db.delete_source(sid, keep_docs=(q.get("keepDocs", "1") != "0"))
    return {"ok": True}


def scan_source_now(sid: int):
    if not _db.get_source(sid):
        raise ApiError("SOURCE_NOT_FOUND", "抓取源不存在", 404, sourceId=sid)
    if _crawler.running:
        raise ApiError("BUSY", "正在扫描中，请稍后", 409)
    stat = _crawler.scan(sid)
    return {"stat": stat, "source": _db.get_source(sid)}, 200


# ------------------------------------------------------------------ v0.3.0 memories / threads
def list_memories(q: dict):
    try:
        cid = int(q["collectionId"]) if q.get("collectionId") else None
    except ValueError:
        cid = None
    if q.get("q"):
        return {"items": _db.search_memories(q["q"])}
    return {"items": _db.list_memories(cid, q.get("kind") or None)}


def create_memory(body: dict):
    content = str(body.get("content") or "").strip()
    if not content:
        raise ApiError("VALIDATION", "content 必填", 422)
    kind = str(body.get("kind") or "fact")
    if kind not in ("fact", "preference", "note"):
        raise ApiError("VALIDATION", "kind 只能是 fact/preference/note", 422)
    try:
        cid = int(body["collectionId"]) if body.get("collectionId") else None
    except (TypeError, ValueError):
        cid = None
    mid = _db.create_memory(content, kind, cid, str(body.get("source") or ""), int(bool(body.get("pinned"))))
    return _db.get_memory(mid), 201


def patch_memory(mid: int, body: dict):
    if not _db.get_memory(mid):
        raise ApiError("MEMORY_NOT_FOUND", "记忆不存在", 404, memoryId=mid)
    return _db.update_memory(mid, body.get("content"), body.get("kind"),
                             None if "pinned" not in body else int(bool(body["pinned"])))


def delete_memory(mid: int):
    if not _db.get_memory(mid):
        raise ApiError("MEMORY_NOT_FOUND", "记忆不存在", 404, memoryId=mid)
    _db.delete_memory(mid)
    return {"ok": True}


def list_threads(q: dict):
    try:
        cid = int(q["collectionId"]) if q.get("collectionId") else None
    except ValueError:
        cid = None
    return {"items": _db.list_threads(cid)}


def create_thread(body: dict):
    try:
        cid = int(body["collectionId"]) if body.get("collectionId") else None
    except (TypeError, ValueError):
        cid = None
    tid = _db.create_thread(str(body.get("title") or ""), cid)
    return _db.get_thread(tid), 201


def get_thread(tid: int):
    t = _db.get_thread(tid)
    if not t:
        raise ApiError("THREAD_NOT_FOUND", "会话不存在", 404, threadId=tid)
    t["messages"] = _db.list_messages(tid)
    return t


def delete_thread(tid: int):
    if not _db.get_thread(tid):
        raise ApiError("THREAD_NOT_FOUND", "会话不存在", 404, threadId=tid)
    _db.delete_thread(tid)
    return {"ok": True}


def add_message(tid: int, body: dict):
    if not _db.get_thread(tid):
        raise ApiError("THREAD_NOT_FOUND", "会话不存在", 404, threadId=tid)
    role = str(body.get("role") or "")
    if role not in ("user", "assistant", "system", "tool"):
        raise ApiError("VALIDATION", "role 只能是 user/assistant/system/tool", 422)
    content = str(body.get("content") or "")
    if not content:
        raise ApiError("VALIDATION", "content 必填", 422)
    meta = body.get("meta")
    mid = _db.add_message(tid, role, content, json.dumps(meta, ensure_ascii=False) if isinstance(meta, (dict, list)) else str(meta or ""))
    th = _db.get_thread(tid)
    if th and not th.get("title") and role == "user":
        _db.touch_thread(tid, title=content[:40])
    return {"id": mid, "thread": get_thread(tid)}, 201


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
        "sources": len(_db.list_sources()),
        "memories": _db.count_memories(),
        "threads": _db.count_threads(),
        "crawler": _crawler.status(),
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
    """用独立内存连接探测，不碰业务库（避免与 ingest 线程抢锁导致误报 false）。"""
    import sqlite3
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
            return True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ 错误类型
class ApiError(Exception):
    def __init__(self, code, message, http=400, **fields):
        super().__init__(message)
        self.code, self.message, self.http, self.fields = code, message, http, fields


def _int_or(v) -> int:
    """宽松转 int：None/''/非法 → 0（表示「无/全库」）。"""
    try:
        return int(v) if v not in (None, "") else 0
    except (TypeError, ValueError):
        return 0


@overload
def _q_int(d: dict, key: str) -> int: ...
@overload
def _q_int(d: dict, key: str, default: int) -> int: ...
@overload
def _q_int(d: dict, key: str, default: None) -> int | None: ...
def _q_int(d: dict, key: str, default: int | None = 0) -> int | None:
    """从 query/body 取整数；非法值 → 422 而非 500。显式传 default=None 表示「未传 = 不限制」。"""
    v = d.get(key)
    if v is None or v == "":
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError("VALIDATION", "%s 必须是整数" % key, 422) from None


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

    def _send_file(self, path: str):
        """发送原件文件（inline 预览）。MIME 按扩展名白名单，未知类型按 octet-stream（浏览器会下载而非执行）。"""
        import mimetypes
        mt, _ = mimetypes.guess_type(path)
        if not mt:
            mt = "application/octet-stream"
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise ApiError("RAW_READ_FAILED", "原件读取失败：%r" % e, 500) from e
        self.send_response(200)
        self.send_header("Content-Type", mt)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", "inline")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=3600")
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
        if ok and uid:
            self.uid = uid
            self.username = hdrs.get("x-trim-username") or ""
            u = _db.get_user(uid)
            if u and u.get("disabled"):
                self._json({"error": {"code": "FORBIDDEN", "message": "该用户已被禁用"}}, HTTPStatus.FORBIDDEN)
                return
            if u is None:
                _db.upsert_user(uid, self.username)
            elif self.username and self.username != u.get("username"):
                _db.upsert_user(uid, self.username)
        else:
            self.uid = uid or 0
            self.username = ""

        # API 路由
        if path.startswith("/api/"):
            self._api(method, path[5:].strip("/").split("/"), q, uid)
            return

        # 静态文件（UI）
        self._serve_static(path)

    def _api(self, method, seg, q, uid):
        """统一入口：读 body → 按资源分发到 _route_<resource>。子路由返回即响应。"""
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
        ctx = (method, r0, r1, r2, q, body, raw_body, ctype)
        try:
            fn = {"health": self._route_health, "overview": self._route_health,
                  "collections": self._route_collections, "documents": self._route_documents,
                  "search": self._route_search, "settings": self._route_settings,
                  "ask": self._route_ask,
                  "embedding": self._route_settings, "ocr": self._route_settings, "llm": self._route_settings,
                  "folders": self._route_sources, "sources": self._route_sources,
                  "memories": self._route_memories, "threads": self._route_memories,
                  "tokens": self._route_tokens, "queue": self._route_queue,
                  "users": self._route_users, "fetch": self._route_fetch, "ai": self._route_ai,
                  "events": self._route_events, "feedback": self._route_feedback,
                  "knowledge": self._route_knowledge, "kg": self._route_kg,
                  "batch": self._route_batch}.get(r0)
            if fn is None:
                raise ApiError("NOT_FOUND", "资源不存在", 404)
            fn(*ctx)
        except ApiError as e:
            self._json({"error": {"code": e.code, "message": e.message, "fields": e.fields}}, e.http)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": {"code": "INTERNAL", "message": repr(e)[:200]}}, HTTPStatus.INTERNAL_SERVER_ERROR)

    @staticmethod
    def _reply(handler, out):
        """业务函数返回 dict → 200；返回 (dict, code) → 指定状态码。"""
        if isinstance(out, tuple):
            handler._json(out[0], out[1])
        else:
            handler._json(out)

    def _route_fetch(self, method, r0, r1, r2, q, body, raw, ctype):
        """POST /api/fetch {url} —— 单 URL 抓取预览（不入库）。需 Bearer token 或任一知识库 editor+。"""
        if method != "POST" or r1:
            raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
        if self.uid:
            roles = [c.get("member_role") or "" for c in list_collections(self.uid)]
            if "owner" not in roles and "admin" not in roles and "editor" not in roles:
                raise ApiError("FORBIDDEN", "需要任一知识库的编辑权限", 403)
        return self._reply(self, fetch_url(body))

    def _route_health(self, method, r0, r1, r2, q, body, raw, ctype):
        if method != "GET":
            raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
        return self._json(overview() if r0 == "overview" else health())

    def _route_collections(self, method, r0, r1, r2, q, body, raw, ctype):
        if not r1 and method == "GET":
            return self._json({"items": list_collections(self.uid)})
        if not r1 and method == "POST":
            return self._reply(self, create_collection(body, self.uid))
        if r1 and not r2:
            cid = self._int(r1, "collectionId")
            if method == "GET":
                self._require(cid, "reader")
                return self._json(get_collection(cid))
            if method == "PATCH":
                self._require(cid, "admin")
                return self._json(patch_collection(cid, body))
            if method == "DELETE":
                self._require(cid, "owner")
                delete_collection(cid)
                return self._json({"ok": True})
        if r1 and r2 == "documents" and method == "GET":
            self._require(self._int(r1, "collectionId"), "reader")
            q["collectionId"] = r1
            return self._json(list_documents(q))
        if r1 and r2 == "members":
            return self._members(method, self._int(r1, "collectionId"), body)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    # ---- v0.4.0 权限 ----
    _ROLE_RANK = {"": 0, "reader": 1, "editor": 2, "admin": 3, "owner": 4}

    def _require(self, cid: int, need: str):
        """校验当前用户对知识库的角色 ≥ need，否则 403。cid 为 None/0 时跳过（全库操作）。"""
        if not cid:
            return ""
        role = _db.collection_role(cid, self.uid)
        if self._ROLE_RANK.get(role, 0) < self._ROLE_RANK[need]:
            raise ApiError("FORBIDDEN", "无权操作该知识库（需要 %s）" % need, 403, collectionId=cid)
        return role

    def _doc_collection(self, doc_id: int) -> int:
        d = _db.get_document(doc_id)
        if not d:
            raise ApiError("DOCUMENT_NOT_FOUND", "文档不存在", 404, documentId=doc_id)
        return int(d["collection_id"])

    def _can_read_ids(self) -> "list | None":
        """当前用户可读的全部 collection_id；uid=0（Bearer/CLI 超级视角）返 None = 不限制。"""
        if not self.uid:
            return None
        return [c["id"] for c in list_collections(self.uid)]

    def _require_any_editor(self):
        """当前用户至少要有一个可编辑的知识库（全库性写操作的前置）。"""
        if not self.uid:
            return
        roles = [c.get("member_role") or "" for c in list_collections(self.uid)]
        if not any(r in ("owner", "admin", "editor") for r in roles):
            raise ApiError("FORBIDDEN", "需要任一知识库的编辑权限", 403)

    def _members(self, method, cid: int, body: dict):
        c = _db.get_collection(cid)
        if not c:
            raise ApiError("COLLECTION_NOT_FOUND", "知识库不存在", 404, collectionId=cid)
        if method == "GET":
            self._require(cid, "reader")
            return self._json({"ownerUid": c["owner_uid"], "items": _db.list_members(cid)})
        if method == "POST":
            self._require(cid, "owner")
            try:
                uid = int(str(body.get("uid") or ""))
            except ValueError:
                raise ApiError("VALIDATION", "uid 必填且为整数", 422) from None
            role = str(body.get("role") or "reader")
            try:
                _db.add_member(cid, uid, role)
            except ValueError as e:
                raise ApiError("VALIDATION", str(e), 422) from None
            _db.upsert_user(uid, str(body.get("username") or ""))
            return self._json({"ok": True, "collectionId": cid, "uid": uid, "role": role}, HTTPStatus.CREATED)
        if method == "DELETE":
            self._require(cid, "owner")
            try:
                uid = int(self.path.split("uid=")[1].split("&")[0])
            except (IndexError, ValueError):
                raise ApiError("VALIDATION", "uid 必填", 422) from None
            _db.remove_member(cid, uid)
            return self._json({"ok": True})
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_users(self, method, r0, r1, r2, q, body, raw, ctype):
        """/api/users/me：当前用户；/api/users：列表（需 admin）；PATCH：改角色/禁用（需 owner）。"""
        if r0 == "users" and r1 == "me" and method == "GET":
            me = _db.get_user(self.uid) or {"uid": self.uid, "username": self.username, "role": "member", "disabled": 0}
            me["isRoot"] = (self.uid == 0)
            return self._json(me)
        if r0 == "users":
            me = _db.get_user(self.uid) or {"role": "owner" if not self.uid else "member"}
            if not self.uid or me.get("role") in ("owner", "admin"):
                if not r1 and method == "GET":
                    return self._json({"items": _db.list_users()})
                if r1 and method == "PATCH":
                    if me.get("role") != "owner":
                        raise ApiError("FORBIDDEN", "仅 owner 可修改用户角色", 403)
                    try:
                        uid = int(r1)
                    except ValueError:
                        raise ApiError("VALIDATION", "uid 非法", 422) from None
                    role = str(body.get("role") or "")
                    if not role and body.get("disabled") is None:
                        raise ApiError("VALIDATION", "role 或 disabled 至少一项", 422)
                    _db.set_user_role(uid, role or (_db.get_user(uid) or {}).get("role", "member"),
                                      None if body.get("disabled") is None else int(bool(body["disabled"])))
                    return self._json(_db.get_user(uid) or {})
            raise ApiError("FORBIDDEN", "需要 admin 权限", 403)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_documents(self, method, r0, r1, r2, q, body, raw, ctype):
        if not r1 and method == "GET":
            items = list_documents(q)
            items["items"] = [d for d in items["items"] if self._can_read(d["collection_id"])]
            return self._json(items)
        if not r1 and method == "POST":
            # 网页 URL 直接入库：{collectionId, url}（v0.5.0 多源抓取）
            if body.get("url") and not body.get("content"):
                try:
                    cid_u = int(body.get("collectionId"))
                except (TypeError, ValueError):
                    raise ApiError("VALIDATION", "collectionId 必填", 422) from None
                self._require(cid_u, "editor")
                return self._reply(self, add_url_document(body))
            # multipart 上传 或 JSON base64 上传
            mp = self._read_multipart(raw, ctype)
            if mp:
                import base64
                body = {"collectionId": q.get("collectionId"),
                        "filename": mp["filename"],
                        "contentType": mp["contentType"],
                        "content": base64.b64encode(mp["data"]).decode("ascii")}
            self._require(_int_or(body.get("collectionId")), "editor")
            return self._reply(self, upload_document(body))
        if r1 and not r2:
            doc_id = self._int(r1, "documentId")
            if method == "GET":
                self._require(self._doc_collection(doc_id), "reader")
                return self._json(get_document(doc_id))
            if method == "DELETE":
                self._require(self._doc_collection(doc_id), "editor")
                delete_document(doc_id)
                return self._json({"ok": True})
        if r1 and r2 == "chunks" and method == "GET":
            self._require(self._doc_collection(self._int(r1, "documentId")), "reader")
            return self._json(document_chunks(self._int(r1, "documentId"), q))
        if r1 and r2 == "raw" and method == "GET":
            # v0.14 原件预览（PDF Quick Look / 图片 / 音视频）：流式回原件
            self._require(self._doc_collection(self._int(r1, "documentId")), "reader")
            path = document_raw_path(self._int(r1, "documentId"))
            if not path:
                raise ApiError("RAW_NOT_FOUND", "原件文件不存在（目录抓取文档可能已被移动或删除）", 404)
            return self._send_file(path)
        if r1 and r2 == "toc" and method == "GET":
            self._require(self._doc_collection(self._int(r1, "documentId")), "reader")
            return self._json(document_toc(self._int(r1, "documentId")))
        if r1 and r2 == "reparse" and method == "POST":
            self._require(self._doc_collection(self._int(r1, "documentId")), "editor")
            return self._reply(self, reparse_document(self._int(r1, "documentId")))
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _can_read(self, cid: int) -> bool:
        return bool(_db.collection_role(int(cid), self.uid))

    def _route_search(self, method, r0, r1, r2, q, body, raw, ctype):
        # dispatch 按首段分发：/api/search/history → r0="search", r1="history"
        if method == "GET" and r1 == "history":
            return self._json(search_history_list(uid=self.uid or 0))
        if method == "DELETE" and r1 == "history":
            return self._json(search_history_clear(uid=self.uid or 0))
        if method == "GET":
            self._require(_int_or(q.get("collectionId")), "reader")
            t0 = time.time()
            out = do_search(q, uid=self.uid or 0)
            out["tookMs"] = round((time.time() - t0) * 1000, 1)
            try:  # v0.10 工作事件层：HTTP 搜索也自动上报（与 MCP 钩子对称；失败不影响检索）
                _db.add_event(self.uid or 0, (q.get("sessionId") or "").strip()[:128], "http",
                              "search", "", (q.get("q") or "").strip()[:200],
                              _int_or(q.get("collectionId")) or None, "ok", "api/search")
            except Exception:  # noqa: BLE001
                pass
            return self._json(out)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_ask(self, method, r0, r1, r2, q, body, raw, ctype):
        """v0.13 问答：POST /api/ask {question, collectionIds[], topK}；GET /api/ask/history。"""
        if method == "GET" and r1 == "history":
            return self._json({"items": _db.list_ask_logs(uid=self.uid or 0)})
        if method == "POST":
            question = (body.get("question") or "").strip()
            if not question:
                raise ApiError("EMPTY_QUESTION", "问题不能为空", 422)
            ids_raw = body.get("collectionIds") or []
            ids = []
            for v in ids_raw[:20]:
                cid = _int_or(v)
                if cid <= 0:
                    raise ApiError("BAD_COLLECTION", "collectionIds 含非法值：%r" % (v,), 422)
                self._require(cid, "reader")          # 勾选的每个库都要有读权限
                ids.append(cid)
            try:
                out = askmod.ask(_db, question, collection_ids=ids or None,
                                 topk=body.get("topK") or 8, uid=self.uid or 0)
            except askmod.AskError as e:
                raise ApiError(e.code, e.message, e.status, **getattr(e, "extra", {}))
            except llm.LlmError as e:
                # LLM 在线失败（网络/配额）：降级返回检索片段而非 500，前端可继续查证
                out = {"answer": "", "degraded": True,
                       "reason": "问答模型调用失败：%s；以下为最相关的资料片段。" % e,
                       "citations": [], "question": question}
                # 失败也补齐 citations（复用检索，不带生成）
                try:
                    chunks = askmod._retrieve(_db, question, ids or None, 6)
                    out["citations"] = [
                        {"n": i, "documentId": c["documentId"], "filename": c["filename"],
                         "collectionId": c["collectionId"], "chunkId": c["chunkId"],
                         "seq": c["seq"], "snippet": c["text"][:160]}
                        for i, c in enumerate(chunks, 1)]
                except Exception:  # noqa: BLE001
                    pass
            took = out.get("tookMs") or 0
            try:
                _db.add_ask_log(self.uid or 0, question, out.get("answer") or "",
                                out.get("citations") or [], ids, bool(out.get("degraded")),
                                out.get("model") or "", took)
            except Exception:  # noqa: BLE001  — 日志失败不影响回答
                pass
            try:  # 工作事件层：问答与检索同等上报
                _db.add_event(self.uid or 0, (body.get("sessionId") or "").strip()[:128], "http",
                              "ask", "", question[:200], ids[0] if ids else None,
                              "ok" if not out.get("degraded") else "degraded", "api/ask")
            except Exception:  # noqa: BLE001
                pass
            return self._json(out)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_settings(self, method, r0, r1, r2, q, body, raw, ctype):
        if r0 == "embedding" and r1 == "test" and method == "POST":
            return self._json(test_embedding())
        if r0 == "llm" and r1 == "test" and method == "POST":
            self._ai_admin_guard()
            return self._json(llm.ping(_db.get_setting))
        if r0 == "ocr" and r1 == "test" and method == "POST":
            return self._json(test_ocr())
        if r0 == "settings":
            if method == "GET":
                return self._json(get_settings())
            if method == "PUT":
                return self._json(put_settings(body))
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _ai_admin_guard(self):
        """AI 依赖安装/卸载需 admin+（Bearer token = 超级视角放行）。"""
        if not self.uid:
            return
        u = _db.get_user(self.uid)
        if not u or u.get("role") not in ("owner", "admin"):
            raise ApiError("FORBIDDEN", "需要管理员权限管理 AI 依赖", 403)

    def _route_ai(self, method, r0, r1, r2, q, body, raw, ctype):
        """GET  /api/ai/device            设备画像
           GET  /api/ai/recommend        路线推荐
           GET  /api/ai/deps             用户态包 + 运行库 + 驱动清单 + provider 状态
           POST /api/ai/deps/<name> {"action":"install"|"uninstall"}   （admin+）
           POST /api/ai/ocr/test {"engine"?}                          真实识别一次
        """
        if r1 == "device" and method == "GET":
            return self._json(ai_device())
        if r1 == "recommend" and method == "GET":
            return self._json(sysinfo.recommend(sysinfo.device_profile()))
        if r1 == "ocr" and r2 == "test" and method == "POST":
            name = str(body.get("engine") or "").strip()
            provs = {p.name: p for p in ai_deps.build_chain(_db.get_setting, DATA_DIR)}
            p = provs.get(name) if name else ai_deps.active_provider(_db.get_setting, DATA_DIR)
            if not p or not p.available():
                return self._json({"ok": False, "error": "引擎 %s 未就绪（未配置或未安装）" % (name or "自动")})
            return self._json(p.test())
        if r1 == "deps":
            prof = sysinfo.device_profile()
            if not r2 and method == "GET":
                return self._json(ai_deps_status(prof))
            if r2 and r2 not in ai_deps.PACKAGES:
                raise ApiError("DEP_NOT_FOUND", "未知依赖：%s" % r2, 404)
            if r2 and method == "GET":
                out = ai_deps.installed(r2, DATA_DIR)
                asset, why = ai_deps.pick_asset(r2, prof)
                out.update({"compatible": bool(asset) or ai_deps.PACKAGES[r2].get("kind") == "system",
                            "reason": why, "kind": ai_deps.PACKAGES[r2].get("kind", "userland"),
                            "appcenter_pkg": ai_deps.PACKAGES[r2].get("appcenter_pkg", "")})
                return self._json(out)
            if r2 and method == "POST" and body.get("action") in ("install", "uninstall"):
                self._ai_admin_guard()
                try:
                    spec = ai_deps.PACKAGES[r2]
                    if spec.get("kind") == "system":
                        # 系统包不自动装：返回应用中心深链，由用户确认安装
                        pkg = spec.get("appcenter_pkg", "")
                        return self._json({"installed": ai_deps.installed(r2, DATA_DIR)["ok"], "kind": "system",
                                            "appcenter_pkg": pkg, "deep_link": "trim://appcenter/driver/%s" % pkg if pkg else "",
                                            "message": "系统包需从应用中心安装：%s" % spec.get("label", r2)})
                    if body["action"] == "install":
                        out = ai_deps.install(r2, DATA_DIR, ai_deps.extra_hosts_from_settings(_db.get_setting),
                                              mirror_prefix=ai_deps.mirror_prefix_from_settings(_db.get_setting),
                                              profile=prof)
                        return self._json(out)
                    return self._json(ai_deps.uninstall(r2, DATA_DIR))
                except ai_deps.DepError as e:
                    raise ApiError("DEP_ERROR", str(e), 422) from e
        if r1 == "redistill" and method == "POST":
            # 权限：admin 及以上（Bearer token uid=0 超级视角放行）
            self._ai_admin_guard()
            n = 0
            for c in _db.list_collections(self.uid):
                cid = int(c["id"])
                if self.uid and _db.collection_role(cid, self.uid) in ("", "reader"):
                    continue
                for d in _db.list_documents(cid, limit=10000):
                    if int(d.get("chunk_count") or 0) > 0:
                        doc = _db.get_document(d["id"])
                        if doc and _db.requeue_document(doc["id"]):
                            n += 1
            _queue.kick()
            return self._json({"queued": n})
        if r1 == "distill-events" and method == "POST":
            # 会话事件蒸馏（v0.11）：work_events → knowledge(session_digest)，幂等；v0.12 优先 LLM
            self._ai_admin_guard()
            return self._json(event_distill.distill_events(_db, get_setting=_db.get_setting))
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _source_collection(self, sid: int) -> int:
        s = _db.get_source(sid)
        if not s:
            raise ApiError("SOURCE_NOT_FOUND", "抓取源不存在", 404, sourceId=sid)
        return int(s["collection_id"])

    def _route_sources(self, method, r0, r1, r2, q, body, raw, ctype):
        if r0 == "folders":
            if method != "GET":
                raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
            return self._json(list_authorized())
        if not r1 and method == "GET":
            out = list_sources(q)
            out["items"] = [s for s in out["items"] if self._can_read(s["collection_id"])]
            return self._json(out)
        if not r1 and method == "POST":
            self._require(_int_or(body.get("collectionId")), "editor")
            return self._reply(self, create_source(body))
        if r1 and not r2 and method == "PATCH":
            sid = self._int(r1, "sourceId")
            self._require(self._source_collection(sid), "editor")
            return self._json(patch_source(sid, body))
        if r1 and not r2 and method == "DELETE":
            sid = self._int(r1, "sourceId")
            self._require(self._source_collection(sid), "editor")
            return self._json(delete_source(sid, q))
        if r1 and r2 == "scan" and method == "POST":
            sid = self._int(r1, "sourceId")
            self._require(self._source_collection(sid), "editor")
            return self._reply(self, scan_source_now(sid))
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_memories(self, method, r0, r1, r2, q, body, raw, ctype):
        if r0 == "threads":
            if not r1 and method == "GET":
                return self._json(list_threads(q))
            if not r1 and method == "POST":
                return self._reply(self, create_thread(body))
            if r1 and not r2 and method == "GET":
                return self._json(get_thread(self._int(r1, "threadId")))
            if r1 and not r2 and method == "DELETE":
                return self._json(delete_thread(self._int(r1, "threadId")))
            if r1 and r2 == "messages" and method == "POST":
                return self._reply(self, add_message(self._int(r1, "threadId"), body))
            raise ApiError("NOT_FOUND", "资源不存在", 404)
        if not r1 and method == "GET":
            return self._json(list_memories(q))
        if not r1 and method == "POST":
            return self._reply(self, create_memory(body))
        if r1 and not r2 and method == "PATCH":
            return self._json(patch_memory(self._int(r1, "memoryId"), body))
        if r1 and not r2 and method == "DELETE":
            return self._json(delete_memory(self._int(r1, "memoryId")))
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _events_query(self, q: dict):
        """GET /api/events 的查询分支（拆出降圈复杂度）。"""
        uid = self.uid if q.get("scope") == "mine" else None
        cid = _q_int(q, "collectionId", None)
        return self._json({"items": _db.list_events(
            uid, (q.get("sessionId") or "").strip(), (q.get("action") or "").strip(),
            cid, _q_int(q, "limit", 100))})

    def _route_events(self, method, r0, r1, r2, q, body, raw, ctype):
        """v0.10 工作事件层：POST 写入 / GET 查询 / GET stats 聚合 / DELETE prune。"""
        if r1 == "stats" and method == "GET":
            return self._json(_db.event_stats(_q_int(q, "days", 30)))
        if r1 == "prune" and method == "DELETE":
            n = _db.prune_events(_q_int(q, "keepDays", 180))
            return self._json({"ok": True, "pruned": n})
        if not r1 and method == "POST":
            action = str(body.get("action") or "").strip()
            if action not in _db._EVENT_ACTIONS:
                raise ApiError("VALIDATION", f"action 只能是 {'/'.join(_db._EVENT_ACTIONS)}", 422)
            cid = _q_int(body, "collectionId", None)
            eid = _db.add_event(self.uid, str(body.get("sessionId") or ""),
                                str(body.get("channel") or "mcp"), action,
                                str(body.get("objectType") or ""), str(body.get("objectRef") or ""),
                                cid, str(body.get("result") or "ok"), str(body.get("detail") or ""))
            return self._json({"id": eid}, 201)
        if not r1 and method == "GET":
            return self._events_query(q)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_feedback(self, method, r0, r1, r2, q, body, raw, ctype):
        """v0.10 记忆使用反馈：POST 上报 / GET stats 聚合（含 experiment 对照拆分）。"""
        if r1 == "stats" and method == "GET":
            return self._json(_db.feedback_stats((q.get("experiment") or "").strip()))
        if not r1 and method == "POST":
            mid = body.get("memoryId")
            eid = body.get("eventId")
            # 悬空引用宽容：记忆可能已删（与 MCP _tool_events 同策略），反馈本身仍有效
            try:
                if mid and not _db.get_memory(int(mid)):
                    mid = None
                mid_i = int(mid) if mid else None
                eid_i = int(eid) if eid else None
            except (TypeError, ValueError):
                raise ApiError("VALIDATION", "memoryId/eventId 必须是整数", 422)
            fid = _db.add_feedback(self.uid, mid_i, eid_i,
                                   bool(body.get("used")), bool(body.get("helpful")),
                                   str(body.get("experiment") or ""), str(body.get("note") or ""))
            return self._json({"id": fid}, 201)
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_tokens(self, method, r0, r1, r2, q, body, raw, ctype):
        if not r1 and method == "GET":
            return self._json(list_tokens())
        if not r1 and method == "POST":
            return self._reply(self, create_token(body))
        if r1 and method == "DELETE":
            delete_token(self._int(r1, "tokenId"))
            return self._json({"ok": True})
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_queue(self, method, r0, r1, r2, q, body, raw, ctype):
        if method == "GET":
            return self._json(_queue.status())
        raise ApiError("NOT_FOUND", "资源不存在", 404)

    def _route_knowledge(self, method, r0, r1, r2, q, body, raw, ctype):
        """知识条目：GET /api/knowledge?collectionId&kind&limit —— LLM 供 AI 检索。"""
        if method != "GET":
            raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
        cid = _q_int(q, "collectionId", None)
        if cid:
            self._require(cid, "reader")
            scope = None
        else:
            scope = self._can_read_ids()
        kind = (q.get("kind") or "").strip() or None
        limit = min(_q_int(q, "limit", 50), 200)
        return self._json({"items": _db.knowledge_list(cid, kind, uid_scope=scope, limit=limit)})

    def _route_kg(self, method, r0, r1, r2, q, body, raw, ctype):
        """知识图谱：GET /api/kg/graph?collectionId&limit | GET /api/kg/entity/:id。"""
        if method != "GET":
            raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
        if r1 == "entity":
            node = _db.kg_entity(self._int(r2, "nodeId"), uid_scope=self._can_read_ids())
            if not node:
                raise ApiError("NOT_FOUND", "实体不存在", 404)
            return self._json(node)
        cid = _q_int(q, "collectionId", None)
        if cid:
            self._require(cid, "reader")
            scope = None
        else:
            scope = self._can_read_ids()
        top = min(_q_int(q, "limit", 60), 300)
        return self._json(_db.kg_graph(cid, uid_scope=scope, top=top))

    def _route_batch(self, method, r0, r1, r2, q, body, raw, ctype):
        """批量建源：POST /api/batch/sources {paths:[..], collectionId, kind, excludeGlob}
        返回逐路径结果（ok/sourceId/error）；全部失败返 422。"""
        if method != "POST" or r1 != "sources":
            raise ApiError("METHOD_NOT_ALLOWED", "方法不允许", 405)
        paths = body.get("paths") if isinstance(body, dict) else None
        if not isinstance(paths, list) or not paths or len(paths) > 64:
            raise ApiError("VALIDATION", "paths 必须是非空数组（≤64 项）", 422)
        cid = _int_or(body.get("collectionId"))
        if cid:
            self._require(cid, "editor")
        else:
            self._require_any_editor()
        out = []
        for p in paths[:64]:
            if not isinstance(p, str) or not p.strip():
                out.append({"path": p, "ok": False, "error": "路径不能为空"})
                continue
            try:
                src = create_source({**body, "path": p.strip(), "collectionId": cid})
                row = src[0] if isinstance(src, tuple) else src
                sid = int(row["id"]) if row is not None else 0
                if sid:
                    scan_source_now(sid)  # 批量建源后立即扫描，用户要的是“选完自动处理”
                out.append({"path": p.strip(), "ok": True, "sourceId": sid})
            except ApiError as e:
                out.append({"path": p.strip(), "ok": False, "error": e.message})
        failed = [o for o in out if not o["ok"]]
        result = {"results": out, "created": len(out) - len(failed), "failed": len(failed)}
        return self._json(result, 422 if len(failed) == len(out) else 200)

    @staticmethod
    def _int(s, field):
        try:
            return int(s)
        except (TypeError, ValueError):
            raise ApiError("VALIDATION", "%s 必须是整数" % field, 422) from None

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