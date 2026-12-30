#!/usr/bin/env python3
"""真实语料批量入库测试：上传 /tmp/corpus → 轮询解析 → 汇总结果。
用法: python3 scripts/corpus_test.py <target:testbox|heiyu> [collection_name]
凭据: ~/.config/fnos/{testbox,heiyu}.passwd
"""
import base64
import http.client
import json
import mimetypes
import os
import socket
import subprocess
import sys
import time

CORPUS = "/tmp/corpus"
FILES = [
    "arxiv_attention.pdf",     # 英文学术 PDF（文本型，15 页公式排版）
    "rfc9110.txt",             # HTTP 规范英文 txt（50 万字符）
    "hongloumeng_p1.txt",      # 中文小说 txt（72 万中文字符）
    "shiji_sample.txt",        # 中文史书 txt（节选）
    "alice.epub",              # 英文 EPUB（含图片版式）
    "sherlock.epub",           # 英文 EPUB
    "lunyu.html",              # 中文维基文库 HTML（论语）
    "daodejing.html",          # 中文维基文库 HTML（道德经）
    "zen.html",                # PEP 20 英文网页
    "wiki_fnos.html",          # Wikipedia NAS 词条（长文+表格）
    "phototest.tif",           # OCR 英文标准测试图
    "eurotext.tif",            # OCR 多语言测试图
]

MACHINE = {"testbox": "fnos-testbox", "heiyu": "fnos-heiyu"}


def ssh(target, script, timeout=120):
    """通过 socket 转发在测试机上执行 stdin 脚本（与 e2e 同款）。"""
    pw = open(os.path.expanduser(f"~/.config/fnos/{target}.passwd")).read().strip()
    fwd = f"/tmp/kbsock-{os.getpid()}"
    proc = subprocess.Popen(
        ["ssh", "-f", "-N", "-L", f"{fwd}:/vol1/@appcenter/runiu-kb/app.sock",
         MACHINE[target]])
    time.sleep(2)
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(fwd)
        s.sendall(script.encode())
        buf = b""
        s.settimeout(timeout)
        while True:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
        return buf.decode(errors="replace")
    finally:
        proc.terminate()
        os.unlink(fwd)


def req(method, path, body=None, raw=None, ctype=None):
    raise RuntimeError("unused")


class UnixHTTP(http.client.HTTPConnection):
    """HTTP over unix socket。"""

    def __init__(self, sock_path):
        super().__init__("localhost")
        self._sp = sock_path

    def connect(self):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self._sp)
        self.sock = s


def api(sock_path, method, path, body=None, token=None, timeout=120):
    c = UnixHTTP(sock_path)
    hdrs = {"Accept": "application/json"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    c.request(method, path, body=payload, headers=hdrs)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, {"_raw": data[:200].decode(errors="replace")}


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else "testbox"
    cname = sys.argv[2] if len(sys.argv) > 2 else "真实语料测试"
    # 1) 取 token（root 权限在测试机取；本地容器直连不行——改走 ssh cat settings）
    out = ssh(target, "echo T", timeout=30)
    if "T" not in out:
        print("SSH 通道失败", out[:200])
        return 1
    print(f"[1] ssh 通道 OK → {MACHINE[target]}")
    # 2) 建转发 + api
    pw = open(os.path.expanduser(f"~/.config/fnos/{target}.passwd")).read().strip()
    fwd = f"/tmp/kbsock-{os.getpid()}"
    proc = subprocess.Popen(["ssh", "-f", "-N", "-L", f"{fwd}:/vol1/@appcenter/runiu-kb/app.sock", MACHINE[target]])
    time.sleep(2)
    try:
        # 用 CLI 在测试机取已有 token（包用户身份，无需 sudo；cli token 列出并按需签发）
        tok_out = subprocess.run(
            ["ssh", MACHINE[target],
             "cd /vol1/@appcenter/runiu-kb && TRIM_APPDEST=/vol1/@appcenter/runiu-kb TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 cli.py token 2>&1"],
            capture_output=True, text=True, timeout=60)
        token = ""
        try:
            start = tok_out.stdout.index("{")
            j = json.loads(tok_out.stdout[start:])
            items = j.get("items") or []
            if items:
                token = items[0].get("token", "")
        except (ValueError, AttributeError):
            token = ""
        if not token:
            print("token 获取失败:", tok_out.stdout[:200], tok_out.stderr[:200])
            return 1
        print(f"[2] token OK ({token[:8]}...)")
        # 3) 建库
        st, col = api(fwd, "POST", "/api/collections", {"name": cname}, token)
        if st == 409:
            st, cols = api(fwd, "GET", "/api/collections", token=token)
            items = cols.get("items", []) if isinstance(cols, dict) else []
            col = next((c for c in items if isinstance(c, dict) and c.get("name") == cname), None)
        if not isinstance(col, dict):
            print("建库失败:", col)
            return 1
        cid = int(col.get("id") or col.get("collectionId") or 0)
        print(f"[3] collection id={cid}")
        # 4) 上传
        results = []
        for fn in FILES:
            p = os.path.join(CORPUS, fn)
            if not os.path.exists(p):
                results.append({"file": fn, "err": "missing"})
                continue
            data = open(p, "rb").read()
            ct = mimetypes.guess_type(fn)[0] or "application/octet-stream"
            st, doc = api(fwd, "POST", "/api/documents",
                          {"collectionId": cid, "filename": fn, "contentType": ct,
                           "content": base64.b64encode(data).decode()}, token)
            results.append({"file": fn, "status": st, "docId": doc.get("id"), "size": len(data)})
            print(f"    ↑ {fn}: {st} doc={doc.get('id')} {len(data)//1024}KB")
        print(f"[4] 上传完成 {sum(1 for r in results if r.get('status') == 202)}/{len(FILES)}")
        # 5) 轮询解析（最多 10 分钟）
        print("[5] 等待解析队列…")
        deadline = time.time() + 600
        pending = {r["docId"] for r in results if r.get("docId")}
        stats = {}
        while pending and time.time() < deadline:
            time.sleep(8)
            done_now = set()
            for did in pending:
                _, d = api(fwd, "GET", f"/api/documents/{did}", token=token)
                s_ = d.get("status")
                stats[did] = d
                if s_ in ("ready", "failed", "skipped"):
                    done_now.add(did)
            pending -= done_now
            if pending:
                print(f"    … 剩余 {len(pending)}")
        # 6) 汇总
        print("\n==== 解析结果 ====")
        ok = bad = 0
        for r in results:
            if not r.get("docId"):
                print(f"  ✗ {r['file']}: 上传失败 {r.get('err', r.get('status'))}")
                bad += 1
                continue
            d = stats.get(r["docId"], {})
            s_ = d.get("status", "?")
            ch = d.get("chunkCount", d.get("chunks", 0))
            note = d.get("note", "")
            mark = "✓" if s_ == "ready" else "✗"
            if s_ == "ready":
                ok += 1
            else:
                bad += 1
            print(f"  {mark} {r['file']:<22} status={s_:<8} chunks={ch:<5} {note}")
        print(f"\n==== 汇总: ready={ok} failed/skipped={bad} ====")
        # 存 docId 映射供后续检索/提炼
        json.dump({"collectionId": cid, "results": results},
                  open(f"/tmp/corpus/ingested_{target}.json", "w"), ensure_ascii=False, indent=1)
        return 0 if bad == 0 else 2
    finally:
        proc.terminate()
        try:
            os.unlink(fwd)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
