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
j(){ python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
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
echo "=== traceback count ==="; grep -ci traceback $D/server.log
[ "$(grep -ci traceback $D/server.log)" = "0" ] && echo "SMOKE PASS" || echo "SMOKE FAIL"
kill -- -$(cat $D/pid) 2>/dev/null; kill $(cat $D/pid) 2>/dev/null; sleep 0.3
# 兑底：按 cwd+socket 扫杀本轮 setsid 出去的子进程
for p in $(pgrep -f "python3 server.py" 2>/dev/null); do
  [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$APP" ] && ls -l /proc/$p/fd 2>/dev/null | grep -q socket && kill -9 $p 2>/dev/null
done
rm -f $D/app.sock; echo "server stopped"
