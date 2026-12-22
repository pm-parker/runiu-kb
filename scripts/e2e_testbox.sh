#!/usr/bin/env bash
# 儒牛知识库 v0.2.0 真机 E2E（在测试机上执行）：前端可达 → OCR 配置 → 上传真实扫描版 PDF → OCR 入库 → reparse → MCP/CLI
set -u
# 本脚本需 root（socket 0660 runiu-kb、@appdata 库、降权到包用户跑 CLI/MCP）。非 root 时 sudo 重新执行自身，密码经 stdin 传入。
if [ "$(id -u)" != 0 ]; then
  PW="${FNOS_PW:?需要 FNOS_PW（飞牛登录密码，经 stdin 传入）}"
  exec sudo -S -p "" bash "$0" <<<"$PW"
fi
D=/tmp/kbe2e; rm -rf $D; mkdir -p $D
S=/var/apps/runiu-kb/target/app.sock; [ -S $S ] || S=$(ls /var/apps/runiu-kb/*/app.sock /var/apps/*/target/app.sock 2>/dev/null | head -1)
APP=/var/apps/runiu-kb/target
TOK=$(python3 -c "
import sqlite3
c=sqlite3.connect('file:/vol1/@appdata/runiu-kb/runiu-kb.db?mode=ro', uri=True)
print(c.execute('select token from api_tokens order by id limit 1').fetchone()[0])")
C="curl -s --unix-socket $S"; H="Authorization: Bearer $TOK"; J='Content-Type: application/json'
j(){ python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
P=0; F=0
ok(){ echo "  ✓ $1"; P=$((P+1)); }; ng(){ echo "  ✗ $1"; F=$((F+1)); }
chk(){ if [ "$2" = "$3" ]; then ok "$1 ($2)"; else ng "$1 期望=$3 实际=$2"; fi; }

echo "## 1. 健康与版本"
$C http://x/api/health </dev/null | j "print('  health', d['status'], d['version'])"
echo "  token len=${#TOK}"; $C http://x/api/collections -H "$H" </dev/null | j "print('  collections:', [(c['id'],c['name']) for c in d.get('items',d if isinstance(d,list) else [])][:5])"
echo "## 2. 前端可达 + v0.2.0 标记"
HTML=$($C http://x/); echo "$HTML" | grep -q 'id="ocrBase"' && ok "index.html 含 OCR 设置模块" || ng "index.html 缺 OCR 设置模块"
echo "$HTML" | grep -q 'reparseDoc' && ok "index.html 含重新解析按钮逻辑" || ng "缺 reparseDoc"
echo "$HTML" | grep -qE '\.png,\.jpg' && ok "file accept 含图片类型" || ng "file accept 缺图片类型"
$C http://x/api/overview -H "$H" </dev/null | j "print('  overview ocrEnabled', d['ocrEnabled'], '| semantic', d['semanticEnabled'], '| queue.processing', d['queue']['processing'])"
echo "## 3. OCR 配置 + 测试"
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' | j "print('  settings ocrEnabled', d['ocrEnabled'], '| baseUrl', d['ocrBaseUrl'])"
$C -X POST http://x/api/ocr/test -H "$H" </dev/null | j "print('  ocr/test ok=',d['ok'],'model=',d.get('model'),'err=',d.get('error'))"
echo "## 4. 上传真实扫描版 PDF（自造：图片→PDF）"
# 真实文字扫描件（PIL+NotoSansCJK 渲染，本地 scripts/make_fixtures.py 生成，随 tarball 传入）
for f in scan.pdf scan.png; do [ -s /tmp/kbfix/$f ] || { ng "缺测试素材 $f"; exit 3; }; done
echo "  素材 scan.pdf=$(stat -c%s /tmp/kbfix/scan.pdf)B scan.png=$(stat -c%s /tmp/kbfix/scan.png)B"
echo "## 5. 上传扫描版 PDF → 期望走 OCR 分支"
R=$($C -X POST "http://x/api/documents?collectionId=1" -H "$H" -F "file=@/tmp/kbfix/scan.pdf" </dev/null); echo "  上传响应: ${R:0:160}"; DID=$(echo "$R" | j "print(d.get('id') or d.get('document',{}).get('id',''))"); echo "  上传 doc id=$DID"
sleep 6
$C http://x/api/documents/$DID -H "$H" </dev/null | j "print('  doc', d['id'], d['status'], 'chunks', d['chunk_count'], 'note', repr(d['note']), 'err', repr(d['error'])[:80])"
ST=$($C http://x/api/documents/$DID -H "$H" </dev/null | j "print(d['status'])")
chk "扫描版 PDF 状态" "$ST" "ready"
echo "## 6. 上传 PNG 图片 → 期望 OCR 入库"
R=$($C -X POST "http://x/api/documents?collectionId=1" -H "$H" -F "file=@/tmp/kbfix/scan.png" </dev/null); echo "  上传响应: ${R:0:160}"; PID=$(echo "$R" | j "print(d.get('id') or d.get('document',{}).get('id',''))"); echo "  上传 doc id=$PID"
sleep 5
$C http://x/api/documents/$PID -H "$H" </dev/null | j "print('  doc', d['id'], d['status'], 'chunks', d['chunk_count'], 'note', repr(d['note']), 'ctype', d['content_type'])"
ST=$($C http://x/api/documents/$PID -H "$H" </dev/null | j "print(d['status'])")
chk "PNG 图片状态" "$ST" "ready"
echo "## 7. reparse（ready→queued→ready）"
CODE=$($C -X POST http://x/api/documents/$PID/reparse -H "$H" -o /dev/null -w '%{http_code}' </dev/null); chk "reparse 返回" "$CODE" "202"
sleep 4
ST=$($C http://x/api/documents/$PID -H "$H" </dev/null | j "print(d['status'])"); chk "reparse 后状态" "$ST" "ready"
echo "## 8. 搜索命中 OCR 文本"
$C "http://x/api/search?q=%E6%B5%8B%E8%AF%95&collectionId=1" -H "$H" </dev/null | j "print('  search total', d.get('total'), 'took', d.get('tookMs'), 'ms')"
echo "## 9. MCP + CLI"; cd /tmp
MCP=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>&1); echo "$MCP" | grep -q '"kb.search"' && ok "MCP stdio tools/list 含 kb.search" || ng "MCP tools/list 异常: $(echo "$MCP" | grep -v "^  File|^    " | tail -3 | tr "\n" " ")"
CLI=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py health </dev/null 2>&1); echo "$CLI" | grep -q '"status": "ok"' && ok "CLI health（以 runiu-kb 用户）" || ng "CLI health 异常: $(echo "$CLI" | grep -v "^  File|^    " | tail -3 | tr "\n" " ")"
CLI2=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py search "儒牛知识库" --limit 3 </dev/null 2>&1); echo "$CLI2" | grep -q '儒牛知识库' && ok "CLI search 命中 OCR 文本" || ng "CLI search 异常: $(echo "$CLI2" | head -3 | tr '\n' ' ')"
echo "## 10. 清理测试文档"
for i in $DID $PID; do $C -X DELETE http://x/api/documents/$i -H "$H" -o /dev/null; done; ok "清理"
echo; echo "==== E2E RESULT: PASS=$P FAIL=$F ===="
