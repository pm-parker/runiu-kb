#!/usr/bin/env python3
"""儒牛知识库 · 网页抓取（v0.5.0 多源抓取）。

喵喵知识库「联动喵喵搜索多源抓取」的飞牛对应：飞牛无内置搜索 API，所以多源 =
  1. 单 URL 抓取（POST /api/documents {url}）—— 抓正文直接入库
  2. 网站抓取源（source.kind='web'）—— 从起点页递归抓同站链接，按 interval 增量

设计约束：
- 纯标准库 urllib（无 requests）；超时/大小上限/重定向次数全有界
- 只抓 http/https；拒绝环回/链路本地/元数据地址（SSRF 防护），除非 allow_private=1
- 正文提取复用 extractor._extract_html；去导航/脚注靠 heuristics（取 <article>/<main>/最长 <p> 密度块）
- 同站约束：默认只跟随与起点同 host 的链接（防跳到外站爬个没完）
"""
import fnmatch
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

import extractor

UA = "runiu-kb/0.5 (+https://github.com/runiu/runiu-kb)"
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 15.0
MAX_REDIRECTS = 5
MAX_DEPTH = 3
MAX_PAGES_PER_CRAWL = 200

_KIND_WEB = "web"


class WebError(Exception):
    pass


# ------------------------------------------------------------------ SSRF 防护
def _is_private(host: str) -> bool:
    """环回/私网/链路本地/CGNAT/元数据地址。用标准库 ipaddress 判断，不手写前缀。"""
    h = host.strip("[]").lower()
    if h in ("localhost", "metadata.google.internal") or h.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        infos = socket.getaddrinfo(h, None)
    except (socket.gaierror, OSError, ValueError):
        return True  # 解析不了也拒绝（可能是内网域名）
    for info in infos:
        ip_str = str(info[4][0])
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return True
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified):
            return True
        if isinstance(ip, ipaddress.IPv6Address):
            # ::ffff:a.b.c.d 映射地址 / 6to4 / Teredo 内嵌的 IPv4 也要查
            if ip.ipv4_mapped and ipaddress.ip_address(ip.ipv4_mapped).is_private:
                return True
            if ip.sixtofour and ipaddress.ip_address(ip.sixtofour).is_private:
                return True
            if ip.teredo and any(ipaddress.ip_address(x).is_private for x in ip.teredo):
                return True
    return False


def _resolve_ips(host: str) -> list:
    try:
        return sorted({str(i[4][0]) for i in socket.getaddrinfo(host.strip("[]"), None)})
    except (socket.gaierror, OSError, ValueError):
        return []


def safe_url(url: str, allow_private: bool = False) -> str:
    """校验并规范化 URL；不安全抛 WebError。"""
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https"):
        raise WebError("只支持 http/https： %s" % url)
    if not u.hostname:
        raise WebError("URL 缺少主机名")
    if not allow_private and _is_private(u.hostname):
        raise WebError("拒绝访问内网/环回地址（防 SSRF）：%s → %s；确需抓取内网站点请勾选「允许内网」"
                       % (u.hostname, ", ".join(_resolve_ips(u.hostname)) or "解析失败"))
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path or "/", u.query, ""))


# ------------------------------------------------------------------ 抓取
def _read_limited(resp, limit: int) -> bytes:
    out = bytearray()
    while len(out) < limit:
        b = resp.read(min(65536, limit - len(out)))
        if not b:
            break
        out += b
    if len(out) >= limit:
        raise WebError("页面超过 %d MiB 上限" % (limit // (1024 * 1024)))
    return bytes(out)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """手动处理重定向，便于每跳都做 SSRF 校验。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def fetch(url: str, allow_private: bool = False) -> dict:
    """抓一个 URL。返回 {url(final), status, content_type, title, text, links}。"""
    cur = safe_url(url, allow_private)
    opener = urllib.request.build_opener(_NoRedirect)
    for _hop in range(MAX_REDIRECTS + 1):
        req = urllib.request.Request(cur, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8",
                                                   "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6"})
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:
                status = resp.status
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = _read_limited(resp, MAX_BYTES)
                final = resp.geturl()
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                if not loc:
                    raise WebError("重定向缺少 Location") from e
                cur = safe_url(urllib.parse.urljoin(cur, loc), allow_private)
                continue
            raise WebError("HTTP %d %s" % (e.code, e.reason)) from e
        except urllib.error.URLError as e:
            raise WebError("连接失败：%s" % getattr(e, "reason", e)) from e
        except (TimeoutError, socket.timeout) as e:
            raise WebError("请求超时（%ds）" % int(TIMEOUT)) from e
        except (ConnectionError, OSError) as e:
            raise WebError("网络错误：%r" % e) from e
        break
    else:
        raise WebError("重定向超过 %d 次" % MAX_REDIRECTS)

    if "html" not in ctype and not raw.lstrip().lower().startswith((b"<!doctype", b"<html")):
        # 非 HTML：按文本处理（markdown / txt / json / xml 等）
        text = extractor._extract_text(raw)
        return {"url": final, "status": status, "content_type": ctype, "title": _guess_title(url),
                "text": text, "links": []}
    html = raw.decode("utf-8", "replace") if b"charset=utf-8" in raw[:2048].lower() or True else ""
    # 编码探测：meta charset
    m = re.search(rb'charset=["\']?([a-zA-Z0-9_-]+)', raw[:4096])
    if m:
        enc = m.group(1).decode("ascii", "replace").lower()
        if enc not in ("utf-8", "utf8"):
            try:
                html = raw.decode(enc, "replace")
            except LookupError:
                pass
    title = _title(html)
    text = extract_article(html)
    links = same_site_links(final, html)
    return {"url": final, "status": status, "content_type": ctype, "title": title,
            "text": text, "links": links}


def _guess_title(url: str) -> str:
    p = urllib.parse.urlsplit(url).path.rstrip("/")
    return urllib.parse.unquote(p.rsplit("/", 1)[-1]) or url


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if not m:
        m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S | re.I)
    if not m:
        return ""
    t = re.sub(r"<[^>]+>", "", m.group(1))
    return (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ").strip())[:200]


# ------------------------------------------------------------------ 正文提取
_BLOCK = re.compile(r"</?(?:p|div|section|article|main|aside|nav|header|footer|li|tr|h[1-6]|br|blockquote|pre|td|th)\b[^>]*>", re.I)
_SKIP = re.compile(r"<(script|style|noscript|svg|iframe|form|nav|footer|header|aside|head)\b[^>]*>.*?</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def _text_len(s: str) -> int:
    return len(_WS.sub(" ", _TAG.sub("", s)).strip())


def extract_article(html: str) -> str:
    """启发式正文：优先 <article>/<main>，否则按 <p> 密度选最重 <div>；最后整页去标签。
    不追求 Readability 级精度，目标是检索可用（分块后关键词能命中）。"""
    html = _SKIP.sub(" ", html)
    # 1. 语义容器
    for tag in ("article", "main"):
        blocks = re.findall(r"<%s\b[^>]*>(.*?)</%s>" % (tag, tag), html, re.S | re.I)
        if blocks:
            cand = max(blocks, key=_text_len)
            if _text_len(cand) >= 200:
                return _clean(cand)
    # 2. <p> 文本总量（典型文章页：段落承载正文）
    paras = re.findall(r"<p\b[^>]*>(.*?)</p>", html, re.S | re.I)
    ptxt = [_text_len(p) for p in paras]
    if sum(ptxt) >= 300:
        # 取包含最多 <p> 文本的 <div>（正文容器）
        divs = re.findall(r"<div\b[^>]*>(.*?)</div>", html, re.S | re.I)
        best, best_score = "", 0
        for d in divs:
            score = sum(_text_len(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", d, re.S | re.I))
            if score > best_score:
                best, best_score = d, score
        if best_score >= 300:
            return _clean(best)
        return _clean("\n".join(paras))
    # 3. 兜底：整页
    return _clean(html)


def _clean(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</(p|div|li|h[1-6]|tr|blockquote|pre|section|article)>", "\n", s, flags=re.I)
    s = re.sub(r"<(h[1-6])\b[^>]*>", lambda m: "\n" + "#" * int(m.group(1)[1]) + " ", s, flags=re.I)
    s = _BLOCK.sub(" ", s)
    s = _TAG.sub("", s)
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'"))
    s = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))) if int(m.group(1)) < 0x110000 else "", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


# ------------------------------------------------------------------ 链接
def same_site_links(base_url: str, html: str) -> list:
    """页面内与 base 同 host 的 http(s) 链接，去重、去锚点、去常见非页资源。"""
    bu = urllib.parse.urlsplit(base_url)
    out, seen = [], set()
    for href in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)', html, re.I):
        full = urllib.parse.urljoin(base_url, href.strip())
        u = urllib.parse.urlsplit(full)
        if u.scheme not in ("http", "https") or u.netloc != bu.netloc:
            continue
        path = u.path
        if re.search(r"\.(zip|gz|tar|rar|7z|exe|dmg|pkg|apk|iso|img|pdf|docx?|pptx?|xlsx?|epub|mp[34]|mkv|avi|mov|wav|ogg|jpe?g|png|gif|webp|svg|ico|css|js|json|xml|rss|atom|txt|csv)(\?|$)", path, re.I):
            continue
        key = urllib.parse.urlunsplit((u.scheme, u.netloc, path.rstrip("/") or "/", u.query, ""))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def normalize_url(url: str) -> str:
    """入库比对用的规范化 URL：scheme/host 小写、去 fragment、去尾斜杠、
    末段 index.html/index.htm/index.php 视为目录页（避免 / 与 /index.html 各入库一次）。"""
    u = urllib.parse.urlsplit(url.strip())
    path = u.path.rstrip("/") or "/"
    last = path.rsplit("/", 1)[-1].lower()
    if last in ("index.html", "index.htm", "index.php"):
        path = path[: -len(last)] or "/"
    return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), path, u.query, ""))


# ------------------------------------------------------------------ 网站抓取源
def _crawl_enqueue(links, page_url, depth, max_depth, seen, queue):
    """同站链接入 BFS 队列（normalize 后去重）。"""
    if depth >= max_depth:
        return
    for link in links:
        n = normalize_url(link)
        if n not in seen:
            seen.add(n)
            queue.append((link, depth + 1))


def _crawl_store(db, data_dir, src, page, content, existing, stat):
    """单页入库：已存在且 sha 同 → skipped；sha 变 → 覆盖副本 + requeue；新 → 先落盘再建行。返回 'added'/'updated'/'skipped'。"""
    import hashlib
    import time
    norm = normalize_url(page["url"])
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    d = existing.get(norm)
    if d and d.get("sha256") == sha and d.get("status") != "failed":
        stat["skipped"] += 1
        return "skipped"
    if d:
        store_web_copy(data_dir, norm, content)
        db.set_document_sha(d["id"], sha, int(time.time()), len(content.encode("utf-8")))
        if d.get("status") != "queued":
            db.requeue_document(d["id"])
        stat["updated"] += 1
        return "updated"
    # 先落盘再建行（避免队列在文件写入前捞到 queued 文档）
    path = store_web_copy(data_dir, norm, content)
    did = db.create_web_document(src["collection_id"], _doc_name(page["title"], norm),
                                 len(content.encode("utf-8")), sha, norm, path)
    existing[norm] = db.get_document(did) or {}
    stat["added"] += 1
    return "added"


def crawl_source(db, src: dict, kick=None, data_dir: str = "/data") -> dict:
    """按 source.kind='web' 抓取：从 src.url 出发 BFS，depth ≤ MAX_DEPTH，只跟同站。
    返回 {added, updated, skipped, failed, pages, error}。
    入库：documents.source='web' + source_url=规范化 URL + source_path=副本文件；已存在且正文 sha 变 → requeue。"""
    stat = {"added": 0, "updated": 0, "skipped": 0, "failed": 0, "pages": 0, "error": ""}
    root = src.get("url") or src.get("path") or ""
    try:
        start = safe_url(root, allow_private=bool(src.get("allow_private")))
    except WebError as e:
        stat["error"] = str(e)
        db.set_source_scan(src["id"], 0, stat["error"])
        return stat
    max_pages = min(_int_or(src.get("max_pages"), MAX_PAGES_PER_CRAWL), MAX_PAGES_PER_CRAWL)
    max_depth = min(_int_or(src.get("depth"), MAX_DEPTH), MAX_DEPTH)
    include = (src.get("include_pattern") or "").strip()
    exclude = (src.get("exclude_pattern") or "").strip()
    glob_excl = [p.strip() for p in (src.get("exclude_glob") or "").replace(",", "\n").split("\n") if p.strip()]
    # 查重按 source_url（v0.5.0 早期把 URL 存在 source_path，后改为存副本路径——两者都兼容做 key）
    existing = {}
    for d in db.web_documents(src["collection_id"]):
        existing[normalize_url(d["source_url"] or d["source_path"])] = d
    queue = [(start, 0)]
    seen = {normalize_url(start)}
    stat["pages"] = 0
    while queue and stat["pages"] < max_pages and not _stop_requested():
        url, depth = queue.pop(0)
        norm = normalize_url(url)
        if include and not re.search(include, norm):
            stat["skipped"] += 1
            continue
        if exclude and re.search(exclude, norm):
            stat["skipped"] += 1
            continue
        if glob_excl and any(fnmatch.fnmatch(norm, p) for p in glob_excl):
            stat["skipped"] += 1
            continue
        try:
            page = fetch(url, allow_private=bool(src.get("allow_private")))
        except WebError as e:
            stat["failed"] += 1
            if not stat["error"]:
                stat["error"] = "%s: %s" % (url, e)
            continue
        stat["pages"] += 1
        text = page["text"]
        if len(text.strip()) < 30:
            stat["skipped"] += 1
        else:
            _crawl_store(db, data_dir, src, page, "# %s\n%s" % (page["title"], text), existing, stat)
        _crawl_enqueue(page["links"], norm, depth, max_depth, seen, queue)
    db.set_source_scan(src["id"], len(existing) + stat["added"], stat["error"])
    if kick and (stat["added"] or stat["updated"]):
        kick()
    return stat


def _stop_requested() -> bool:
    return False


def _int_or(v, default: int) -> int:
    try:
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _doc_name(title: str, url: str) -> str:
    """入库文件名：标题.md（标题为空则用 URL 末段）。标题做安全清洗。"""
    name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (title or "").strip())[:80].strip(" ._") or _guess_title(url)
    return (name + ".md")[:120]


def store_web_copy(data_dir: str, key: str, content: str) -> str:
    """网页正文落到 <data_dir>/web/<key>.md（同 key 覆盖更新），返回路径。
    key 用 URL 的 sha256 前 24 位而非 doc_id：这样能在创建 documents 行**之前"先落盘，
    避免 ingest 队列在文件写入前就捞到 queued 文档（实测竞态：source_path 还是 URL 时 isfile 失败）。"""
    import hashlib
    import os
    web_dir = os.path.join(data_dir, "web")
    try:
        os.makedirs(web_dir, exist_ok=True)
    except OSError as e:
        raise WebError("创建 web/ 目录失败：%r" % e) from e
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    path = os.path.join(web_dir, "%s.md" % h)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        raise WebError("写入网页副本失败：%r" % e) from e
    return path


def web_copy_path(data_dir: str, key: str) -> str:
    import hashlib
    import os
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return os.path.join(data_dir, "web", "%s.md" % h)


def fetch_one(url: str, allow_private: bool = False) -> dict:
    """单 URL 入库前预览/抓取（POST /api/fetch）。返回 fetch() 结果，不含写入。"""
    return fetch(url, allow_private)
