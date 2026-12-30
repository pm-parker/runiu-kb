#!/usr/bin/env python3
"""真实语料检索/提炼质量验证（测试机 root 运行，读 /tmp/corpus_result.json 的 docIds）。"""
import json
import sys

sys.path.insert(0, "/vol1/@appcenter/runiu-kb")
import os  # noqa: E402

os.environ.setdefault("TRIM_PKGVAR", "/vol1/@appdata/runiu-kb")
os.environ.setdefault("TRIM_APPDEST", "/vol1/@appcenter/runiu-kb")

import distill  # type: ignore[import-not-found]  # noqa: E402
import search as searchmod  # type: ignore[import-not-found]  # noqa: E402
from database import Database  # type: ignore[import-not-found]  # noqa: E402

db = Database(os.environ["TRIM_PKGVAR"])

# 各语料的代表性检索词（英文/中文/专有名词/OCR 期望文本）
QUERIES = [
    ("arxiv_attention.pdf", "attention mechanism", "Transformer"),
    ("arxiv_attention.pdf", "multi-head self-attention", "scaled dot-product"),
    ("rfc9110.txt", "conditional request", "entity tag"),
    ("rfc9110.txt", "HTTP semantics", "status code"),
    ("hongloumeng_p1.txt", "贾宝玉", "林黛玉"),
    ("hongloumeng_p1.txt", "大观园", "荣国府"),
    ("shiji_sample.txt", "太史公", "本纪"),
    ("alice.epub", "Wonderland", "White Rabbit"),
    ("alice.epub", "curious", "falling"),
    ("sherlock.epub", "Sherlock Holmes", "Watson"),
    ("sherlock.epub", "Baker Street", "study in scarlet"),
    ("lunyu.html", "学而时习之", "孔子"),
    ("lunyu.html", "君子", "仁"),
    ("daodejing.html", "道可道", "非常道"),
    ("daodejing.html", "上善若水", "水善利万物"),
    ("zen.html", "Beautiful is better than ugly", "Simple"),
    ("wiki_fnos.html", "network-attached storage", "NAS"),
    ("wiki_fnos.html", "file server", "Samba"),
    ("phototest.tif", "This is a t", "0123456789"),
    ("eurotext.tif", "The quick brown fox", "euro"),
]

total = hits = 0
misses = []
for fn, q, alt in QUERIES:
    total += 1
    r = searchmod.search(db, q, limit=5)
    files = {it.get("filename", "") for it in r.get("items", [])}
    got = fn in files
    if not got and alt:
        r2 = searchmod.search(db, alt, limit=5)
        files2 = {it.get("filename", "") for it in r2.get("items", [])}
        got = fn in files2
        files = files2
        q = q + " / " + alt
    mark = "✓" if got else "✗"
    hits += got
    if not got:
        misses.append((fn, q, sorted(files)[:3]))
    print(f"{mark} [{fn}] q={q!r} 命中={sorted(files)[:3] if files else '无'}")

print(f"\n==== 检索命中 {hits}/{total} ====")
if misses:
    print("未命中:")
    for fn, q, got in misses:
        print(f"  {fn} q={q!r} 实际返回={got}")

# 知识提炼（逐文档，真实语料库 cid=200）
CID = 200
docs_n = 0
try:
    kn_sum = {"summary": 0, "terms": 0, "edges": 0, "err": 0}
    for d in db.list_documents(collection_id=CID, limit=100):
        if d.get("status") != "ready":
            continue
        docs_n += 1
        try:
            r = distill.distill_document_db(db, d["id"])
            kn_sum["summary"] += 1 if r.get("summary") else 0
            kn_sum["terms"] += len(r.get("terms") or [])
            kn_sum["edges"] += len(r.get("edges") or [])
        except Exception as e:  # noqa: BLE001
            kn_sum["err"] += 1
            print(f"  distill {d['filename']} err: {e}")
    print(f"\n==== 知识提炼: {docs_n} 文档, 摘要={kn_sum['summary']} 词条={kn_sum['terms']} 边={kn_sum['edges']} err={kn_sum['err']}", flush=True)
except Exception as e:  # noqa: BLE001
    print("distill err:", e)

# 抽查提炼出的知识条目
try:
    rows = db.knowledge_list(collection_id=CID, limit=8)
    print("\n==== 知识条目样本 ====")
    for r in rows.get("items", rows) if isinstance(rows, dict) else rows:
        title = (r.get("title") or "")[:40]
        content = (r.get("content") or "")[:60]
        print(f"  [{r.get('kind')}] {title} | {content}… score={r.get('score')}")
except Exception as e:  # noqa: BLE001
    print("知识抽样 err:", e)
