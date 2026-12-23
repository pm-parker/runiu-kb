#!/usr/bin/env bash
# 本地 E2E 冒烟：起 server（临时数据目录）→ 跑用例 → 杀 server。用 pidfile 精确杀，避免 pkill -f 误杀自身。
set -u
D=/tmp/kbtest; APP=/home/h523034406/projects/fnkb/fpk/app
# 启动前清残留：按 socket 路径精确找旧进程（cwd 在 $APP 且持有 $D/app.sock），逐个 kill -9
if [ -S $D/app.sock ] || [ -f $D/pid ]; then
  for p in $(pgrep -f "python3 server.py" 2>/dev/null); do
    [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$APP" ] && ls -l /proc/$p/fd 2>/dev/null | grep -q "socket" && kill -9 $p 2>/dev/null
  done
  kill -9 $(cat $D/pid 2>/dev/null) 2>/dev/null; sleep 0.5; rm -f $D/app.sock
fi
rm -rf $D/data $D/server.log; mkdir -p $D/data
FX=/home/h523034406/projects/fnkb/tests/fixtures
cd $APP
# setsid 独立进程组，pidfile 记 pgid，收尾 kill -- -PGID 整组
TRIM_PKGVAR=$D/data RUNIUKB_SOCKET=$D/app.sock TRIM_DATA_ACCESSIBLE_PATHS=/tmp/kbtest:/tmp setsid nohup python3 server.py >> $D/server.log 2>&1 < /dev/null &
SRV=$!; echo $SRV > $D/pid; sleep 0.2
for _ in $(seq 1 40); do curl -s --unix-socket $D/app.sock http://x/api/health >/dev/null 2>&1 && break; sleep 0.1; done
C="curl -s --unix-socket $D/app.sock"
TOK=$(python3 -c "import sqlite3; c=sqlite3.connect('$D/data/runiu-kb.db'); print(c.execute('select token from api_tokens order by id limit 1').fetchone()[0])")
j(){ python3 -c "import json,sys; d=json.JSONDecoder().raw_decode(sys.stdin.read().lstrip())[0]; $1"; }
H="Authorization: Bearer $TOK"; J='Content-Type: application/json'
$C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"OCR测试"}' >/dev/null
$C -X POST "http://x/api/documents?collectionId=1" -H "$H" -F "file=@$FX/scan.pdf" >/dev/null; sleep 2
$C -X POST "http://x/api/documents?collectionId=1" -H "$H" -F "file=@$FX/scan.png" >/dev/null; sleep 2
$C -X POST "http://x/api/documents?collectionId=1" -H "$H" -F "file=@$FX/scan_real.pdf" >/dev/null; sleep 2
PDF_ID=$($C "http://x/api/documents?collectionId=1" -H "$H" | j "print([x['id'] for x in d['items'] if x['filename']=='scan.pdf'][0])")
PNG_ID=$($C "http://x/api/documents?collectionId=1" -H "$H" | j "print([x['id'] for x in d['items'] if x['filename'].endswith('.png')][0])")
SCAN_ID=$($C "http://x/api/documents?collectionId=1" -H "$H" | j "print([x['id'] for x in d['items'] if x['filename']=='scan_real.pdf'][0])")
echo "setup: textpdf=doc$PDF_ID png=doc$PNG_ID scanpdf=doc$SCAN_ID"
echo "=== A. 图片文件重新解析（OCR 已配置）==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' >/dev/null
$C -X POST http://x/api/documents/$PNG_ID/reparse -H "$H" -o /dev/null -w "reparse http=%{http_code}\n"; sleep 2
$C http://x/api/documents/$PNG_ID -H "$H" | j "print('png:',d['status'],'chunks',d['chunk_count'],'note',repr(d['note']),'ctype',d['content_type'])"
$C "http://x/api/documents/$PNG_ID/chunks" -H "$H" | j "print('chunk[0]:',repr(d['items'][0]['text'][:50]))"
echo "=== B. 无 OCR 时图片文案 ==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":""}' >/dev/null
$C -X POST http://x/api/documents/$PNG_ID/reparse -H "$H" -o /dev/null; sleep 2
$C http://x/api/documents/$PNG_ID -H "$H" | j "print('png:',d['status'],'| err:',d['error'])"
echo "=== C. OCR 服务不可达（死端口）==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:1"}' >/dev/null
$C -X POST http://x/api/documents/$SCAN_ID/reparse -H "$H" -o /dev/null; sleep 3
$C http://x/api/documents/$SCAN_ID -H "$H" | j "print('scanpdf:',d['status'],'| err:',d['error'][:90])"
echo "=== D. 恢复后重解析 ==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' >/dev/null
$C -X POST http://x/api/documents/$SCAN_ID/reparse -H "$H" -o /dev/null; sleep 4
$C http://x/api/documents/$SCAN_ID -H "$H" | j "print('scanpdf:',d['status'],'chunks',d['chunk_count'],'note',repr(d['note']))"
$C http://x/api/documents/$SCAN_ID -H "$H" | j "assert d['status']=='ready' and d['chunk_count']>=1, 'SCAN PDF OCR FAIL'; print('scan pdf OCR ok')"
echo "=== E. reparse 不存在 ==="; $C -X POST http://x/api/documents/999/reparse -H "$H" -w " [%{http_code}]"; echo
echo "=== F. 非法 OCR 地址 ==="; $C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"192.168.1.1:8008"}' -w " [%{http_code}]"; echo
echo "=== G. overview ==="; $C http://x/api/overview -H "$H" | j "print('ocrEnabled',d['ocrEnabled'],'| semantic',d['semanticEnabled'],'| queue.processing',d['queue']['processing'],'| concurrency',d['queue']['concurrency'])"
echo "=== H. 未认证 reparse ==="; $C -X POST http://x/api/documents/$PDF_ID/reparse -w "[%{http_code}] "; echo
echo "=== I. v0.4.0 多用户权限（模拟飞牛网关注入 uid）==="
U1="X-Trim-Userid: 1001"; U2="X-Trim-Userid: 1002"
# 个人数据（owner_uid=0）对所有登录用户可编辑
$C http://x/api/collections -H "$U1" | j "print('u1 sees shared:', [c['id'] for c in d['items']]); assert 1 in [c['id'] for c in d['items']], 'shared invisible'" && echo "  ✓ uid=1001 可见共享知识库"
# uid=1001 建私有库 → uid=1002 不可见、不能读
PC=$($C -X POST http://x/api/collections -H "$U1" -H "$J" -d '{"name":"u1-private","visibility":"private"}' | j "print(d['id'])"); echo "  private collection id=$PC"
$C http://x/api/collections -H "$U2" | j "assert $PC not in [c['id'] for c in d['items']], 'private leaked'; print('  u2 cannot see private ✓')"
$C http://x/api/collections/$PC -H "$U2" -w " [%{http_code}]" | j "import sys; s=sys.stdin.read(); assert '403' in s, s; print('  u2 GET private → 403 ✓')"
$C http://x/api/collections/$PC/documents -H "$U2" -o /dev/null -w "u2 list docs → %{http_code}\n"
# 邀请 1002 为 reader → 可读、不可写
$C -X POST http://x/api/collections/$PC/members -H "$U1" -H "$J" -d '{"uid":1002,"role":"reader","username":"bob"}' | j "print('  add member:', d['role'])"
$C http://x/api/collections/$PC -H "$U2" | j "assert d['id']==$PC; print('  u2 reader can GET ✓')"
$C -X POST http://x/api/documents -H "$U2" -H "$J" -d "{\"collectionId\":$PC,\"filename\":\"x.md\",\"content\":\"$(echo -n 'hi' | base64)\"}" -w "u2 reader upload → %{http_code}\n"
$C -X PATCH http://x/api/collections/$PC -H "$U2" -H "$J" -d '{"name":"hacked"}' -w "u2 reader PATCH → %{http_code}\n"
$C http://x/api/collections -H "$U2" | j "assert any(c['id']==$PC and c['member_role']=='reader' for c in d['items']), [c.get('member_role') for c in d['items']]; print('  u2 list shows member_role=reader ✓')"
# 升为 editor → 可上传
$C -X POST http://x/api/collections/$PC/members -H "$U1" -H "$J" -d '{"uid":1002,"role":"editor"}' -o /dev/null
$C -X POST http://x/api/documents -H "$U2" -H "$J" -d "{\"collectionId\":$PC,\"filename\":\"bob.md\",\"content\":\"$(echo -n 'bob was here' | base64)\"}" | j "print('  u2 editor upload doc id', d['id'])"
# 全库搜索隔离：1002 搜 bob 能命中（已邀请），1003 搜不到
sleep 2
$C "http://x/api/search?q=bob" -H "$U2" | j "assert d['total']>=1, d; print('  u2 search total', d['total'])"
$C "http://x/api/search?q=bob" -H "X-Trim-Userid: 1003" | j "assert d['total']==0, d; print('  u3 search total 0 (isolated) ✓')"
$C http://x/api/documents -H "X-Trim-Userid: 1003" | j "print('  u3 docs visible:', len(d['items']))"
# 用户列表与管理
$C http://x/api/users/me -H "$U2" | j "print('  me:', d['uid'], d['username'], d['role'])"
$C http://x/api/users -H "$U2" -w " [%{http_code}]" | j "import sys; s=sys.stdin.read(); assert '403' in s, s; print('  u2 member list users → 403 ✓')"
$C http://x/api/users -H "$H" | j "print('  root users:', [(u['uid'], u['username'], u['role']) for u in d['items']])"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"role":"admin"}' | j "print('  set 1002 role →', d['role'])"
$C http://x/api/users -H "$U2" | j "print('  u2 admin list users ✓', len(d['items']))"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"disabled":true}' | j "print('  disable 1002 →', d['disabled'])"
$C http://x/api/overview -H "$U2" -w " [%{http_code}]" | j "import sys; s=sys.stdin.read(); assert '403' in s, s; print('  disabled u2 → 403 ✓')"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"disabled":false}' -o /dev/null
# owner 不能被 403 挡（uid=0 Bearer 是超级）
$C -X DELETE http://x/api/collections/$PC -H "$H" -w "root delete private → %{http_code}\n"
$C -X DELETE http://x/api/documents -H "$H" -o /dev/null -w "bad route → %{http_code}\n"
echo "=== J. v0.5.0 多源抓取（网页 URL）==="
# 靶站：本机起一个 http 服务（127.0.0.1:18999），页面间相互链接测 BFS；先验证 SSRF 拦截
mkdir -p $D/site/a; printf '<html><head><title>靶站首页</title></head><body><nav>导航</nav><article><h1>儒牛知识库靶站</h1><p>%s</p><p>这是用于测试网页抓取正文提取的第二段落，包含独特的检索词 靶站独特词根。</p></article><a href="/a/p2.html">第二页</a><a href="https://other.com/x">外站</a></body></html>' "$(head -c 300 /dev/zero | tr '\\0' '长')" > $D/site/index.html
printf '<html><head><title>靶站第二页</title></head><body><main><h1>第二页</h1><p>这是第二页的完整正文内容，长度足够超过三十字符阈值，用于验证 BFS 深度抓取：深度二独特词。</p></main></body></html>' > $D/site/a/p2.html
(cd $D/site && python3 -m http.server 18999 --bind 127.0.0.1 >/dev/null 2>&1 & echo $! > $D/http.pid); sleep 0.3
echo -n "  SSRF 拦截（127.0.0.1 无 allowPrivate）: "; $C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"http://127.0.0.1:18999/index.html"}' -w " [%{http_code}]" | j "print(d['error']['code'], '|', d['error']['message'][:40])"
echo -n "  非法 scheme: "; $C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"file:///etc/passwd"}' -w " [%{http_code}]" | j "print(d['error']['code'])"
echo -n "  预览（allowPrivate）: "; $C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"http://127.0.0.1:18999/index.html","allowPrivate":true}' | j "print(d['title'], '| text', d['textLength'], '| links', d['linkCount'], '| nav 已去:', '导航' not in d['text'])"
WEB=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"网页库"}' | j "print(d['id'])"); echo "  网页库 id=$WEB"
echo -n "  单 URL 入库: "; $C -X POST http://x/api/documents -H "$H" -H "$J" -d "{\"collectionId\":$WEB,\"url\":\"http://127.0.0.1:18999/index.html\",\"allowPrivate\":true}" -w " [%{http_code}]" | j "print('doc', d['id'], d['status'], d['filename'])"
sleep 2
echo -n "  解析完成: "; $C "http://x/api/documents?collectionId=$WEB" -H "$H" | j "assert len(d['items'])==1 and d['items'][0]['status']=='ready', d; print('ready chunks', d['items'][0]['chunk_count'], 'source', d['items'][0]['source'], 'path', d['items'][0]['source_path'][-12:])"
echo -n "  幂等（同 URL 再入）: "; $C -X POST http://x/api/documents -H "$H" -H "$J" -d "{\"collectionId\":$WEB,\"url\":\"http://127.0.0.1:18999/index.html\",\"allowPrivate\":true}" -w " [%{http_code}]" | j "print('doc', d['id'], '(应为同一 id)')"
echo -n "  全库搜索命中网页: "; $C -G http://x/api/search --data-urlencode "q=靶站独特词根" -H "$H" | j "print('total', d['total'], '| doc', d['items'][0]['documentId'] if d['items'] else None)"
echo "  网站抓取源（BFS depth=2）:"
echo -n "    建源（无 allowPrivate 的内网 URL 应被拒）: "; $C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$WEB,\"kind\":\"web\",\"url\":\"http://127.0.0.1:18999/\"}" -w " [%{http_code}]" | j "print(d['error']['code'], d['error']['message'][:30])"
WSID=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$WEB,\"kind\":\"web\",\"url\":\"http://127.0.0.1:18999/\",\"allowPrivate\":true,\"depth\":2,\"maxPages\":10,\"label\":\"靶站\"}" | j "print(d['id'])")
echo "    建源 ok id=$WSID"
echo -n "    扫描: "; $C -X POST http://x/api/sources/$WSID/scan -H "$H" | j "st=d['stat']; print({k: st[k] for k in ('added','updated','skipped','failed','pages')}, '|', st['error'] or 'no error')"
sleep 3
echo -n "    库内网页文档（应恰好 2 页无重复，首页已由单 URL 入库→skipped）: "; $C "http://x/api/documents?collectionId=$WEB" -H "$H" | j "urls=[x['source_url'] for x in d['items']]; assert len(d['items'])==2 and len(set(urls))==2, [(x['id'],x['filename'],x['source_url']) for x in d['items']]; print(sorted(urls))"
echo -n "    搜索深度二页面: "; $C -G http://x/api/search --data-urlencode "q=深度二独特词" -H "$H" | j "assert d['total']>=1, d; print('total', d['total'])"
echo -n "    再扫（应全 skipped）: "; $C -X POST http://x/api/sources/$WSID/scan -H "$H" | j "st=d['stat']; print({k: st[k] for k in ('added','updated','skipped','pages')})"
echo -n "    folder kind 校验: "; $C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$WEB,\"kind\":\"bogus\",\"url\":\"x\"}" -w " [%{http_code}]" | j "print(d['error']['code'])"
echo -n "    PATCH depth/maxPages: "; $C -X PATCH http://x/api/sources/$WSID -H "$H" -H "$J" -d '{"depth":1,"maxPages":5,"label":"靶站2"}' | j "print('depth', d['depth'], 'maxPages', d['max_pages'], 'label', d['label'], 'kind', d['kind'])"
kill -9 $(cat $D/http.pid) 2>/dev/null
echo "=== K. v0.5.0 上传类型扩展（pptx/xlsx/epub）==="
OFF=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"办公文档库"}' | j "print(d['id'])")
for f in t.pptx t.xlsx t.epub; do $C -X POST "http://x/api/documents?collectionId=$OFF" -H "$H" -F "file=@/tmp/xtx/$f" >/dev/null; done; sleep 3
$C "http://x/api/documents?collectionId=$OFF" -H "$H" | j "assert all(x['status']=='ready' for x in d['items']) and len(d['items'])==3, [(x['filename'],x['status'],x['error']) for x in d['items']]; print('  三种新类型 ready:', [(x['filename'], x['chunk_count']) for x in d['items']])"
echo -n "  搜索 xlsx 共享字符串: "; $C -G http://x/api/search --data-urlencode "q=张三" -H "$H" | j "print('total', d['total'])"
echo -n "  搜索 epub 正文: "; $C -G http://x/api/search --data-urlencode "q=第二章内容" -H "$H" | j "print('total', d['total'])"
echo -n "  搜索 pptx 幻灯十: "; $C -G http://x/api/search --data-urlencode "q=幻灯十" -H "$H" | j "print('total', d['total'])"
echo "=== L. v0.6.0 AI 能力中心（设备感知/推荐/依赖/引擎链）==="
$C http://x/api/ai/device -H "$H" | j "p=d['profile']; r=d['recommend']; print('cpu:',p['cpu']['model'][:40],'| cores',p['cpu']['cores'],'| avx2',p['cpu']['avx2'],'| mem',p['mem_mb'],'MB'); print('gpus:',[(g['vendor'],g['name'],g['accessible']) for g in p['gpus']] or 'none','| tier:',p['tier'],'| virt:',p['virtualized']); print('libs:',p['libs']); print('ai_engine:',p['ai_engine']['installed'],'sock_acc',p['ai_engine']['socket_accessible']); print('recommend:',r['route']['id'],'| ocr:',r['route']['ocr'],'| embed:',r['route']['embed'],'| missing:',r['missing_drivers']); print('why:',r['why']); [print('  note:',n) for n in r['notes']]"
$C http://x/api/ai/device -H "$H" | j "assert set(['cpu','mem_mb','gpus','tier','drivers','driver_catalog','libs','ai_engine','arch','virtualized'])<=set(d['profile']), 'PROFILE KEYS FAIL'; assert d['recommend']['route']['id'] in ('cpu','nvidia','amd','intel'), 'ROUTE FAIL'; print('device schema ok')"
$C http://x/api/ai/recommend -H "$H" | j "print('recommend tier:',d['tier'],'route:',d['route']['id'])"
$C http://x/api/ai/deps -H "$H" | j "print('packages:',[(x['name'],x['installed'],x['sha256_registered']) for x in d['packages']]); print('runtimes:',d['runtimes']); print('providers:',[(x['name'],x['kind'],x['available']) for x in d['providers']]); print('drivers:',[(x['label'],x['installed'],x['appcenter']) for x in d['drivers']])"
$C http://x/api/ai/deps -H "$H" | j "assert len(d['drivers'])>=8 and all('appcenter' in x for x in d['drivers']), 'DRIVER CATALOG FAIL'; assert [x['name'] for x in d['providers']]==['remote','paddleocr-json','tesseract'], 'PROVIDER CHAIN FAIL'; print('deps schema ok')"
$C http://x/api/ai/deps/paddleocr-json -H "$H" | j "print('pkg:',d['installed'],'ok',d['ok'],'path',d['path'])"
echo "--- 未知包名 → 404 ---"; $C http://x/api/ai/deps/nope -H "$H" -w " [%{http_code}]"; echo
echo "--- 引擎测试：未装的本地引擎 ---"; $C -X POST http://x/api/ai/ocr/test -H "$H" -H "$J" -d '{"engine":"paddleocr-json"}' | j "print('ok',d['ok'],'| err',d.get('error','')[:70])"
echo "--- 引擎测试：远端（179:8008 已配）---"; $C -X POST http://x/api/ai/ocr/test -H "$H" -H "$J" -d '{"engine":"remote"}' | j "print('ok',d['ok'],'| model',repr(d.get('model','')),'| err',d.get('error','')[:60])"
echo "--- 引擎测试：自动链（应命中 remote）---"; $C -X POST http://x/api/ai/ocr/test -H "$H" -H "$J" -d '{}' | j "print('ok',d['ok'],'| engine',d.get('engine',''),'| err',d.get('error','')[:60])"
echo "--- settings：非法引擎 → 422 ---"; $C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrEngine":"bogus"}' -w " [%{http_code}]"; echo
echo "--- settings：镜像前缀非 https → 422 ---"; $C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"aiMirrorPrefix":"http://evil.com"}' -w " [%{http_code}]"; echo
echo "--- settings：合法镜像 + 引擎 ---"; $C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"aiMirrorPrefix":"https://ghproxy.net","ocrEngine":""}' | j "print('ocrEngine',repr(d['ocrEngine']),'| mirror',repr(d['aiMirrorPrefix']))"
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"aiMirrorPrefix":""}' >/dev/null
echo "--- 下载源白名单（直连 python 断言）---"
cd $APP && python3 -c "
import ai_deps
ok=0
for url,should_pass in [('https://github.com/a/b',True),('https://objects.githubusercontent.com/x',True),('http://github.com/a',False),('https://evil.com/x',False),('https://github.com.evil.com/x',False),('https://ghproxy.net/https://github.com/a',False)]:
    try:
        ai_deps._check_url(url); passed=True
    except ai_deps.DepError: passed=False
    assert passed==should_pass, 'URL CHECK FAIL: %s expected %s' % (url, should_pass)
    ok+=1
print('url whitelist ok (%d cases)' % ok)
import sysinfo
p=sysinfo.device_profile(); r=sysinfo.recommend(p)
assert r['tier']==p['tier'] and r['route']['id'] in ('cpu','nvidia','amd','intel')
print('recommend consistent ok')
"
echo "=== M. v0.9.0 知识提炼 + 图谱（启发式引擎）==="
KD=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"提炼测试库"}' | j "print(d['id'])")
[ -s $FX/text.pdf ] || python3 - <<'PYEOF'
# 生成含真实中文文字的 PDF（与 make_fixtures.py 同源逻辑，简版）
import zlib
def mk_pdf(path, lines):
    parts, y = [], 760
    for ln in lines:
        esc = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        parts.append(f"BT /F1 18 Tf 60 {y} Td ({esc}) Tj ET")
        y -= 36
    stream = "\n".join(parts).encode("utf-8")
    objs = []
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out = b"%PDF-1.4\n"; offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out)); out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    for off in offs:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    open(path, "wb").write(out)
mk_pdf("/tmp/kbtest/text.pdf", [
    "Enterprise Storage System Design",
    "This document describes the storage architecture.",
    "The storage cluster uses distributed nodes.",
    "Knowledge extraction pipeline integrates OCR.",
    "Search performance is optimized by FTS5 index.",
])
PYEOF
$C -X POST "http://x/api/documents?collectionId=$KD" -H "$H" -F "file=@/tmp/kbtest/text.pdf" >/dev/null; sleep 2
KDOC=$($C "http://x/api/documents?collectionId=$KD" -H "$H" | j "print(d['items'][0]['id'])")
$C "http://x/api/documents/$KDOC" -H "$H" | j "assert d['status']=='ready' and d['chunk_count']>0, (d['status'],d['chunk_count'])"
sleep 1
$C "http://x/api/knowledge?collectionId=$KD" -H "$H" | j "kn=d.get('items',[]); assert len(kn)>0, 'knowledge empty'; print('  knowledge:', len(kn), '条 | engine:', kn[0].get('engine'), '| top:', repr((kn[0].get('content') or '')[:40]))"
$C "http://x/api/kg/graph?collectionId=$KD" -H "$H" | j "assert d['nodes'], 'kg empty'; print('  kg:', len(d['nodes']), '节点', len(d.get('edges',[])), '边 | top:', [n['name'] for n in d['nodes'][:5]])"
NID=$($C "http://x/api/kg/graph?collectionId=$KD" -H "$H" | j "print(d['nodes'][0]['id'])")
$C "http://x/api/kg/entity/$NID" -H "$H" | j "assert d['name']; print('  entity:', d['name'], '| docs:', len(d.get('documents',[])), '| neighbors:', len(d.get('neighbors',[])), '| knowledge:', len(d.get('knowledge',[])))"
$C "http://x/api/kg/entity/$NID" -H "$H" | j "dd=d.get('documents',[]); assert dd and any(x['id']==$KDOC for x in dd), [('doc',x.get('id')) for x in dd]; print('  关联原始文件回溯: doc $KDOC ✓')"
echo -n "  /api/knowledge/search 命中: "; $C -G "http://x/api/knowledge/search" --data-urlencode "q=存储" -H "$H" | j "assert d.get('items'), 'no hit'; x=d['items'][0]; print(x.get('title','')[:20], '| doc', x.get('doc_id'), '|', (x.get('content') or '')[:30])"
echo "=== N. 重新提炼全部 ==="
$C -X POST http://x/api/ai/redistill -H "$H" | j "assert 'queued' in str(d), d; print('  重提炼提交 queued =', d.get('queued'))"
echo "=== O. 批量建源（多文件夹）==="
mkdir -p /tmp/kbtest/bulk1 /tmp/kbtest/bulk2; echo hello > /tmp/kbtest/bulk1/a.txt; echo world > /tmp/kbtest/bulk2/b.txt
$C -X POST http://x/api/batch/sources -H "$H" -H "$J" -d "{\"paths\":[\"/tmp/kbtest/bulk1\",\"/tmp/kbtest/bulk2\"],\"collectionId\":$KD}" | j "rs=d['results']; assert len(rs)==2 and all(r['ok'] for r in rs), rs; print('  batch sources:', [r['sourceId'] for r in rs])"
$C -X POST http://x/api/batch/sources -H "$H" -H "$J" -d '{"paths":["","/tmp/outside"],"collectionId":1}' | j "rs=d['results']; assert rs[0]['ok'] is False and '路径不能为空' in rs[0]['error'], rs; print('  空路径拒绝 ✓  （/tmp/outside 未授权拒绝与否取决于授权根，仅校验空路径硬拒）')"
echo "=== traceback count ==="; grep -ci traceback $D/server.log
[ "$(grep -ci traceback $D/server.log)" = "0" ] && echo "SMOKE PASS" || echo "SMOKE FAIL"
kill -- -$(cat $D/pid) 2>/dev/null; kill $(cat $D/pid) 2>/dev/null; sleep 0.3
# 兑底：按 cwd+socket 扫杀本轮 setsid 出去的子进程
for p in $(pgrep -f "python3 server.py" 2>/dev/null); do
  [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$APP" ] && ls -l /proc/$p/fd 2>/dev/null | grep -q socket && kill -9 $p 2>/dev/null
done
rm -f $D/app.sock; echo "server stopped"
