#!/usr/bin/env python3
"""真实语料入库 helper（测试机 root 运行）：经 unix socket 直传 /tmp/corpus_* → 轮询 → JSON 汇总。"""
import base64
import http.client
import json
import mimetypes
import os
import socket
import sys
import time

SOCK = "/vol1/@appcenter/runiu-kb/app.sock"
FILES = ["arxiv_attention.pdf", "rfc9110.txt", "hongloumeng_p1.txt", "shiji_sample.txt",
         "alice.epub", "sherlock.epub", "lunyu.html", "daodejing.html", "zen.html",
         "wiki_fnos.html", "phototest.tif", "eurotext.tif"]
CNAME = "真实语料测试"


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, sp):
        super().__init__("localhost")
        self._sp = sp

    def connect(self):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self._sp)
        self.sock = s


def api(method, path, body=None, token=None, timeout=300):
    c = UnixHTTP(SOCK)
    hdrs = {"Accept": "application/json"}
    if token:
        hdrs["Authorization"] = "Bearer " + token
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
        return r.status, {"_raw": data[:300].decode(errors="replace")}


def main():
    sys.path.insert(0, "/vol1/@appcenter/runiu-kb")
    os.environ.setdefault("TRIM_PKGVAR", "/vol1/@appdata/runiu-kb")
    os.environ.setdefault("TRIM_APPDEST", "/vol1/@appcenter/runiu-kb")
    import auth  # type: ignore[import-not-found]  # noqa: E402
    from database import Database  # type: ignore[import-not-found]  # noqa: E402

    db = Database(os.environ["TRIM_PKGVAR"])
    token = auth.ensure_default_token(db)
    print("token ok", flush=True)

    st, col = api("POST", "/api/collections", {"name": CNAME}, token)
    if st in (200, 201, 409):
        st2, cols = api("GET", "/api/collections", token=token)
        cid = None
        for it in cols.get("items", []) if isinstance(cols, dict) else []:
            if isinstance(it, dict) and it.get("name") == CNAME:
                cid = it.get("id")
                break
    else:
        print("建库失败", st, col)
        return 1
    print("collection", cid, flush=True)

    results = []
    for fn in FILES:
        p = "/tmp/corpus_" + fn
        try:
            data = open(p, "rb").read()
        except OSError as e:
            results.append({"file": fn, "err": str(e)})
            continue
        ct = mimetypes.guess_type(fn)[0] or "application/octet-stream"
        st, doc = api("POST", "/api/documents",
                      {"collectionId": cid, "filename": fn, "contentType": ct,
                       "content": base64.b64encode(data).decode()}, token, timeout=600)
        results.append({"file": fn, "status": st, "docId": doc.get("id") if isinstance(doc, dict) else None,
                        "size": len(data), "resp": str(doc)[:120] if st not in (200, 202) else ""})
        print("up", fn, st, len(data) // 1024, "KB", flush=True)

    print("polling…", flush=True)
    deadline = time.time() + 1500
    pending = {r["docId"] for r in results if r.get("docId")}
    stats = {}
    while pending and time.time() < deadline:
        time.sleep(10)
        for did in list(pending):
            _, d = api("GET", "/api/documents/%d" % did, token=token)
            if d.get("status") in ("ready", "failed", "skipped"):
                stats[did] = d
                pending.discard(did)
        if pending:
            print("…pending", len(pending), flush=True)

    out = {"collectionId": cid, "docs": []}
    for r in results:
        d = stats.get(r.get("docId"), {}) if r.get("docId") else {}
        out["docs"].append({
            "file": r["file"], "upload": r.get("status"), "size": r.get("size"),
            "docId": r.get("docId"), "status": d.get("status", "?"),
            "chunks": d.get("chunkCount", d.get("chunks")),
            "note": (d.get("note") or "")[:120], "err": (d.get("error") or r.get("err") or r.get("resp") or "")[:200],
        })
    try:
        with open("/tmp/corpus_result.json", "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    except OSError as e:
        print("write result failed:", e, flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
