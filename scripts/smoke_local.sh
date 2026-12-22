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
TRIM_PKGVAR=$D/data RUNIUKB_SOCKET=$D/app.sock setsid nohup python3 server.py >> $D/server.log 2>&1 < /dev/null &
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
echo "=== traceback count ==="; grep -ci traceback $D/server.log
[ "$(grep -ci traceback $D/server.log)" = "0" ] && echo "SMOKE PASS" || echo "SMOKE FAIL"
kill -- -$(cat $D/pid) 2>/dev/null; kill $(cat $D/pid) 2>/dev/null; sleep 0.3
# 兑底：按 cwd+socket 扫杀本轮 setsid 出去的子进程
for p in $(pgrep -f "python3 server.py" 2>/dev/null); do
  [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$APP" ] && ls -l /proc/$p/fd 2>/dev/null | grep -q socket && kill -9 $p 2>/dev/null
done
rm -f $D/app.sock; echo "server stopped"
