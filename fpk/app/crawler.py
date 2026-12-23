#!/usr/bin/env python3
"""儒牛知识库 · 授权目录抓取（v0.3.0）。

机制（真机实证 2026-12-22，见 docs/design.md §11）：
  用户在飞牛文件管理「授权应用访问」→ trimacl 给包用户加 ACE → 包用户 POSIX 直读目录。
  fnos_api.user_folders()/shared_folders() 经 trim socket 即时列出授权根；环境变量
  TRIM_DATA_ACCESSIBLE_PATHS 只在应用重启时注入，作兜底。

抓取 = 增量扫描：遍历授权目录下受支持类型的文件，按 source_path 比对：
  - 新路径 → 入库 queued（队列从 source_path 直读，不复制到 uploads/）
  - 已有且 mtime+size 未变 → 跳过
  - 已有但变了 → 先算 sha，sha 变才 requeue（mtime 触碰但内容不变不重跑）
  - 库里有、盘上没了 → 保留文档（用户可在 UI 删），避免误删；只计数上报
"""
import datetime
import fnmatch
import hashlib
import os
import threading
import time

import fnos_api
import webfetch

SUPPORTED_EXT = {".pdf", ".docx", ".pptx", ".xlsx", ".epub", ".txt", ".md", ".html", ".htm", ".json", ".csv",
                 ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
SKIP_DIRS = {"@eaDir", "#recycle", ".thumbnails", "@Recycle", ".git", "node_modules", "__pycache__"}
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FILES_PER_SCAN = 2000
MIME = {".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".epub": "application/epub+zip",
        ".html": "text/html", ".htm": "text/html", ".md": "text/markdown", ".txt": "text/plain",
        ".json": "application/json", ".csv": "text/csv",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".bmp": "image/bmp",
        ".tif": "image/tiff", ".tiff": "image/tiff", ".webp": "image/webp"}


class CrawlError(Exception):
    pass


def _discover_uids(uid: int = 0) -> list:
    """确定要查询哪些飞牛用户的授权目录。
    网关请求带 X-Trim-Userid (如 1000)；Bearer token / 后台调度无 uid (0) 时，
    飞牛 API 对 uid=0 会报 Appstore Error，因此补充本机普通用户 uid（1000..60000，通常是 1000）。"""
    uids = []
    if uid and uid > 0:
        uids.append(int(uid))
    try:
        import pwd
        for p in pwd.getpwall():
            if 1000 <= p.pw_uid < 60000 and p.pw_uid not in uids:
                uids.append(p.pw_uid)
    except (ImportError, OSError):
        uids.append(1000)
    if not uids:
        uids.append(1000)
    return uids


def authorized_roots(uid: int = 0) -> list:
    """当前授权根（用户 + 管理员共享），去重保序。trim API 不可用时退回环境变量。"""
    roots = []
    for u in _discover_uids(uid):
        try:
            roots += fnos_api.user_folders(u)
        except fnos_api.FnOsError:
            pass
    try:
        roots += fnos_api.shared_folders()
    except fnos_api.FnOsError:
        pass
    if not roots:
        env = os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS", "")
        roots = [p for p in env.replace(";", ":").split(":") if p]
    seen, out = set(), []
    for r in roots:
        r = r.rstrip("/") or "/"
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def is_under(path: str, root: str) -> bool:
    path = os.path.realpath(path)
    root = os.path.realpath(root).rstrip("/") or "/"
    return path == root or path.startswith(root + "/")


def readable_dir(path: str) -> bool:
    """包用户能否列目录（授权已生效且未回收）。"""
    try:
        with os.scandir(path) as it:
            next(iter(it), None)
        return True
    except OSError:
        return False


def semantic(labels: dict, path: str) -> str:
    return labels.get(path) or labels.get(path.rstrip("/")) or path


def _sha256_file(path: str) -> str:
    """调用方须捕获 OSError（文件被删/无权读）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def scan_source(db, src: dict, kick=None) -> dict:
    """扫描一个抓取源。返回 {added, updated, skipped, missing, unsupported, denied, error}。
    越界防护：src.path 必须在当前授权根之内，否则报 denied（授权被回收）。"""
    root = src["path"].rstrip("/") or "/"
    stat = {"added": 0, "updated": 0, "skipped": 0, "missing": 0, "unsupported": 0, "denied": 0, "excluded": 0, "error": ""}
    if root not in authorized_roots() and not any(is_under(root, r) for r in authorized_roots()):
        stat["denied"] = 1
        stat["error"] = "目录未授权给儒牛知识库（或授权已回收），请在文件管理里重新授权"
        db.set_source_scan(src["id"], 0, stat["error"])
        return stat
    if not readable_dir(root):
        stat["denied"] = 1
        stat["error"] = "无权读取目录（ACL 未生效或目录不存在）"
        db.set_source_scan(src["id"], 0, stat["error"])
        return stat
    existing = {d["source_path"]: d for d in db.folder_documents(src["collection_id"])
                if is_under(d["source_path"], root)}
    excl = [p.strip() for p in (src.get("exclude_glob") or "").replace(",", "\n").split("\n") if p.strip()]
    seen = set()
    count = 0
    try:
        for path, size, mtime in _walk(root, bool(src.get("recursive", 1))):
            seen.add(path)
            count += 1
            ext = os.path.splitext(path)[1].lower()
            if excl and _excluded(os.path.relpath(path, root), os.path.basename(path), excl):
                stat["excluded"] += 1
                continue
            if ext not in SUPPORTED_EXT:
                stat["unsupported"] += 1
                continue
            if size > MAX_FILE_BYTES:
                stat["skipped"] += 1
                continue
            d = existing.get(path)
            if d and int(d.get("source_mtime") or 0) == int(mtime) and int(d.get("size_bytes") or 0) == int(size) \
                    and d.get("status") != "failed":
                stat["skipped"] += 1
                continue
            if d:
                # 变了（或上次失败）：算 sha 判断内容是否真变
                try:
                    sha = _sha256_file(path)
                except OSError as e:
                    stat["error"] = "读取失败 %s: %r" % (os.path.basename(path), e)
                    continue
                if sha == d.get("sha256") and d.get("status") != "failed":
                    db.set_document_sha(d["id"], sha, mtime, size)
                    stat["skipped"] += 1
                    continue
                db.set_document_sha(d["id"], sha, mtime, size)
                if d.get("status") != "queued":
                    db.requeue_document(d["id"])
                stat["updated"] += 1
                continue
            # 新文件：先算 sha 再入库（upload 的幂等按 collection+sha，这里按 source_path 唯一）
            try:
                sha = _sha256_file(path)
            except OSError as e:
                stat["error"] = "读取失败 %s: %r" % (os.path.basename(path), e)
                continue
            db.create_folder_document(src["collection_id"], os.path.basename(path), MIME.get(ext, ""), size, sha, path, mtime)
            stat["added"] += 1
            if stat["added"] >= MAX_FILES_PER_SCAN:
                stat["error"] = "单次扫描超过 %d 个新文件，剩余下次再扫" % MAX_FILES_PER_SCAN
                break
    except OSError as e:
        stat["error"] = "遍历失败：%r" % e
    stat["missing"] = len(set(existing) - seen)
    db.set_source_scan(src["id"], len(existing) - stat["missing"] + stat["added"], stat["error"])
    if kick and (stat["added"] or stat["updated"]):
        kick()
    return stat


def _excluded(rel: str, name: str, patterns: list) -> bool:
    """排除模式（fnmatch）：同时匹配相对路径与文件名，任一命中即排除。"""
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat):
            return True
    return False


def _walk(root: str, recursive: bool):
    """生成 (path, size, mtime)。不 follow symlink；跳过系统/缓存目录。"""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            if recursive and e.name not in SKIP_DIRS and not e.name.startswith("."):
                                stack.append(e.path)
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue
                        st = e.stat(follow_symlinks=False)
                        yield e.path, st.st_size, int(st.st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue


class CrawlScheduler:
    """按 source.interval_sec 周期扫描（0 = 仅手动）。单线程，避免和解析队列抢 IO。"""

    def __init__(self, db, kick=None, interval=60, data_dir: str = "/data"):
        self.db = db
        self.kick = kick
        self.interval = interval
        self.data_dir = data_dir
        self._stop = None
        self._thread = None
        self.last_error = ""
        self.running = False

    def start(self):
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="crawl-sched", daemon=True)
        self._thread.start()

    def stop(self):
        if self._stop:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=5)

    def _loop(self):
        stop = self._stop
        assert stop is not None
        while not stop.is_set():
            stop.wait(self.interval)
            if stop.is_set():
                break
            try:
                self.run_due()
            except Exception:  # noqa: BLE001
                import traceback
                self.last_error = traceback.format_exc()[-500:]

    def run_due(self):
        now = time.time()
        for src in self.db.list_sources():
            if not src.get("enabled") or not src.get("interval_sec"):
                continue
            last = 0.0
            if src.get("last_scan_at"):
                try:
                    last = datetime.datetime.fromisoformat(src["last_scan_at"]).replace(tzinfo=datetime.timezone.utc).timestamp()
                except ValueError:
                    last = 0.0
            if now - last >= int(src["interval_sec"]):
                self.scan(src["id"])

    def scan(self, sid: int) -> dict:
        src = self.db.get_source(sid)
        if not src:
            raise CrawlError("抓取源不存在")
        self.running = True
        try:
            if src.get("kind") == "web":
                return webfetch.crawl_source(self.db, src, self.kick, self.data_dir)
            return scan_source(self.db, src, self.kick)
        finally:
            self.running = False

    def status(self) -> dict:
        return {"running": self.running, "lastError": self.last_error}

