#!/usr/bin/env python3
"""UI 渲染门禁：起本地实例（复用 smoke 的 /tmp/kbtest），桥接到 TCP，用 playwright 逐视图真实渲染并截图。
用法: python3 scripts/ui_shots.py [--dark] [--out /tmp/uishots]
门禁断言：每个视图 .view 容器非空且无运行时错误（pageerror / console.error），侧栏导航项 >= 8。
"""
import argparse, os, socket, subprocess, sys, threading, time, json, http.server, socketserver, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "fpk", "app")
D = "/tmp/kbtest"
SOCK = os.path.join(D, "app.sock")


def _mkdir(p):
    try:
        os.makedirs(p, exist_ok=True)
    except OSError as e:
        print("mkdir failed:", e)


def _read(p):
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError as e:
        print("read failed:", e)
        return b""


def _listdir(p):
    try:
        return os.listdir(p) if os.path.isdir(p) else []
    except OSError:
        return []

def ensure_server():
    """确保本地实例在跑（自管生命周期）；返回（proc_or_None, newly_started）。
    残留清理 + 启动与 start_server 同逻辑，但先探测活 socket 避免重复起。"""
    def alive():
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(1)
            s.connect(SOCK); s.sendall(b"GET /api/health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            ok = b"200" in s.recv(200); s.close(); return ok
        except OSError:
            return False
    if alive():
        return None, False
    return start_server(), True


class Bridge(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - base signature
        pass
    def _relay(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(SOCK)
        body = b""
        n = int(self.headers.get("Content-Length") or 0)
        if n: body = self.rfile.read(n)
        # 必须剥掉 Connection/Host：浏览器带 keep-alive，若原样转发会与 close 冲突，server 不关连接导致 recv 挂到超时
        skip = ("host", "connection", "content-length", "accept-encoding")
        fwd = "".join(f"{k}: {v}\r\n" for k, v in self.headers.items() if k.lower() not in skip)
        req = f"{self.command} {self.path} HTTP/1.1\r\n{fwd}Host: x\r\nX-Trim-Userid: 0\r\nConnection: close\r\n" + (f"Content-Length: {len(body)}\r\n" if body else "") + "\r\n"
        s.sendall(req.encode() + body)
        chunks = []
        s.settimeout(10)
        try:
            while True:
                b = s.recv(65536)
                if not b: break
                chunks.append(b)
        except socket.timeout:
            pass
        s.close()
        data = b"".join(chunks)
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        status = int(lines[0].split()[1]) if lines else 502
        hdrs = {}
        for ln in lines[1:]:
            k, _, v = ln.decode("latin1").partition(":")
            hdrs[k.strip()] = v.strip()
        self.send_response(status)
        for k, v in hdrs.items():
            if k.lower() in ("transfer-encoding", "connection", "content-length"): continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(rest)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(rest)
        except (BrokenPipeError, ConnectionResetError):
            pass
    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _relay

def start_server():
    """自起 server（与 smoke_local.sh 同方式：独立数据目录、setsid、pidfile），返回 pid。"""
    if os.path.exists(SOCK):
        try:
            with urllib.request.urlopen("http://127.0.0.1:1/", timeout=0.1):
                pass
        except Exception:
            pass
    d = os.path.join(D, "data")
    _mkdir(d)
    env = dict(os.environ, TRIM_PKGVAR=d, RUNIUKB_SOCKET=SOCK)
    try:
        log = open(os.path.join(D, "server.log"), "a")
    except OSError as e:
        print("log open failed:", e)
        log = subprocess.DEVNULL
    p = subprocess.Popen([sys.executable, "server.py"], cwd=APP, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(50):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.connect(SOCK); s.close(); return p
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def stop_server(p):
    try:
        os.killpg(p.pid, 9)
    except OSError:
        pass
    try:
        os.unlink(SOCK)
    except OSError:
        pass


def start_bridge(port):
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", port), Bridge)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

VIEWS = ["overview", "collections", "documents", "search", "sources", "knowledge", "memory", "settings", "users"]

def run(dark, out, port):
    _mkdir(out)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        exe = os.environ.get("KB_CHROMIUM") or next(
            (os.path.expanduser(f"~/.cache/ms-playwright/chromium_headless_shell-{v}/chrome-headless-shell-linux64/chrome-headless-shell")
             for v in ("1234", "1228", "1169")
             if os.path.exists(os.path.expanduser(f"~/.cache/ms-playwright/chromium_headless_shell-{v}/chrome-headless-shell-linux64/chrome-headless-shell"))),
            None)
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 820}, color_scheme="dark" if dark else "light", locale="zh-CN")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        # seed：建一个库 + 上传一个 fixture，让列表页不空
        base = f"http://127.0.0.1:{port}"
        def api(method, path, body=None):
            req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                return {"_err": e.code, "body": e.read()[:200]}
        cols = api("GET", "/api/collections").get("items", [])
        cid = next((c["id"] for c in cols if c["name"] == "UI 渲染测试"), None)
        if not cid:
            cid = api("POST", "/api/collections", {"name": "UI 渲染测试", "description": "用于截图与渲染门禁"}).get("id")
        docs = api("GET", f"/api/collections/{cid}/documents").get("items", [])
        if not docs:
            fx = os.path.join(ROOT, "scripts", "fixtures")
            cand = [f for f in _listdir(fx) if f.endswith((".pdf", ".docx", ".md", ".txt"))]
            if cand:
                fp = os.path.join(fx, cand[0])
                import mimetypes
                boundary = "----kbui"
                data = _read(fp)
                body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{os.path.basename(fp)}\"\r\nContent-Type: {mimetypes.guess_type(fp)[0] or 'application/octet-stream'}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
                req = urllib.request.Request(base + f"/api/documents?collectionId={cid}", method="POST", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
                try: urllib.request.urlopen(req, timeout=10)
                except Exception as e: errors.append(f"seed upload: {e}")
        for _ in range(30):
            if api("GET", f"/api/collections/{cid}/documents").get("items") and all(d.get("status") == "ready" for d in api("GET", f"/api/collections/{cid}/documents")["items"]): break
            time.sleep(0.3)
        # 预置搜索结果，让 search 视图有内容可渲染
        page.goto(base + "/")
        page.wait_for_selector("nav a", timeout=5000)
        nav = page.eval_on_selector_all("nav a[data-view]", "els => els.map(e => e.dataset.view)")
        missing = [v for v in VIEWS if v not in nav]
        # 侧栏
        page.screenshot(path=os.path.join(out, "0-sidebar.png"), full_page=False)
        for v in VIEWS:
            page.evaluate(f"go('{v}')")
            page.wait_for_timeout(450)
            view = page.query_selector(".view")
            ok = view is not None and len(view.inner_text().strip()) > 0
            if v == "search":
                q = page.query_selector("#searchQ")
                if q:
                    q.fill("知识")
                    page.evaluate("doSearch()")
                    page.wait_for_timeout(450)
                else:
                    errors.append("search view: #searchQ missing")
            if v == "documents" and cid:
                page.evaluate(f"go('documents', {cid})")
                page.wait_for_timeout(450)
            page.screenshot(path=os.path.join(out, f"{v}.png"), full_page=True)
            print(f"  {'OK ' if ok else 'EMPTY'} {v}")
            if not ok: errors.append(f"view {v} rendered empty")
        b.close()
        return nav, missing, errors

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dark", action="store_true")
    ap.add_argument("--out", default="/tmp/uishots" + ("-dark" if "--dark" in sys.argv else ""))
    ap.add_argument("--port", type=int, default=18777)
    a = ap.parse_args()
    # 无 root 容器：用户态解包的 chromium 依赖库（libnspr4/libnss3/libasound）
    libp = os.path.expanduser("~/local/chromelibs/usr/lib/x86_64-linux-gnu")
    if os.path.isdir(libp) and not os.environ.get("KB_LIBS_SET"):
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = libp + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        env["KB_LIBS_SET"] = "1"
        os.execve(sys.executable, [sys.executable] + sys.argv, env)  # 动态链接器只认启动时环境
    srv = start_bridge(a.port)
    proc = None
    try:
        proc, _new = ensure_server()
        nav, missing, errors = run(a.dark, a.out, a.port)
    finally:
        srv.shutdown()
        if proc: stop_server(proc)
    print("nav:", nav)
    print("missing views:", missing or "none")
    print("errors:", len(errors))
    for e in errors[:20]: print("  -", e)
    print(f"screenshots → {a.out}")
    sys.exit(1 if (missing or errors) else 0)

if __name__ == "__main__":
    main()
