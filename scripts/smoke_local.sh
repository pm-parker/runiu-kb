#!/usr/bin/env bash
# 本地 E2E 冒烟：起 server（临时数据目录）→ 跑用例 → 杀 server。用 pidfile 精确杀，避免 pkill -f 误杀自身。
set -u
D=/tmp/kbtest; APP=/home/h523034406/projects/fnkb/fpk/app
mkdir -p $D/data; echo "0.2.0-test" > $D/VERSION 2>/dev/null
cp $D/VERSION $APP/VERSION.test 2>/dev/null; rm -f $APP/VERSION.test
if [ -f $D/pid ]; then kill $(cat $D/pid) 2>/dev/null; sleep 0.5; fi
cd $APP && TRIM_PKGVAR=$D/data RUNIUKB_SOCKET=$D/app.sock nohup python3 server.py >> $D/server.log 2>&1 &
echo $! > $D/pid; sleep 1.3
C="curl -s --unix-socket $D/app.sock"
TOK=$(python3 -c "import sqlite3; c=sqlite3.connect('$D/data/runiu-kb.db'); print(c.execute('select token from api_tokens order by id limit 1').fetchone()[0])")
j(){ python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
H="Authorization: Bearer $TOK"; J='Content-Type: application/json'
echo "=== A. 图片文件重新解析（OCR 已配置）==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' >/dev/null
$C -X POST http://x/api/documents/2/reparse -H "$H" -o /dev/null -w "reparse http=%{http_code}\n"; sleep 2
$C http://x/api/documents/2 -H "$H" | j "print('doc2:',d['status'],'chunks',d['chunk_count'],'note',repr(d['note']),'ctype',d['content_type'])"
$C "http://x/api/documents/2/chunks" -H "$H" | j "print('chunk[0]:',repr(d['items'][0]['text'][:50]))"
echo "=== B. 无 OCR 时图片文案 ==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":""}' >/dev/null
$C -X POST http://x/api/documents/2/reparse -H "$H" -o /dev/null; sleep 2
$C http://x/api/documents/2 -H "$H" | j "print('doc2:',d['status'],'| err:',d['error'])"
echo "=== C. OCR 服务不可达（死端口）==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:1"}' >/dev/null
$C -X POST http://x/api/documents/1/reparse -H "$H" -o /dev/null; sleep 3
$C http://x/api/documents/1 -H "$H" | j "print('doc1:',d['status'],'| err:',d['error'][:90])"
echo "=== D. 恢复后重解析 ==="
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' >/dev/null
$C -X POST http://x/api/documents/1/reparse -H "$H" -o /dev/null; sleep 2
$C http://x/api/documents/1 -H "$H" | j "print('doc1:',d['status'],'chunks',d['chunk_count'],'note',repr(d['note']))"
echo "=== E. reparse 不存在 ==="; $C -X POST http://x/api/documents/999/reparse -H "$H" -w " [%{http_code}]"; echo
echo "=== F. 非法 OCR 地址 ==="; $C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"192.168.1.1:8008"}' -w " [%{http_code}]"; echo
echo "=== G. overview ==="; $C http://x/api/overview -H "$H" | j "print('ocrEnabled',d['ocrEnabled'],'| semantic',d['semanticEnabled'],'| queue.processing',d['queue']['processing'],'| concurrency',d['queue']['concurrency'])"
echo "=== H. 未认证 reparse ==="; $C -X POST http://x/api/documents/1/reparse -w "[%{http_code}] "; echo
echo "=== traceback count ==="; grep -ci traceback $D/server.log
kill $(cat $D/pid) 2>/dev/null; echo "server stopped"
