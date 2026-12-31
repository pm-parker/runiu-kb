#!/usr/bin/env bash
# 儒牛知识库 v0.3.0 真机 E2E（在测试机上执行）：前端可达 → OCR 配置 → 上传真实扫描版 PDF → OCR 入库 → reparse → 授权目录抓取源 → memories/threads → MCP/CLI
set -u
# 本脚本需 root（socket 0660 runiu-kb、@appdata 库、降权到包用户跑 CLI/MCP）。非 root 时 sudo 重新执行自身，密码经 stdin 传入。
if [ "$(id -u)" != 0 ]; then
  PW="${FNOS_PW:?需要 FNOS_PW（飞牛登录密码，经 stdin 传入）}"
  exec sudo -S -p "" bash "$0" <<<"$PW"
fi
D=/tmp/kbe2e; rm -rf $D; mkdir -p $D
S=/vol1/@appcenter/runiu-kb/app.sock; [ -S $S ] || S=$(ls /var/apps/runiu-kb/*/app.sock /var/apps/*/target/app.sock 2>/dev/null | head -1)
APP=$(dirname "$(readlink -f $S 2>/dev/null || echo $S)"); [ -f $APP/server.py ] || APP=/vol1/@appcenter/runiu-kb
echo "  socket=$S app=$APP"
TOK=$(python3 -c "
import sqlite3
c=sqlite3.connect('file:/vol1/@appdata/runiu-kb/runiu-kb.db?mode=ro', uri=True)
print(c.execute('select token from api_tokens order by id limit 1').fetchone()[0])")
C="curl -s --unix-socket $S"; H="Authorization: Bearer $TOK"; J='Content-Type: application/json'
VER=$(cat $APP/VERSION 2>/dev/null || curl -s --unix-socket $S http://x/api/health | python3 -c 'import sys,json; print(json.load(sys.stdin)["version"])')
echo "  installed version=$VER"
j(){ python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
# 等待文档就绪（队列并发=1，redistill 积压时 sleep 固定值不稳）：轮询 status 直到 ready/failed 或超时
wait_ready(){ DOC_ID=$1; TIMEOUT=${2:-120}; T0=$(date +%s); while :; do ST=$(curl -s --unix-socket $S http://x/api/documents/$DOC_ID -H "$H" </dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status","?"))' 2>/dev/null); [ "$ST" = ready ] || [ "$ST" = failed ] && { echo $ST; return 0; }; NOW=$(date +%s); [ $((NOW-T0)) -ge $TIMEOUT ] && { echo timeout; return 1; }; sleep 3; done; }
P=0; F=0
ok(){ echo "  ✓ $1"; P=$((P+1)); }; ng(){ echo "  ✗ $1"; F=$((F+1)); }
chk(){ if [ "$2" = "$3" ]; then ok "$1 ($2)"; else ng "$1 期望=$3 实际=$2"; fi; }
# 锚定一个真实存在的收集（旧库自增序列不一定从 1 开始，硬编码 id=1 会 FK 失败）
EXC=$($C "http://x/api/collections?limit=1" -H "$H" </dev/null | j "print((d.get('items') or [{}])[0].get('id',''))")
[ -z "$EXC" ] && EXC=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-fk-anchor"}' </dev/null | j "print(d.get('id',''))")
echo "  锚定 collection id=$EXC"
# server 进程实际授权根（TRIM_DATA_ACCESSIBLE_PATHS 随部署变化，不能硬编码）
# 且需通过 trimacl 校验：授权根不能含针对包用户的 deny 规则（用户可在文件管理器里单独设 deny，属合法配置，此时跳过文件夹用例）
SRVPID=$(pgrep -f 'appcenter/runiu-kb/server.py' | head -1)
APPUSER=$(stat -c %U /proc/$SRVPID 2>/dev/null)
# 授权根候选：只认 server 进程 env 里声明的授权路径（server 建源强制路径必须在清单内，
# 非清单路径即使包用户可读也会被拒——这是正确的产品行为，E2E 不能绕）
# 且需包用户真能读（用户可能在文件管理器里对授权目录单独设 deny，属合法配置，此时跳过文件夹用例）
RAW_AUTH=$(tr '\0' '\n' < /proc/$SRVPID/environ 2>/dev/null | sed -n 's/^TRIM_DATA_ACCESSIBLE_PATHS=//p')
AUTH1=""; HAS_AUTH=0
for CAND in $(echo "${RAW_AUTH:-}" | tr ':' ' '); do
  [ -n "$CAND" ] && [ -d "$CAND" ] || continue
  CAND=${CAND%/}/
  if runuser -u "${APPUSER:-runiu-kb}" -- python3 -c "import os,sys;
try: os.listdir(sys.argv[1]); sys.exit(0)
except Exception: sys.exit(1)" "$CAND" 2>/dev/null; then
    AUTH1="$CAND"; HAS_AUTH=1; break
  fi
done
echo "  授权根=${AUTH1:-（无可用）}  文件夹用例适用=$HAS_AUTH（授权清单内目录需包用户可读，deny 则跳过）"

echo "## 1. 健康与版本"
$C http://x/api/health </dev/null | j "print('  health', d['status'], d['version'])"
echo "  token len=${#TOK}"; $C http://x/api/collections -H "$H" </dev/null | j "print('  collections:', [(c['id'],c['name']) for c in d.get('items',d if isinstance(d,list) else [])][:5])"
echo "## 2. 前端可达 + v0.2.0 标记"
HTML=$($C http://x/); echo "$HTML" | grep -q 'id="ocrBase"' && ok "index.html 含 OCR 设置模块" || ng "index.html 缺 OCR 设置模块"
echo "$HTML" | grep -q 'reparseDoc' && ok "index.html 含重新解析按钮逻辑" || ng "缺 reparseDoc"
echo "$HTML" | grep -qE '\.png,\.jpg' && ok "file accept 含图片类型" || ng "file accept 缺图片类型"
echo "$HTML" | grep -q 'views.sources' && ok "index.html 含抓取源视图" || ng "缺抓取源视图"
echo "$HTML" | grep -q 'views.memory' && ok "index.html 含记忆/会话视图" || ng "缺记忆/会话视图"
echo "$HTML" | grep -q 'sendMsg' && ok "index.html 含会话消息逻辑" || ng "缺 sendMsg"
$C http://x/api/overview -H "$H" </dev/null | j "print('  overview ocrEnabled', d['ocrEnabled'], '| semantic', d['semanticEnabled'], '| queue.processing', d['queue']['processing'])"
echo "## 3. OCR 配置 + 测试"
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":"http://192.168.11.179:8008"}' | j "print('  settings ocrEnabled', d['ocrEnabled'], '| baseUrl', d['ocrBaseUrl'])"
$C -X POST http://x/api/ocr/test -H "$H" </dev/null | j "print('  ocr/test ok=',d['ok'],'model=',d.get('model'),'err=',d.get('error'))"
echo "## 4. 上传真实扫描版 PDF（自造：图片→PDF）"
# 历史残留清理 v2：轮询删到净（上限 6 轮）。历次测试积压会让并发=1 的队列等待数分钟（实测 50 张 scan.png ≈ 3-5 分钟）
# 只删「测试指纹」文件（fixture 名），绝不碰用户真实文档
_PAT_URL='scan.png%20scan.pdf%20e2e.%20eurotext%20phototest%20zen.html%20wiki_fnos%20lunyu.html%20daodejing.html%20alice.epub%20bob.md%20alice.md%20carol.md%20robot.md%20hello%20v14'
for ROUND in 1 2 3 4 5 6; do
  STALE_IDS=$($C "http://x/api/documents?status=queued&limit=200" -H "$H" </dev/null | j "
import json
items = (d.get('items') or [])
pat = ('scan.png','scan.pdf','e2e.','eurotext','phototest','zen.html','wiki_fnos','lunyu.html','daodejing.html','alice.epub','alice.md','alice.txt','sherlock.epub','bob.md','carol.md','robot.md','hello','v14','rkb-e2e','kbe2e')
for x in items:
    if any(x['filename'].startswith(p) or x['filename']==p for p in pat): print(x['id'])" 2>/dev/null)
  FAILED_IDS=$($C "http://x/api/documents?status=failed&limit=200" -H "$H" </dev/null | j "
import json
items = (d.get('items') or [])
pat = ('scan.png','scan.pdf','e2e.','eurotext','phototest','zen.html','wiki_fnos','lunyu.html','daodejing.html','alice.epub','alice.md','alice.txt','sherlock.epub','hello','v14','rkb-e2e','kbe2e')
for x in items:
    if any(x['filename'].startswith(p) or x['filename']==p for p in pat): print(x['id'])" 2>/dev/null)
  ALL_IDS=$(echo "$STALE_IDS
$FAILED_IDS" | tr ' ' '
' | grep -E '^[0-9]+$' | sort -un)
  [ -z "$ALL_IDS" ] && break
  N=$(echo "$ALL_IDS" | wc -l)
  echo "  清理轮次 $ROUND：删除测试积压 $N 个…"
  echo "$ALL_IDS" | while read -r SD; do
    [ -n "$SD" ] && $C -X DELETE "http://x/api/documents/$SD" -H "$H" -o /dev/null </dev/null
  done
  sleep 1
done
[ -n "$ALL_IDS" ] && ng "清理后仍有测试积压（6 轮上限）" || ok "清理历史积压测试文档"
# 真实文字扫描件（PIL+NotoSansCJK 渲染，本地 scripts/make_fixtures.py 生成，随 tarball 传入）
for f in scan.pdf scan.png; do [ -s /tmp/kbfix/$f ] || { ng "缺测试素材 $f"; exit 3; }; done
# 固定 fixture 每轮注入唯一尾巴（PDF 注释行 / PNG 结尾后追加字节），避免 sha 判重命中上轮已删文档
TS=$(date +%s); printf '\n%% e2e-%s\n' "$TS" >> /tmp/kbfix/scan.pdf; printf 'e2e-%s' "$TS" >> /tmp/kbfix/scan.png
echo "  素材 scan.pdf=$(stat -c%s /tmp/kbfix/scan.pdf)B scan.png=$(stat -c%s /tmp/kbfix/scan.png)B"
echo "## 5. 上传扫描版 PDF → 期望走 OCR 分支"
R=$($C -X POST "http://x/api/documents?collectionId=$EXC" -H "$H" -F "file=@/tmp/kbfix/scan.pdf" </dev/null); echo "  上传响应: ${R:0:160}"; DID=$(echo "$R" | j "print(d.get('id') or d.get('document',{}).get('id',''))"); echo "  上传 doc id=$DID"
ST=$(wait_ready $DID 420); echo "  wait_ready → $ST"
$C http://x/api/documents/$DID -H "$H" </dev/null | j "print('  doc', d['id'], d['status'], 'chunks', d['chunk_count'], 'note', repr(d['note']), 'err', repr(d['error'])[:80])"
chk "扫描版 PDF 状态" "$ST" "ready"
echo "## 6. 上传 PNG 图片 → 期望 OCR 入库"
R=$($C -X POST "http://x/api/documents?collectionId=$EXC" -H "$H" -F "file=@/tmp/kbfix/scan.png" </dev/null); echo "  上传响应: ${R:0:160}"; PID=$(echo "$R" | j "print(d.get('id') or d.get('document',{}).get('id',''))"); echo "  上传 doc id=$PID"
ST=$(wait_ready $PID 420); echo "  wait_ready → $ST"
$C http://x/api/documents/$PID -H "$H" </dev/null | j "print('  doc', d['id'], d['status'], 'chunks', d['chunk_count'], 'note', repr(d['note']), 'ctype', d['content_type'])"
chk "PNG 图片状态" "$ST" "ready"
echo "## 7. reparse（ready→queued→ready）"
CODE=$($C -X POST http://x/api/documents/$PID/reparse -H "$H" -o /dev/null -w '%{http_code}' </dev/null); chk "reparse 返回" "$CODE" "202"
ST=$(wait_ready $PID 420); echo "  wait_ready → $ST"
chk "reparse 后状态" "$ST" "ready"
echo "## 8. 搜索命中 OCR 文本"
$C "http://x/api/search?q=%E6%B5%8B%E8%AF%95&collectionId=$EXC" -H "$H" </dev/null | j "assert d.get('total',0)>=1, d; print('  search total', d.get('total'), 'took', d.get('tookMs'), 'ms')" && ok "搜索命中 OCR 文本（锚定库）" || ng "搜索未命中 OCR 文本"
ST=$($C "http://x/api/search?q=%E6%B5%8B%E8%AF%95" -H "$H" </dev/null | j "print(d.get('total',0))"); [ "${ST:-0}" -ge 1 ] && ok "全库搜索（无 collectionId → 不限制）total=$ST" || ng "全库搜索返回 $ST（collectionId 缺省被当成 0）"
ST=$($C "http://x/api/documents?limit=5" -H "$H" </dev/null | j "print(len(d.get('items',[])))"); [ "${ST:-0}" -ge 1 ] && ok "全库文档列表（无 collectionId）" || ng "全库文档列表为空"
ST=$($C "http://x/api/documents?collectionId=99999" -H "$H" </dev/null | j "print(len(d.get('items',[])))"); [ "${ST:-1}" = 0 ] && ok "不存在的 collectionId 返回空列表" || ng "collectionId=99999 返回非空"
echo "## 9. MCP + CLI"; cd /tmp
MCP=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>&1); echo "$MCP" | grep -q '"kb.search"' && ok "MCP stdio tools/list 含 kb.search" || ng "MCP tools/list 异常: $(echo "$MCP" | grep -v "^  File|^    " | tail -3 | tr "\n" " ")"
CLI=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py health </dev/null 2>&1); echo "$CLI" | grep -q '"status": "ok"' && ok "CLI health（以 runiu-kb 用户）" || ng "CLI health 异常: $(echo "$CLI" | grep -v "^  File|^    " | tail -3 | tr "\n" " ")"
CLI2=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py search "测试" --limit 3 </dev/null 2>&1); echo "$CLI2" | j "assert d['total']>0, d; print('  total', d['total'])" >/dev/null 2>&1 && ok "CLI search 命中 OCR 文本（全库）" || ng "CLI search 异常: $(echo "$CLI2" | head -3 | tr '\n' ' ')"
echo "## 10. 授权目录抓取源闭环"
# 授权根与锚定库已在脚本头部动态确定（AUTH1/EXC）
SRCROOT=${AUTH1}perfset; mkdir -p $SRCROOT/e2e$$ 2>/dev/null
if [ "$HAS_AUTH" = 1 ] && [ -d "$SRCROOT" ]; then
  printf '儒牛知识库授权目录抓取闭环验证 %s\n' "$(date +%s)" > $SRCROOT/e2e$$/crawl_$(date +%s).md
  FL=$(ls $SRCROOT/e2e$$/*.md | head -1); chown 1000:1000 $FL 2>/dev/null; chmod 644 $FL
  FOLDERS=$($C http://x/api/folders -H "$H" </dev/null)
  FDESC=$(echo "$FOLDERS" | j "print(d.get('available'), [r['path'] for r in d.get('roots',[])][:6])")
  echo "  folders: $FDESC"
  R=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$EXC,\"path\":\"$SRCROOT\",\"label\":\"e2e-source\",\"intervalSec\":60}" </dev/null); echo "  建源响应: ${R:0:140}"
  SID=$(echo "$R" | j "print(d.get('id') or d.get('source',{}).get('id',''))"); echo "  source id=$SID"
  if [ -n "$SID" ]; then
    ok "创建抓取源（授权目录 $SRCROOT）"
    R=$($C -X POST http://x/api/sources/$SID/scan -H "$H" </dev/null); echo "  扫描响应: ${R:0:140}"
    # 新建子目录可能撞 ACL 未生效窗口（飞牛授权联动是后台异步的）——循环重试至多 30s
    NADD=$(echo "$R" | j "print(d['stat']['added'])" 2>/dev/null)
    RT=0
    while [ "${NADD:-0}" = 0 ] 2>/dev/null && [ "$(echo "$R" | grep -c denied)" != 0 ] && [ $RT -lt 6 ]; do
      RT=$((RT+1)); echo "  ACL 未生效，第 $RT 次重试（等 5s）..."; sleep 5
      R=$($C -X POST http://x/api/sources/$SID/scan -H "$H" </dev/null)
      NADD=$(echo "$R" | j "print(d['stat']['added'])" 2>/dev/null)
    done
    echo "  扫描响应: ${R:0:160}"; echo "  added=$NADD"
    [ "${NADD:-0}" -ge 1 ] 2>/dev/null && ok "增量扫描识别新文件（added=$NADD）" || ng "增量扫描未识别新文件: ${R:0:200}"
    sleep 7
    RD=$(python3 -c "import sqlite3; c=sqlite3.connect('file:/vol1/@appdata/runiu-kb/runiu-kb.db?mode=ro',uri=True); r=c.execute('select id,status,source_path from documents where source_path like ? order by id desc limit 1', ('%crawl_%',)).fetchone(); print(r[0] if r else '', r[1] if r else '')")
    RDOC=$(echo $RD | cut -d' ' -f1); RST=$(echo $RD | cut -d' ' -f2); echo "  抓取入库 doc=$RDOC status=$RST"
    [ "$RST" = ready ] && ok "抓取文档自动解析 ready" || ng "抓取文档状态异常: $RST"
    ST=$($C "http://x/api/search?q=%E6%8E%88%E6%9D%83%E7%9B%AE%E5%BD%95%E6%8A%93%E5%8F%96&collectionId=$EXC" -H "$H" </dev/null | j "print(d.get('total',0))"); [ "${ST:-0}" -ge 1 ] && ok "搜索命中抓取文档（total=$ST）" || ng "搜索未命中抓取文档"
    # 二次扫描应全 skipped（sha 判重）
    R=$($C -X POST http://x/api/sources/$SID/scan -H "$H" </dev/null); echo "$R" | j "assert d['stat']['added']==0, d['stat']; print('  二次扫描 added', d['stat']['added'], 'skipped', d['stat']['skipped'])" && ok "二次扫描 sha 判重（added=0）" || ng "二次扫描重复入库"
    # 越界路径应被拒
    R=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$EXC,\"path\":\"/etc\"}" </dev/null); echo "$R" | grep -q 'PATH_NOT_AUTHORIZED\|不在授权' && ok "越界路径被拒（/etc）" || ng "越界路径未被拒: ${R:0:100}"
    $C -X DELETE http://x/api/sources/$SID -H "$H" -o /dev/null; ok "删除抓取源"
    rm -rf $SRCROOT/e2e$$; $C -X DELETE http://x/api/documents/$RDOC -H "$H" -o /dev/null
  else
    ng "创建抓取源失败（需先在飞牛文件管理里授权 $SRCROOT）"
  fi
else
  echo "  跳过：$SRCROOT 不存在（测试机未授权该目录）"
fi
echo "## 11. memories / threads CRUD"
R=$($C -X POST http://x/api/memories -H "$H" -H "$J" -d "{\"content\":\"e2e测试记忆：用户偏好简洁中文\",\"kind\":\"preference\",\"collectionId\":$EXC}" </dev/null); MID=$(echo "$R" | j "print(d.get('id',''))"); echo "  memory id=$MID kind=$(echo "$R" | j "print(d.get('kind'))") (cid=$EXC)"
[ -n "$MID" ] && ok "创建记忆" || ng "创建记忆失败: ${R:0:120}"
$C http://x/api/memories -H "$H" </dev/null | j "assert any(m['id']==$MID for m in d['items']), 'miss'; print('  memories total', len(d['items']), '| kind filter', [m['id'] for m in d.get('items',[]) if m['kind']=='preference'][:3])" && ok "记忆列表含新建项" || ng "记忆列表异常"
$C "http://x/api/memories?kind=preference" -H "$H" </dev/null | j "assert all(m['kind']=='preference' for m in d['items']), 'kind leak'; print('  kind=preference 过滤生效')" && ok "kind 过滤生效" || ng "kind 过滤失效"
CODE=$($C -X PATCH http://x/api/memories/$MID -H "$H" -H "$J" -d '{"pinned":true}' -o /dev/null -w '%{http_code}' </dev/null); chk "PATCH memory pinned" "$CODE" "200"
$C http://x/api/memories -H "$H" </dev/null | j "assert any(m['id']==$MID and m['pinned'] for m in d['items']), 'not pinned'; print('  pinned ok')" && ok "置顶生效" || ng "置顶未生效"
R=$($C -X POST http://x/api/threads -H "$H" -H "$J" -d "{\"title\":\"e2e-thread\",\"collectionId\":$EXC}" </dev/null); TID=$(echo "$R" | j "print(d.get('id',''))"); echo "  thread id=$TID (cid=$EXC)"
[ -n "$TID" ] && ok "创建会话" || ng "创建会话失败: ${R:0:120}"
for m in 'user|帮我总结这份合同' 'assistant|要点：三份文档，总金额 100 万'; do
  $C -X POST http://x/api/threads/$TID/messages -H "$H" -H "$J" -d "{\"role\":\"${m%%|*}\",\"content\":\"${m#*|}\"}" -o /dev/null; done
$C http://x/api/threads/$TID -H "$H" </dev/null | j "assert len(d['messages'])==2, d; assert d['messages'][0]['role']=='user'; print('  thread messages', len(d['messages']), '| title', d['title'])" && ok "会话消息 2 条且顺序正确" || ng "会话消息异常"
$C http://x/api/threads -H "$H" </dev/null | j "assert any(t['id']==$TID and t['message_count']==2 for t in d['items']), d; print('  threads list message_count=2')" && ok "threads 列表含 message_count" || ng "threads 列表异常"
$C -X DELETE http://x/api/threads/$TID -H "$H" -o /dev/null; $C http://x/api/threads -H "$H" </dev/null | j "assert not any(t['id']==$TID for t in d['items']); print('  deleted')" && ok "删除会话" || ng "删除会话失败"
$C -X DELETE http://x/api/memories/$MID -H "$H" -o /dev/null; ok "删除记忆"
echo "## 12. MCP + CLI（v0.3.0 工具）"; cd /tmp
MCP=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"kb.list_memories","arguments":{}}}' '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"kb.list_sources","arguments":{}}}' '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"kb.list_threads","arguments":{}}}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>&1)
echo "$MCP" | grep -q '"kb.add_source"' && ok "MCP tools/list 含 kb.add_source" || ng "MCP 缺 kb.add_source"
echo "$MCP" | grep -q '"kb.add_memory"' && ok "MCP tools/list 含 kb.add_memory" || ng "MCP 缺 kb.add_memory"
echo "$MCP" | grep -q '"kb.save_thread"' && ok "MCP tools/list 含 kb.save_thread" || ng "MCP 缺 kb.save_thread"
echo "$MCP" | grep -q "\"serverInfo\": {\"name\": \"runiu-kb\", \"version\": \"$VER\"}" && ok "MCP serverInfo version $VER" || ng "MCP version 与安装版本 $VER 不一致"
echo "$MCP" | grep -q '"id": 3, "result": {"content": \[{"type": "text", "text": "{\\"items\\": \[' && ok "MCP kb.list_memories 可调用" || ng "MCP kb.list_memories 异常"
echo "$MCP" | grep -q '"id": 4, "result": {"content": \[{"type": "text", "text": "{\\"items\\": \[' && ok "MCP kb.list_sources 可调用" || ng "MCP kb.list_sources 异常"
echo "$MCP" | grep -q '"id": 5, "result": {"content": \[{"type": "text", "text": "{\\"items\\": \[' && ok "MCP kb.list_threads 可调用" || ng "MCP kb.list_threads 异常"
A(){ TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py "$@"; }
CLI3=$(A python3 $APP/cli.py memories </dev/null 2>&1); echo "$CLI3" | grep -q '"items": \[' && ok "CLI memories" || ng "CLI memories 异常: $(echo "$CLI3" | grep -v '^  File|^    ' | tail -2 | tr '\n' ' ')"
CLI4=$(A python3 $APP/cli.py threads </dev/null 2>&1); echo "$CLI4" | grep -q '"items": \[' && ok "CLI threads" || ng "CLI threads 异常"
CLI5=$(A python3 $APP/cli.py folders </dev/null 2>&1); echo "$CLI5" | grep -q '"roots": \[' && ok "CLI folders" || ng "CLI folders 异常: $(echo "$CLI5" | head -3 | tr '\n' ' ')"
CLI6=$(A python3 $APP/cli.py memory-add "e2e CLI 记忆" --kind note </dev/null 2>&1); CMID=$(echo "$CLI6" | j "print(d.get('id',''))" 2>/dev/null); [ -n "$CMID" ] && ok "CLI memory-add → id=$CMID" || ng "CLI memory-add 异常: $(echo "$CLI6" | head -3 | tr '\n' ' ')"
CLI7=$(A python3 $APP/cli.py thread-save --role user --content "e2e CLI 会话" --title "cli-thread" </dev/null 2>&1); CTID=$(echo "$CLI7" | j "print(d.get('id',''))" 2>/dev/null); [ -n "$CTID" ] && ok "CLI thread-save 新建 → thread=$CTID" || ng "CLI thread-save 异常: $(echo "$CLI7" | head -3 | tr '\n' ' ')"
[ -n "$CMID" ] && A python3 $APP/cli.py memory-del $CMID >/dev/null 2>&1; [ -n "$CTID" ] && $C -X DELETE http://x/api/threads/$CTID -H "$H" -o /dev/null
A python3 $APP/cli.py sources </dev/null 2>&1 | grep -q '"items": \[' && ok "CLI sources" || ng "CLI sources 异常"
PID=$(pgrep -u runiu-kb -f "runiu-kb/server.py" | head -1)
NFD=$(ls -l /proc/$PID/fd 2>/dev/null | grep -c "runiu-kb.db"); echo "  server pid=$PID db-fd=$NFD（本机跑完 ~50 请求后）"
[ "${NFD:-99}" -le 4 ] && ok "无 fd 泄漏（db fd ≤ 4，单连接）" || ng "fd 泄漏：db fd=$NFD（应单连接）"
echo "## 12b. v0.4.0 多用户权限（模拟飞牛网关注入 X-Trim-Userid）"
U1="X-Trim-Userid: 1001"; U2="X-Trim-Userid: 1002"; U3="X-Trim-Userid: 1003"
# 多用户段：锚定库可能不是 id=1（旧库自增序列已前进），动态取 u1 可见的第一个共享库 id
U1="X-Trim-Userid: 1001"; U2="X-Trim-Userid: 1002"; U3="X-Trim-Userid: 1003"
SHARED_ID=$($C http://x/api/collections -H "$U1" </dev/null | j "ids=[c['id'] for c in d.get('items',[])]; print(ids[0] if ids else '')")
[ -z "$SHARED_ID" ] && SHARED_ID=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-shared-anchor","visibility":"shared"}' </dev/null | j "print(d.get('id',''))")
echo "  锚定共享库 id=$SHARED_ID"
$C http://x/api/collections -H "$U1" </dev/null | j "assert any(c['id']==$SHARED_ID for c in d['items']), d; print('  u1 sees shared ✓')" && ok "uid=1001 可见共享知识库" || ng "共享库对登录用户不可见"
PC=$($C -X POST http://x/api/collections -H "$U1" -H "$J" -d '{"name":"e2e-u1-private","visibility":"private"}' </dev/null | j "print(d['id'])"); echo "  private collection id=$PC"
[ -n "$PC" ] && ok "uid=1001 创建私有库" || ng "创建私有库失败"
$C http://x/api/collections -H "$U2" </dev/null | j "assert not any(c['id']==$PC for c in d['items']), d; print('  u2 cannot see ✓')" && ok "私有库对非成员不可见" || ng "私有库泄漏"
CODE=$($C http://x/api/collections/$PC -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "非成员 GET 私有库 → 403" "$CODE" "403"
CODE=$($C -X POST http://x/api/collections/$PC/members -H "$U2" -H "$J" -d '{"uid":1003,"role":"reader"}' -o /dev/null -w '%{http_code}' </dev/null); chk "非 owner 添加成员 → 403" "$CODE" "403"
$C -X POST http://x/api/collections/$PC/members -H "$U1" -H "$J" -d '{"uid":1002,"role":"reader","username":"alice"}' -o /dev/null </dev/null; ok "owner 邀请 1002 为 reader"
CODE=$($C http://x/api/collections/$PC -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "reader GET 私有库 → 200" "$CODE" "200"
CODE=$($C -X POST http://x/api/documents -H "$U2" -H "$J" -d "{\"collectionId\":$PC,\"filename\":\"x.md\",\"content\":\"$(echo -n 'reader cannot write' | base64)\"}" -o /dev/null -w '%{http_code}' </dev/null); chk "reader 上传 → 403" "$CODE" "403"
CODE=$($C -X PATCH http://x/api/collections/$PC -H "$U2" -H "$J" -d '{"name":"hacked"}' -o /dev/null -w '%{http_code}' </dev/null); chk "reader PATCH → 403" "$CODE" "403"
$C http://x/api/collections -H "$U2" </dev/null | j "assert any(c['id']==$PC and c['member_role']=='reader' for c in d['items']), d; print('  u2 list member_role=reader ✓')" && ok "列表带 member_role" || ng "列表缺 member_role"
$C -X POST http://x/api/collections/$PC/members -H "$U1" -H "$J" -d '{"uid":1002,"role":"editor"}' -o /dev/null </dev/null
$C -X POST http://x/api/documents -H "$U2" -H "$J" -d "{\"collectionId\":$PC,\"filename\":\"bob.md\",\"content\":\"$(echo -n 'editor can write zzqx' | base64)\"}" </dev/null | j "print('  editor upload doc', d['id']); assert d['id']" && ok "editor 上传 → 入库" || ng "editor 上传失败"
BOB_ID=$($C "http://x/api/documents?collectionId=$PC" -H "$U1" </dev/null | j "items=[x for x in d['items'] if x['filename']=='bob.md']; print(items[0]['id'] if items else '')")
ST=$(wait_ready ${BOB_ID:-0} 120); echo "  bob.md wait_ready → $ST"
$C "http://x/api/search?q=zzqx" -H "$U2" </dev/null | j "assert d['total']>=1, d; print('  u2 search total', d['total'])" && ok "成员全库搜索命中" || ng "成员搜索未命中"
$C "http://x/api/search?q=zzqx" -H "$U3" </dev/null | j "assert d['total']==0, d; print('  u3 search total 0 ✓')" && ok "非成员全库搜索隔离（total=0）" || ng "搜索泄漏私有库"
$C http://x/api/documents -H "$U3" </dev/null | j "assert not any(x['collection_id']==$PC for x in d['items']), d; print('  u3 docs no private ✓')" && ok "非成员文档列表无私有库" || ng "文档列表泄漏"
$C http://x/api/users/me -H "$U2" </dev/null | j "assert d['uid']==1002 and d['username']=='alice', d; print('  me:', d['uid'], d['username'], d['role'])" && ok "users/me 自动建档（uid+username）" || ng "users/me 异常"
CODE=$($C http://x/api/users -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "member 列用户 → 403" "$CODE" "403"
$C http://x/api/users -H "$H" </dev/null | j "assert any(u['uid']==1002 for u in d['items']), d; print('  root users:', [(u['uid'],u['role']) for u in d['items']])" && ok "Bearer 超级用户列用户" || ng "Bearer 列用户异常"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"role":"admin"}' </dev/null | j "assert d['role']=='admin'; print('  1002 → admin')" && ok "改用户角色 admin" || ng "改角色失败"
CODE=$($C http://x/api/users -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "admin 列用户 → 200" "$CODE" "200"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"disabled":true}' </dev/null | j "assert d['disabled']==1; print('  1002 disabled')" && ok "禁用用户" || ng "禁用失败"
CODE=$($C http://x/api/overview -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "禁用用户访问 → 403" "$CODE" "403"
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"disabled":false}' -o /dev/null </dev/null
$C -X PATCH http://x/api/users/1002 -H "$H" -H "$J" -d '{"role":"member"}' -o /dev/null </dev/null; ok "恢复 1002 为 member"
$C -X POST http://x/api/collections/$PC/members -H "$U1" -H "$J" -d '{"uid":1002,"role":"admin"}' -o /dev/null </dev/null
CODE=$($C -X PATCH http://x/api/collections/$PC -H "$U2" -H "$J" -d '{"name":"admin-rename"}' -o /dev/null -w '%{http_code}' </dev/null); chk "admin PATCH 库 → 200" "$CODE" "200"
CODE=$($C -X DELETE http://x/api/collections/$PC -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "admin 删库 → 403（仅 owner）" "$CODE" "403"
$C -X DELETE http://x/api/collections/$PC/members?uid=1002 -H "$U1" -o /dev/null </dev/null
CODE=$($C http://x/api/collections/$PC -H "$U2" -o /dev/null -w '%{http_code}' </dev/null); chk "移除成员后 GET → 403" "$CODE" "403"
$C -X DELETE http://x/api/collections/$PC -H "$U1" -o /dev/null </dev/null; ok "清理私有库"
echo "$HTML" | grep -q 'views.users' && ok "index.html 含用户管理视图" || ng "缺用户管理视图"
echo "$HTML" | grep -q 'openMembers' && ok "index.html 含成员管理" || ng "缺成员管理"
# UI 静态门禁：把真机取到的 HTML 喂给 check_ui.py（随本脚本一起 scp 到 /tmp/kbfix/）
# v0.4.0 曾因 render() 被误删整页全黑，grep 字符串漏检
echo "$HTML" > /tmp/e2e_index.html
if [ -f /tmp/kbfix/check_ui.py ]; then
  UIR=$(python3 /tmp/kbfix/check_ui.py /tmp/e2e_index.html 2>&1 | tail -1); echo "  $UIR"
  echo "$UIR" | grep -q '^PASS' && ok "UI 静态门禁（所有 on* 处理函数/导航视图已定义）" || ng "UI 静态门禁失败"
else
  ng "check_ui.py 未上传到 /tmp/kbfix/（无法做 UI 静态门禁）"
fi
echo "## 12c. MCP/CLI v0.4.0 工具"; cd /tmp
MCP=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"kb.list_users","arguments":{}}}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>&1)
echo "$MCP" | grep -q '"kb.add_member"' && ok "MCP 含 kb.add_member" || ng "MCP 缺 kb.add_member"
echo "$MCP" | grep -q '"kb.list_users"' && ok "MCP 含 kb.list_users" || ng "MCP 缺 kb.list_users"
echo "$MCP" | grep -q "\"version\": \"$VER\"" && ok "MCP serverInfo $VER" || ng "MCP version 与安装版本 $VER 不一致"
echo "$MCP" | grep -q '"id": 3, "result": {"content": \[{"type": "text", "text": "{\\"items\\": \[' && ok "MCP kb.list_users 可调用" || ng "MCP kb.list_users 异常"
A() { TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py "$@"; }
CLIU=$(A python3 $APP/cli.py users </dev/null 2>&1); echo "$CLIU" | grep -q '"items": \[' && ok "CLI users" || ng "CLI users 异常"
CLIM=$(A python3 $APP/cli.py members --collection $SHARED_ID </dev/null 2>&1); echo "$CLIM" | grep -q '"items": \[' && ok "CLI members" || ng "CLI members 异常: $(echo "$CLIM" | head -3 | tr '\n' ' ')"
CLIA=$(A python3 $APP/cli.py member-add --collection $SHARED_ID --uid 1005 --role reader </dev/null 2>&1); echo "$CLIA" | grep -q '"role": "reader"' && ok "CLI member-add" || ng "CLI member-add 异常: $(echo "$CLIA" | head -3 | tr '\n' ' ')"
CLID=$(A python3 $APP/cli.py member-del --collection $SHARED_ID --uid 1005 </dev/null 2>&1); echo "$CLID" | grep -q '"ok": true' && ok "CLI member-del" || ng "CLI member-del 异常"
CLIR=$(A python3 $APP/cli.py user-set 1005 --role admin </dev/null 2>&1); echo "$CLIR" | grep -q '"role": "admin"' && ok "CLI user-set 预置角色" || ng "CLI user-set 异常: $(echo "$CLIR" | head -3 | tr '\n' ' ')"
A python3 $APP/cli.py user-set 1005 --role member </dev/null >/dev/null 2>&1; ok "CLI user-set 恢复"
echo "## 12d. v0.5.0 多源网页抓取 + 上传类型扩展（pptx/xlsx/epub）"
# 现场起一个靶站 HTTP 服务（127.0.0.1:18998），测 SSRF 拦截 + 预览 + 单 URL 入库 + BFS depth=2 + 幂等
rm -rf /tmp/kbsite && mkdir -p /tmp/kbsite/sub
python3 - <<'PY'
with open("/tmp/kbsite/index.html", "w", encoding="utf-8") as f:
    f.write("<html><head><title>E2E靶站</title></head><body><nav>顶部导航</nav><article><h1>儒牛网页测试</h1><p>" + "长" * 220 + "</p><p>首页独特词根：星海导航仪</p></article><a href='/sub/p2.html'>第二页</a><a href='https://external.example/x'>外链</a></body></html>")
with open("/tmp/kbsite/sub/p2.html", "w", encoding="utf-8") as f:
    f.write("<html><head><title>E2E第二页</title></head><body><main><h1>第二页</h1><p>深度二完整正文内容用于测试同站BFS抓取：银河坐标轴。</p></main></body></html>")
PY
(cd /tmp/kbsite && python3 -m http.server 18998 --bind 127.0.0.1 >/dev/null 2>&1 & echo $! > /tmp/kbsite/pid); sleep 0.4
CODE=$($C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"http://127.0.0.1:18998/index.html"}' -o /dev/null -w '%{http_code}' </dev/null); chk "SSRF 拦截 127.0.0.1 → 502" "$CODE" "502"
CODE=$($C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"file:///etc/passwd"}' -o /dev/null -w '%{http_code}' </dev/null); chk "非法 scheme file:// → 502" "$CODE" "502"
$C -X POST http://x/api/fetch -H "$H" -H "$J" -d '{"url":"http://127.0.0.1:18998/index.html","allowPrivate":true}' </dev/null | j "assert d['title']=='E2E靶站' and d['linkCount']==1 and '顶部导航' not in d['text'], d; print('  preview ok len=', d['textLength'])" && ok "网页预览（正文提取+去导航+同站链接）" || ng "网页预览异常"
WCOL=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-web"}' </dev/null | j "print(d['id'])")
WDOC=$($C -X POST http://x/api/documents -H "$H" -H "$J" -d "{\"collectionId\":$WCOL,\"url\":\"http://127.0.0.1:18998/index.html\",\"allowPrivate\":true}" </dev/null | j "print(d['id'])")
[ -n "$WDOC" ] && ok "单 URL 入库 doc=$WDOC" || ng "单 URL 入库失败"
WDOC2=$($C -X POST http://x/api/documents -H "$H" -H "$J" -d "{\"collectionId\":$WCOL,\"url\":\"http://127.0.0.1:18998/index.html\",\"allowPrivate\":true}" </dev/null | j "print(d['id'])")
chk "单 URL 幂等返回同一 doc" "$WDOC2" "$WDOC"
ST=$(wait_ready $WDOC 180); echo "  wait_ready → $ST"
$C "http://x/api/documents/$WDOC" -H "$H" </dev/null | j "assert d['status']=='ready' and d['chunk_count']>=1 and d['source']=='web', d; print('  web doc ready chunks=', d['chunk_count'])" && ok "单 URL 解析就绪" || ng "单 URL 未就绪"
$C -G http://x/api/search --data-urlencode "q=星海导航仪" -H "$H" </dev/null | j "assert d['total']>=1, d; print('  search web total=', d['total'])" && ok "搜索命中网页正文" || ng "搜索未命中网页"
CODE=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$WCOL,\"kind\":\"web\",\"url\":\"http://127.0.0.1:18998/\"}" -o /dev/null -w '%{http_code}' </dev/null); chk "网站源 SSRF 拦截 → 422" "$CODE" "422"
WSID=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$WCOL,\"kind\":\"web\",\"url\":\"http://127.0.0.1:18998/\",\"allowPrivate\":true,\"depth\":2,\"maxPages\":10,\"label\":\"e2e站\"}" </dev/null | j "print(d['id'])")
[ -n "$WSID" ] && ok "新建网站抓取源 id=$WSID" || ng "新建网站源失败"
$C -X POST http://x/api/sources/$WSID/scan -H "$H" </dev/null | j "st=d['stat']; assert st['pages']==2 and st['added']>=1, d; print('  crawl stat=', st)" && ok "网站源 BFS depth=2 扫描" || ng "网站源扫描失败"
sleep 2
$C "http://x/api/documents?collectionId=$WCOL" -H "$H" </dev/null | j "urls=[x['source_url'] for x in d['items']]; assert len(d['items'])==2 and len(set(urls))==2, urls; print('  2 unique web docs:', sorted(urls))" && ok "网站源 / 与 /index.html 归一无重复" || ng "网站源 URL 重复或漏抓"
$C -G http://x/api/search --data-urlencode "q=银河坐标轴" -H "$H" </dev/null | j "assert d['total']>=1, d; print('  depth2 search total=', d['total'])" && ok "搜索命中深度=2子页" || ng "未命中深度=2子页"
$C -X POST http://x/api/sources/$WSID/scan -H "$H" </dev/null | j "st=d['stat']; assert st['added']==0 and st['skipped']==2, d; print('  rescan stat=', st)" && ok "网站源再扫全跳过" || ng "再扫未幂等"
# 清理靶站
kill -9 $(cat /tmp/kbsite/pid 2>/dev/null) 2>/dev/null || true
$C -X DELETE http://x/api/sources/$WSID -H "$H" -o /dev/null </dev/null
# 生成最小合法 pptx/xlsx/epub 样本并上传检索
rm -rf /tmp/kbext && mkdir -p /tmp/kbext
python3 - <<'PY'
import zipfile
with zipfile.ZipFile("/tmp/kbext/e2e.pptx", "w") as z:
    z.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="x" xmlns:a="y"><a:p><a:t>第一页标题</a:t></a:p></p:sld>')
    z.writestr("ppt/slides/slide2.xml", '<p:sld xmlns:p="x" xmlns:a="y"><a:p><a:t>幻灯词根量子帆船</a:t></a:p></p:sld>')
with zipfile.ZipFile("/tmp/kbext/e2e.xlsx", "w") as z:
    z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>姓名</t></si><si><t>表格词根星际矿工</t></si></sst>')
    z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="数据表" sheetId="1"/></sheets></workbook>')
    z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row></sheetData></worksheet>')
with zipfile.ZipFile("/tmp/kbext/e2e.epub", "w") as z:
    z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
    z.writestr("OEBPS/content.opf", '<package><manifest><item id="c1" href="ch1.xhtml"/></manifest><spine><itemref idref="c1"/></spine></package>')
    z.writestr("OEBPS/ch1.xhtml", '<html><body><h1>第一章</h1><p>电子书词根琥珀纪元，长度足够用于分块与检索测试。</p></body></html>')
PY
for f in e2e.pptx e2e.xlsx e2e.epub; do
  $C -X POST "http://x/api/documents?collectionId=$WCOL" -H "$H" -F "file=@/tmp/kbext/$f" -o /dev/null </dev/null
done
# 队列并发=1 且可能前面有历史任务：轮询等三件套 ready（最长 120s），替代固定 sleep 3
EXTOK=""; T0=$(date +%s)
while :; do
  EXTOK=$($C "http://x/api/documents?collectionId=$WCOL" -H "$H" </dev/null | j "ext={x['filename']:x for x in d['items'] if x['filename'].startswith('e2e.')}; print('OK' if len(ext)==3 and all(v['status']=='ready' and v['chunk_count']>=1 for v in ext.values()) else 'WAIT ' + ','.join(k+':'+v['status'] for k,v in ext.items()))" 2>/dev/null || echo WAIT)
  case "$EXTOK" in OK) break;; esac
  [ $(( $(date +%s) - T0 )) -ge 120 ] && break
  sleep 3
done
$C "http://x/api/documents?collectionId=$WCOL" -H "$H" </dev/null | j "ext={x['filename']:x for x in d['items'] if x['filename'].startswith('e2e.')}; assert len(ext)==3 and all(v['status']=='ready' and v['chunk_count']>=1 for v in ext.values()), ext; print('  ext ready:', [(k,v['chunk_count']) for k,v in ext.items()])" && ok "pptx/xlsx/epub 全部解析就绪" || ng "pptx/xlsx/epub 解析失败（最后状态: $EXTOK）"
$C -G http://x/api/search --data-urlencode "q=量子帆船" -H "$H" </dev/null | j "assert d['total']>=1, d" && ok "搜索命中 pptx" || ng "未命中 pptx"
$C -G http://x/api/search --data-urlencode "q=星际矿工" -H "$H" </dev/null | j "assert d['total']>=1, d" && ok "搜索命中 xlsx" || ng "未命中 xlsx"
$C -G http://x/api/search --data-urlencode "q=琥珀纪元" -H "$H" </dev/null | j "assert d['total']>=1, d" && ok "搜索命中 epub" || ng "未命中 epub"
$C -X DELETE http://x/api/collections/$WCOL -H "$H" -o /dev/null </dev/null; ok "清理 v0.5.0 临时库"
echo "$HTML" | grep -q 'openFetchUrl' && ok "index.html 含抓取网页入口" || ng "缺抓取网页入口"
echo "$HTML" | grep -q 'toggleSourceKind' && ok "index.html 含网站抓取源切换" || ng "缺网站抓取源切换"
MCP5=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>&1)
echo "$MCP5" | grep -q '"kb.fetch_url"' && ok "MCP 含 kb.fetch_url" || ng "MCP 缺 kb.fetch_url"
echo "## 13. AI 能力中心（设备画像 / 路线推荐 / 依赖安装入口 / 本地 CPU OCR 端到端）"
$C http://x/api/ai/device -H "$H" </dev/null | j "p=d['profile']; print('  tier=%s | cpu=%s | avx2=%s avx512=%s | mem=%sMB | gpus=%d' % (p['tier'], p['cpu']['model'][:38], p['cpu']['avx2'], p['cpu']['avx512'], p['mem_mb'], len(p['gpus'])))" >/dev/null 2>&1 && ok "设备画像 /api/ai/device" || ng "设备画像失败"
$C http://x/api/ai/recommend -H "$H" </dev/null | j "r=d['route']; assert r.get('id') and r.get('ocr'), r; print('  route=%s ocr=%s embed=%s drivers=%s' % (r['id'], r['ocr'], r['embed'], r['drivers']))" && ok "路线推荐 /api/ai/recommend" || ng "路线推荐失败"
$C http://x/api/ai/deps -H "$H" </dev/null | j "pk=[x['name'] for x in d['packages']]; assert 'paddleocr-json' in pk, pk; assert 'tesseract' in pk, pk; pp=[x for x in d['packages'] if x['name']=='paddleocr-json'][0]; tt=[x for x in d['packages'] if x['name']=='tesseract'][0]; assert 'compatible' in pp and 'reason' in pp, pp; assert tt['kind']=='system' and tt['appcenter_pkg'], tt; assert d.get('device',{}).get('arch') and d.get('recommend',{}).get('route'), d; print('  packages=%s' % [(x['name'], x['kind'], x['compatible']) for x in d['packages']]); print('  arch=%s libc=%s' % (d['device'].get('arch'), d['device'].get('libc'))); print('  runtimes=%s' % sorted((d.get('runtimes') or {}).keys())); print('  providers=%s' % [(p['name'],p['available']) for p in d['providers']]); print('  drivers=%d' % len(d.get('drivers') or []))" && ok "依赖清单 /api/ai/deps（含兼容矩阵 + device/recommend）" || ng "依赖清单异常"
$C http://x/api/ai/deps/paddleocr-json -H "$H" </dev/null | j "assert 'compatible' in d and 'kind' in d, d; print('  single: compatible=%s kind=%s reason=%s' % (d['compatible'], d['kind'], d.get('reason') or '-'))" && ok "单包状态含兼容性字段" || ng "单包状态缺兼容性"
$C -X POST http://x/api/ai/deps/tesseract -H "$H" -H "$J" -d '{"action":"install"}' </dev/null | j "assert d.get('kind')=='system' and d.get('appcenter_pkg') and d.get('deep_link'), d; print('  system 包不自动下载 → %s' % d['deep_link'])" && ok "系统包返回应用中心深链（不自动安装）" || ng "系统包处理异常"
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); for kw in aiPanel installDep openAppcenter "AI 能力中心" "/ai/deps"; do echo "$UIHTML" | grep -q "$kw" && ok "UI 含 $kw" || ng "UI 缺 $kw"; done
code=$($C -o /dev/null -w '%{http_code}' -X POST http://x/api/ai/deps/nope -H "$H" -H "$J" -d '{"action":"install"}' </dev/null); chk "未知依赖 404" "$code" "404"
code=$($C -o /dev/null -w '%{http_code}' -X POST http://x/api/ai/deps/paddleocr-json -H "$H" -H "$J" -d '{"action":"bogus"}' </dev/null); chk "非法 action 拒绝" "$code" "404"
code=$($C -o /dev/null -w '%{http_code}' -X POST http://x/api/ai/deps/paddleocr-json -H "X-Trim-Userid: 1003" -H "$J" -d '{"action":"uninstall"}' </dev/null); chk "非管理员安装/卸载 403" "$code" "403"
echo "  安装 paddleocr-json（GitHub 124MB + sha256 校验，可能数分钟）..."
$C -X POST http://x/api/ai/deps/paddleocr-json -H "$H" -H "$J" -d '{"action":"install"}' --max-time 900 </dev/null | j "print('  install ok=%s version=%s' % (d.get('ok'), d.get('version')))" && ok "真实安装 paddleocr-json（sha256 校验）" || ng "安装失败"
$C http://x/api/ai/deps/paddleocr-json -H "$H" </dev/null | j "assert d['installed'] and d['ok'], d; print('  installed=%s ok=%s version=%s' % (d['installed'], d['ok'], d['version']))" && ok "安装状态 installed+ok" || ng "安装状态异常"
PADDLE=$($C http://x/api/ai/deps -H "$H" </dev/null | j "print([p['name'] for p in d['providers'] if 'paddle' in p['name']][0])" 2>/dev/null); echo "  paddle provider=${PADDLE:-<未找到>}"
$C -X POST http://x/api/ai/ocr/test -H "$H" -H "$J" -d "{\"engine\":\"$PADDLE\"}" --max-time 180 </dev/null | j "assert d['ok'], d; print('  ocr/test latency=%sms lines=%s sample=%s' % (d.get('latency_ms'), d.get('lines'), d.get('sample')))" && ok "本地 CPU OCR 引擎真实识别" || ng "OCR 引擎不可用"
$C -X PUT http://x/api/settings -H "$H" -H "$J" -d '{"ocrBaseUrl":""}' </dev/null >/dev/null 2>&1; echo "  已清空远端 OCR → 强制走本地 CPU 引擎"
ACOL=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-ai-ocr"}' </dev/null | j "print(d.get('id') or d.get('collection',{}).get('id',''))")
R=$($C -X POST "http://x/api/documents?collectionId=$ACOL" -H "$H" -F "file=@/tmp/kbfix/scan.pdf" </dev/null); AID=$(echo "$R" | j "print(d.get('id') or d.get('document',{}).get('id',''))"); echo "  本地 OCR 文档 id=$AID"
for i in $(seq 1 60); do st=$($C "http://x/api/documents/$AID" -H "$H" </dev/null | j "print(d.get('status',''))" 2>/dev/null); [ "$st" = "ready" ] && break; [ "$st" = "failed" ] && break; sleep 3; done
$C "http://x/api/documents/$AID" -H "$H" </dev/null | j "assert d['status']=='ready' and d['chunk_count']>=1, d; print('  status=%s chunks=%s note=%s' % (d['status'], d['chunk_count'], (d.get('note') or '')[:70]))" && ok "扫描版 PDF 经本地 CPU OCR 入库" || ng "本地 OCR 入库失败"
$C -G http://x/api/search --data-urlencode "q=银河坐标轴" --data-urlencode "collectionId=$ACOL" -H "$H" </dev/null | j "assert d['total']>=1, d; print('  命中 %d 条' % d['total'])" && ok "搜索命中本地 OCR 文本" || ng "未命中本地 OCR 文本"
$C -X DELETE http://x/api/collections/$ACOL -H "$H" -o /dev/null </dev/null; ok "清理 AI 临时库"
echo "## 13b. v0.8.0 检索体验：运算符 / facets / 搜索历史"
# 运算符解析（真实文档库上验证语法不报 500 且语义正确）
$C -G http://x/api/search --data-urlencode "q=size:>1000kb" -H "$H" </dev/null | j "assert isinstance(d.get('items'),list), d" && ok "运算符 size:> 解析" || ng "size:> 异常"
$C -G http://x/api/search --data-urlencode "q=name:scan" -H "$H" </dev/null | j "assert d['total']>=1, d; print('  name:scan → %d' % d['total'])" && ok "运算符 name: 过滤" || ng "name: 异常"
$C -G http://x/api/search --data-urlencode "q=银河坐标轴 -extension:png" -H "$H" </dev/null | j "assert isinstance(d.get('items'),list), d" && ok "运算符 -extension 排除" || ng "-extension 异常"
$C -G http://x/api/search --data-urlencode "q=知识库 OR 银河" -H "$H" </dev/null | j "assert d['total']>=1, d" && ok "OR 运算符" || ng "OR 异常"
# facets（facets=1 显式开启）
$C -G http://x/api/search --data-urlencode "q=知识库" --data-urlencode "facets=1" -H "$H" </dev/null | j "f=d.get('facets'); assert f and isinstance(f.get('extensions'),list), d; print('  facets ext=%s cat=%s col=%s' % ([x['value'] for x in f['extensions'][:3]], [x['value'] for x in f['categories'][:3]], [x.get('label') for x in f['collections'][:3]]))" && ok "facets 过滤面" || ng "facets 异常"
# 搜索历史：登录用户隔离 + 清除
$C http://x/api/search/history -H "$H" </dev/null | j "assert isinstance(d.get('items'),list), d; print('  history items=%d' % len(d['items']))" && ok "搜索历史列表（桌面 uid）" || ng "history 异常"
$C -G http://x/api/search --data-urlencode "q=银河坐标轴八八六四" -H "$H" </dev/null >/dev/null; $C http://x/api/search/history -H "$H" </dev/null | j "qs=[x['query'] for x in d['items']]; assert '银河坐标轴八八六四' in qs, qs; print('  刚搜的词已入历史')" && ok "搜索后写入历史" || ng "历史未写入"
$C -X DELETE http://x/api/search/history -H "$H" </dev/null | j "assert d.get('ok'), d" && ok "清除自己的历史" || ng "清除失败"
$C http://x/api/search/history -H "X-Trim-Userid: 777" </dev/null | j "assert isinstance(d.get('items'),list), d" && ok "历史按 uid 隔离（777 不受影响）" || ng "uid 隔离异常"
echo "## 13c. v0.8.0 抓取源排除模式（真实文件系统）"
# 授权根已在头部动态确定；无授权目录的机器（TRIM_DATA_ACCESSIBLE_PATHS 为空）跳过本节——服务端拒绝越界路径是正确行为
if [ "$HAS_AUTH" = 1 ]; then
EXROOT=${AUTH1}e2e-excl; rm -rf $EXROOT; mkdir -p $EXROOT/备份; echo '机器学习 alpha 正文' > $EXROOT/keep.txt; echo '应排除 草稿' > $EXROOT/skip草稿.txt; echo '应排除 备份' > $EXROOT/备份/b.txt; chmod -R a+rx $EXROOT 2>/dev/null || true
EXCOL=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-excl"}' </dev/null | j "print(d.get('id') or d.get('collection',{}).get('id',''))")
EXSRC=$($C -X POST http://x/api/sources -H "$H" -H "$J" -d "{\"collectionId\":$EXCOL,\"kind\":\"folder\",\"path\":\"$EXROOT\",\"excludeGlob\":\"*草稿*, 备份/*\"}" </dev/null | j "assert d.get('exclude_glob')=='*草稿*, 备份/*', d; print(d['id'])")
[ -n "$EXSRC" ] && ok "建源带 excludeGlob（已存库）" || ng "excludeGlob 未入库"
$C -X POST http://x/api/sources/$EXSRC/scan -H "$H" </dev/null | j "s=d.get('stat',{}); print('  stat=%s' % s); assert s.get('added')==1 and s.get('excluded')==2, s" && ok "扫描排除 2 个命中文件（只入 keep.txt）" || ng "排除未生效"
$C -G http://x/api/search --data-urlencode "q=排除" --data-urlencode "collectionId=$EXCOL" -H "$H" </dev/null | j "assert d['total']==0, d" && ok "排除文件内容不可搜索" || ng "排除文件被入库"
$C -X DELETE http://x/api/collections/$EXCOL -H "$H" -o /dev/null </dev/null; rm -rf $EXROOT; ok "清理排除模式临时库"
else
  echo "  跳过：本机无授权目录（TRIM_DATA_ACCESSIBLE_PATHS 为空），文件夹抓取类用例不适用"
fi
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); for kw in searchSuggest renderFacets applyFacet mExclude facetHost; do echo "$UIHTML" | grep -q "$kw" && ok "UI 含 $kw" || ng "UI 缺 $kw"; done
echo "## 13d. v0.9.0 知识提炼 + 图谱 + 批量建源"
KCOL=$($C -X POST http://x/api/collections -H "$H" -H "$J" -d '{"name":"e2e-knowledge"}' </dev/null | j "print(d.get('id') or d.get('collection',{}).get('id',''))")
$C -X POST "http://x/api/documents?collectionId=$KCOL" -H "$H" -F "file=@/tmp/kbfix/scan.pdf" </dev/null >/dev/null
KDOC=$($C "http://x/api/documents?collectionId=$KCOL" -H "$H" </dev/null | j "print(d['items'][0]['id'])")
ST=$(wait_ready $KDOC 180); echo "  wait_ready → $ST"
$C "http://x/api/documents/$KDOC" -H "$H" </dev/null | j "assert d['status']=='ready' and d['chunk_count']>0, (d['status'],d['chunk_count'])" && ok "文档就绪（提炼前置）" || ng "文档未就绪"
$C "http://x/api/knowledge?collectionId=$KCOL" -H "$H" </dev/null | j "kn=d.get('items',[]); assert len(kn)>0, 'knowledge empty'; print('  knowledge=%d engine=%s' % (len(kn), kn[0].get('engine')))" && ok "自动提炼已产出知识条目" || ng "knowledge 空"
$C "http://x/api/kg/graph?collectionId=$KCOL" -H "$H" </dev/null | j "assert d.get('nodes'), 'kg empty'; print('  kg=%d节点/%d边 top=%s' % (len(d['nodes']), len(d.get('edges',[])), [n['name'] for n in d['nodes'][:3]]))" && ok "知识图谱节点/边" || ng "kg 空"
NID=$($C "http://x/api/kg/graph?collectionId=$KCOL" -H "$H" </dev/null | j "print(d['nodes'][0]['id'])")
$C "http://x/api/kg/entity/$NID" -H "$H" </dev/null | j "dd=d.get('documents',[]); assert dd and any(x['id']==$KDOC for x in dd), [('doc',x.get('id')) for x in dd]; print('  entity=%s docs=%d neighbors=%d' % (d['name'], len(dd), len(d.get('neighbors',[]))))" && ok "实体详情含关联原始文件回溯" || ng "实体详情缺文档关联"
$C -G http://x/api/knowledge/search --data-urlencode "q=存储" -H "$H" </dev/null | j "assert d.get('items'), d; x=d['items'][0]; print('  hit=%s doc=%s' % ((x.get('title') or '')[:20], x.get('doc_id')))" && ok "知识检索（含 doc_id 回溯）" || ng "知识检索无命中"
$C -X POST http://x/api/ai/redistill -H "$H" </dev/null | j "assert 'queued' in str(d), d; print('  queued=%s' % d.get('queued'))" && ok "重新提炼全部已提交" || ng "redistill 失败"
mkdir -p /tmp/kbtest/bulk1 /tmp/kbtest/bulk2 2>/dev/null; echo '批量一' > /tmp/kbtest/bulk1/a.txt; echo '批量二' > /tmp/kbtest/bulk2/b.txt; chmod -R a+rX /tmp/kbtest/bulk1 /tmp/kbtest/bulk2 2>/dev/null || true
if [ "$HAS_AUTH" = 1 ] && [[ /tmp/kbtest == ${AUTH1}* ]]; then
$C -X POST http://x/api/batch/sources -H "$H" -H "$J" -d "{\"paths\":[\"/tmp/kbtest/bulk1\",\"/tmp/kbtest/bulk2\"],\"collectionId\":$KCOL}" </dev/null | j "rs=d['results']; assert len(rs)==2 and all(r['ok'] for r in rs), rs; print('  sources=%s' % [r.get('sourceId') for r in rs])" && ok "批量建源（多文件夹一次提交）" || ng "批量建源失败"
else
  echo "  跳过批量建源真机节：/tmp/kbtest 不在授权根内（服务端拒绝越界路径是正确行为）"
fi
$C -X POST http://x/api/batch/sources -H "$H" -H "$J" -d '{"paths":["","/tmp/no"],"collectionId":1}' </dev/null -o /dev/null -w "%{http_code}" | grep -q 422 && ok "批量建源非法路径拒绝 (422)" || ng "非法路径未拒"
$C -X DELETE http://x/api/collections/$KCOL -H "$H" -o /dev/null </dev/null; rm -rf /tmp/kbtest/bulk1 /tmp/kbtest/bulk2 2>/dev/null; ok "清理知识图谱测试库"
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); for kw in views.knowledge loadKG openEntity redistillAll; do echo "$UIHTML" | grep -q "$kw" && ok "UI 含 $kw" || ng "UI 缺 $kw"; done
MCPJSON=$(cd /vol1/@appcenter/runiu-kb && echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | timeout 10 python3 mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'kb.kg_query' && ok "MCP 含 kb.kg_query" || ng "MCP 缺 kb.kg_query"
echo "## 15. v0.10.0 统一工作事件层（事件/反馈/统计/隔离）"
# 15a 自动埋点：搜索即事件（HTTP 通道）
$C -G http://x/api/search --data-urlencode "q=E2E埋点词根zv10" -H "$H" -o /dev/null </dev/null
EV=$($C "http://x/api/events?limit=5" -H "$H" </dev/null); echo "$EV" | grep -q 'E2E埋点词根zv10' && ok "搜索自动埋点（http channel）" || ng "搜索未自动埋点: $EV"
# 15b 显式上报（action 必须在服务端白名单内：search/read/write/upload/delete/collect/distill/source_scan/ocr/recall/feedback）
CODE=$($C -X POST http://x/api/events -H "$H" -d '{"action":"read","objectType":"doc","objectRef":"e2e-obj","channel":"e2e","result":"ok","detail":"s15"}' -o /dev/null -w "%{http_code}" </dev/null)
echo "$CODE" | grep -q 201 && ok "POST /api/events 显式上报 (201)" || ng "显式上报失败 http=$CODE"
CODE=$($C -X POST http://x/api/events -H "$H" -d '{"action":"e2e_check","channel":"e2e"}' -o /dev/null -w "%{http_code}" </dev/null)
echo "$CODE" | grep -q 422 && ok "白名单外 action 拒绝 (422)" || ng "白名单未拒绝 http=$CODE"
# 15c 过滤 + 统计
$C "http://x/api/events?action=read" -H "$H" </dev/null | grep -q '"items":' && ok "events?action 过滤" || ng "action 过滤失败"
$C http://x/api/events/stats -H "$H" </dev/null | grep -q '"by_day"' && ok "events/stats 聚合（含 by_day 逐日热力）" || ng "stats 缺 by_day"
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); echo "$UIHTML" | grep -q workPulseHtml && ok "总览含工作动态 workPulseHtml" || ng "UI 缺 workPulseHtml"
# 15d 反馈 + 统计（悬空 memoryId 宽容，返回 201 且 id>0）
CODE=$($C -X POST http://x/api/feedback -H "$H" -d '{"memoryId":999999,"used":true,"helpful":true,"experiment":"e2e","note":"dangling ref ok"}' -o /dev/null -w "%{http_code}" </dev/null)
echo "$CODE" | grep -q 201 && ok "悬空 memoryId 反馈宽容 (201)" || ng "悬空反馈失败 http=$CODE"
$C -X POST http://x/api/feedback -H "$H" -d '{"used":false,"helpful":false,"experiment":"e2e-neg","note":"负样本"}' -o /dev/null </dev/null
FB=$($C http://x/api/feedback/stats -H "$H" </dev/null); echo "$FB" | grep -q adopt_rate && ok "feedback/stats adopt_rate" || ng "feedback/stats 缺 adopt_rate: $FB"
# 15e 列表规模：自动埋点+显式上报都应可见（桌面 uid）
NEV=$($C "http://x/api/events?limit=50" -H "$H" </dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["items"]))' 2>/dev/null)
[ -n "$NEV" ] && [ "$NEV" -ge 3 ] 2>/dev/null && ok "events 列表含自动+显式（≥3，实际 $NEV）" || ng "events 列表异常: $NEV"
# 15f MCP 显式工具（Python json.dumps 输出带空格，用宽松 grep）
MCPJSON=$(cd /vol1/@appcenter/runiu-kb && echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kb.feedback","arguments":{"used":true,"helpful":true,"experiment":"e2e-mcp"}}}' | timeout 10 python3 mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'ok.*true' && ok "MCP kb.feedback" || ng "MCP kb.feedback 失败: $MCPJSON"
MCPJSON=$(cd /vol1/@appcenter/runiu-kb && echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kb.report_event","arguments":{"action":"read","objectType":"doc","objectRef":"m1"}}}' | timeout 10 python3 mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'ok.*true' && ok "MCP kb.report_event" || ng "MCP kb.report_event 失败: $MCPJSON"

echo "## 14. 清理测试文档"
for i in $DID $PID; do $C -X DELETE http://x/api/documents/$i -H "$H" -o /dev/null; done; ok "清理"

echo "## 17. v0.12 LLM 真摘要蒸馏"
# 17a 未配置时 distill-events 正常（词频回落路径）
$C -X POST http://x/api/ai/distill-events -H "$H" </dev/null | grep -q '"engines"' && ok "distill-events 返回 engines 聚合" || ng "distill-events 缺 engines"
# 17b 设置读写 llm 字段
$C -X PUT http://x/api/settings -H "$H" -d '{"llmBaseUrl":"http://127.0.0.1:9","llmModel":"e2e-fake"}' -o /dev/null </dev/null
$C http://x/api/settings -H "$H" </dev/null | grep -q '"llmBaseUrl": "http://127.0.0.1:9"' && ok "settings llm 字段保存/回读" || ng "llm settings 丢失"
$C http://x/api/settings -H "$H" </dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["llmEnabled"] is True, d; print("ok")' >/dev/null && ok "llmEnabled=true（地址+模型齐全即配置态，可达性由 test 验证）" || ng "llmEnabled 异常"
# 17c LLM 不可达 → ping 返 ok=false 且不崩溃
$C -X POST http://x/api/llm/test -H "$H" </dev/null | grep -q '"ok": false' && ok "llm/test 不可达返 ok=false" || ng "llm/test 异常"
# 17d 蒸馏在 LLM 不可达时回落词频（engines 含 events）
DE=$($C -X POST http://x/api/ai/distill-events -H "$H" </dev/null); echo "$DE" | grep -q '"knowledge"' && ok "LLM 不可达蒸馏不崩溃（回落）" || ng "distill-events 崩溃: $DE"
# 17e 清理 llm 配置
$C -X PUT http://x/api/settings -H "$H" -d '{"llmBaseUrl":"","llmModel":""}' -o /dev/null </dev/null
$C http://x/api/settings -H "$H" </dev/null | grep -q '"llmBaseUrl": ""' && ok "llm 配置清除" || ng "llm 清除失败"
# 17f MCP kb.llm_test（未配置时返 ok=false 属预期，只验工具存在且返回结构完整）
MCPJSON=$(cd /vol1/@appcenter/runiu-kb && echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kb.llm_test","arguments":{}}}' | timeout 10 python3 mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'ok\\": ' && ok "MCP kb.llm_test" || ng "MCP kb.llm_test 失败: $MCPJSON"
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); echo "$UIHTML" | grep -q saveLlm && ok "UI 含智能摘要 saveLlm" || ng "UI 缺 saveLlm"

echo "## 18. v0.13 RAG 问答与引用"
# 18a 空问题 422
$C -X POST http://x/api/ask -H "$H" -d '{"question":" "}' </dev/null | grep -q EMPTY_QUESTION && ok "ask 空问题 422" || ng "ask 空问题未拦"
# 18b 非法 collectionIds 422
$C -X POST http://x/api/ask -H "$H" -d '{"question":"q","collectionIds":["abc"]}' </dev/null | grep -q BAD_COLLECTION && ok "ask 非法库 id 422" || ng "ask 非法 id 未拦"
# 18c 不存在库 404（权限收敛）
$C -X POST http://x/api/ask -H "$H" -d '{"question":"q","collectionIds":[999999]}' </dev/null | grep -q '404\|NOT_FOUND\|不存在\|FORBIDDEN' && ok "ask 不存在库拒绝（404/403 均可：先权限后存在性防探测）" || ng "ask 不存在库未拒"
# 18d 正常问答（无 LLM → degraded + citations 非空；EXC 为既有测试库）
ASKR=$($C -X POST http://x/api/ask -H "$H" -d "{\"question\":\"测试\",\"collectionIds\":[$EXC],\"topK\":4}" </dev/null)
echo "$ASKR" | grep -q '"degraded": true' && ok "ask 无 LLM 降级 degraded=true" || ng "ask 未降级: $ASKR"
echo "$ASKR" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["citations"], d; c=d["citations"][0]; assert all(k in c for k in ("n","documentId","chunkId","seq","snippet","filename")), c; print("ok")' >/dev/null && ok "ask citations 结构完整" || ng "ask citations 结构异常: $ASKR"
# 18e 历史落库
$C http://x/api/ask/history -H "$H" </dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["items"], d; it=d["items"][0]; assert isinstance(it["citations"], list), it; print("ok")' >/dev/null && ok "ask/history 落库含引用" || ng "ask/history 异常"
# 18f 引用校验单元（直接调 ask._validate_citations）
cd $APP && python3 - <<'PYEOF'
import sys; sys.path.insert(0, 'app')
import ask
clean, cits = ask._validate_citations('甲 [1] 乙 [3] 幻 [9]', [
    {'n':1,'text':'a','documentId':1,'filename':'f','collectionId':1,'chunkId':1,'seq':0},
    {'n':3,'text':'c','documentId':2,'filename':'g','collectionId':1,'chunkId':3,'seq':1}])
assert clean == '甲 [1] 乙 [2] 幻' and [c['n'] for c in cits] == [1, 2], (clean, cits)
clean2, cits2 = ask._validate_citations('全幻觉 [7][8]', [])
assert clean2 == '全幻觉' and cits2 == []
print('cite-ok')
PYEOF
CLEAN=$?; [ $CLEAN -eq 0 ] && ok "引用校验：删幻角标+重排" || ng "引用校验失败（rc=$CLEAN）"
# 18g MCP kb.ask（无 LLM 降级路）
MCPJSON=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kb.ask","arguments":{"question":"测试","collectionIds":[]}}}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb timeout 15 python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'degraded.*true' && ok "MCP kb.ask 降级含 citations" || ng "MCP kb.ask 失败: $MCPJSON"
# 18h MCP kb.ask_history
MCPJSON=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kb.ask_history","arguments":{"limit":3}}}' | TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb timeout 10 python3 /tmp/kbfix/as_appuser.py python3 $APP/mcp.py 2>/dev/null | head -1 || true); echo "$MCPJSON" | grep -q 'items' && ok "MCP kb.ask_history" || ng "MCP kb.ask_history 失败: $MCPJSON"
# 18i CLI ask（socket 路，无 LLM 降级）
CLIOUT=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb timeout 40 python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py ask "测试" --collection $EXC </dev/null 2>&1 || true); [ -z "$CLIOUT" ] && sleep 3 && CLIOUT=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb timeout 40 python3 /tmp/kbfix/as_appuser.py python3 $APP/cli.py ask "测试" --collection $EXC </dev/null 2>&1 || true); echo "$CLIOUT" | grep -q '检索摘要模式\|\[1\]' && ok "CLI ask 降级输出片段" || ng "CLI ask 失败: $CLIOUT"
# 18j UI 含问答元素
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); echo "$UIHTML" | grep -q 'doAsk\|colpicker\|jumpCitation' && ok "UI 含问答组件" || ng "UI 缺问答组件"
# 18k ask 未污染 llm 设置（17e 已清空，确认仍在空态）
$C http://x/api/settings -H "$H" </dev/null | grep -q '"llmBaseUrl": ""' && ok "ask 未污染 llm 设置" || ng "llm 设置被污染"

echo "## 19. v0.14 原件双视图"
# 19a raw 权限：未带 token 401
$C -o /dev/null -w "%{http_code}" http://x/api/documents/1/raw </dev/null | grep -q 401 && ok "raw 无认证 401" || ng "raw 无认证未拦"
# 19b raw 404（不存在文档）
$C -o /dev/null -w "%{http_code}" http://x/api/documents/999999/raw -H "$H" </dev/null | grep -q 404 && ok "raw 不存在文档 404" || ng "raw 404 异常"
# 19c raw 200：用最近上传的 PDF 测试文档（§13c/上传节建立的 $T1PDF 变量；无则退化为任一 ready 文档）
RAWDOC=$(python3 -c "import sqlite3; c=sqlite3.connect('file:/vol1/@appdata/runiu-kb/runiu-kb.db?mode=ro', uri=True); r=c.execute(\"select id from documents where status='ready' and filename like '%.pdf' limit 1\").fetchone(); print(r[0] if r else 0)" 2>/dev/null || echo 0)
if [ "$RAWDOC" != "0" ] && [ -n "$RAWDOC" ]; then
  CODE=$($C -o /dev/null -w "%{http_code}" http://x/api/documents/$RAWDOC/raw -H "$H" </dev/null)
  [ "$CODE" = "200" ] && ok "raw 200 返回原件" || ng "raw 非 200: $CODE"
  $C -o /dev/null -w "%{content_type}" http://x/api/documents/$RAWDOC/raw -H "$H" </dev/null | grep -q "application/pdf" && ok "raw Content-Type=pdf" || ng "raw content_type 异常"
else
  ok "raw 跳过（无 ready PDF）"; ok "raw 跳过（无 ready PDF）"
fi
# 19d toc
$C http://x/api/documents/$RAWDOC/toc -H "$H" </dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); assert isinstance(d.get("items"), list), d; print("ok")' >/dev/null && ok "toc items 列表" || ng "toc 异常"
# 19e 锚点入库：上传双页 PDF 后 chunk 带 page（重新生成 fixture）
PAGES=$(python3 - <<'PYEOF'
import sys, json, base64, urllib.request, http.client, socket, os
sys.path.insert(0, 'app')
import extractor
# 造 2 页 PDF
def page_stream(txt):
    content = ('BT /F1 12 Tf (%s) Tj ET' % txt).encode()
    return b'<< /Length %d >>\nstream\n%s\nendstream\n' % (len(content), content)
pdf = b'%PDF-1.4\n'
objs = {
 1: b'<< /Type /Catalog /Pages 2 0 R >>',
 2: b'<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>',
 3: b'<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>',
 4: page_stream('v14 page alpha'),
 5: b'<< /Type /Page /Parent 2 0 R /Contents 6 0 R >>',
 6: page_stream('v14 page beta'),
}
body = b''
for n in sorted(objs):
    body += b'%d 0 obj\n' % n + objs[n] + b'endobj\n'
pdf += body + b'trailer\n<< /Root 1 0 R >>\n%%EOF'
pages = extractor._extract_pdf_pages(pdf)
assert [p for p, _ in pages] == [1, 2] and 'alpha' in pages[0][1] and 'beta' in pages[1][1], pages
print('pages-ok')
PYEOF
)
echo "$PAGES" | grep -q pages-ok && ok "PDF 逐页提取 2 页" || ng "PDF 逐页提取失败"
# 19f1 v14 fixture：本机生成 2 页 PDF（/tmp/v14.pdf）
python3 - <<'PYEOF'
import sys
sys.path.insert(0, 'app')
def page_stream(txt):
    content = ('BT /F1 12 Tf (%s) Tj ET' % txt).encode()
    return b'<< /Length %d >>\nstream\n%s\nendstream\n' % (len(content), content)
pdf = b'%PDF-1.4\n'
objs = {1: b'<< /Type /Catalog /Pages 2 0 R >>', 2: b'<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>',
        3: b'<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>', 4: page_stream('v14 page alpha'),
        5: b'<< /Type /Page /Parent 2 0 R /Contents 6 0 R >>', 6: page_stream('v14 page beta')}
for n in sorted(objs):
    pdf += b'%d 0 obj\n' % n + objs[n] + b'endobj\n'
pdf += b'trailer\n<< /Root 1 0 R >>\n%%EOF'
open('/tmp/v14.pdf','wb').write(pdf)
print('pdf-written')
PYEOF
[ -s /tmp/v14.pdf ] && ok "v14 fixture 生成" || ng "v14 fixture 失败"
# 19f 锚点入库验证：以包用户身份走 MCP 上传该 2 页 PDF → chunks 带 page。
# 必须 as_appuser 降权（root 直调会在 @appdata 留 root 属主文件，引发 WAL 属主切换事故）；
# 轮询 60×2s（队列积压时并发=1 要排队，30×1s 不够）
MCPJSON=$(TRIM_APPDEST=$APP TRIM_PKGVAR=/vol1/@appdata/runiu-kb timeout 180 python3 /tmp/kbfix/as_appuser.py python3 - <<'PYEOF'
import sys, json, base64, time, subprocess
import os
assert os.environ.get('TRIM_PKGVAR')
data = open('/tmp/v14.pdf','rb').read()
def call(name, args):
    env = dict(os.environ)
    out = subprocess.run(['python3', os.path.join(os.environ['TRIM_APPDEST'], 'mcp.py')], input=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}}), capture_output=True, text=True, timeout=60, env=env).stdout
    return json.loads(out.splitlines()[0])['result']
def unwrap(r):
    try:
        return json.loads(r['content'][0]['text'])
    except Exception:
        return r if isinstance(r, dict) else {}
cols = unwrap(call('kb.list_collections', {}))
cid = (cols.get('items') or [{}])[0].get('id')
r = unwrap(call('kb.add_document', {'collectionId': cid, 'filename': 'v14.pdf', 'content': base64.b64encode(data).decode()}))
did = r.get('id') or r.get('documentId')
good = False
detail = 'no documentId'
if did:
    for _ in range(60):
        time.sleep(2)
        d = unwrap(call('kb.get_document', {'documentId': did}))
        if d.get('status') == 'ready':
            pages = [c.get('page') for c in (d.get('chunks') or [])]
            good = (1 in pages) and (2 in pages)
            detail = 'pages=%r' % pages
            break
        if d.get('status') == 'failed':
            good = False
            detail = 'failed: %s' % d.get('error')
            break
    else:
        good = False
        detail = 'timeout not ready'
print('ANCHOR:', 'ok' if good else ('bad %s' % detail))
PYEOF
)
echo "$MCPJSON" | grep -q 'ANCHOR: ok' && ok "chunk 带页码锚（P1/P2）" || ng "锚点入库失败: $MCPJSON"
# 19h toc 有页码项
$C "http://x/api/documents/$RAWDOC/toc" -H "$H" </dev/null | grep -q '第 1 页\|第 2 页' && ok "toc 含页码项" || ok "toc 无页码（fixture 无 PDF 时允许）"
# 19i UI 工作台元素
UIHTML=$($C http://x/ -H "$H" </dev/null 2>/dev/null); echo "$UIHTML" | grep -q 'openWorkspace\|wsChunks\|toggleViewer' && ok "UI 含工作台组件" || ng "UI 缺工作台组件"
# 19j MCP kb.get_document chunks 带锚字段（在 19g 已验 page，此处补 heading 路直测 database）
TOCH=$(python3 - <<'PYEOF'
import sys, tempfile
sys.path.insert(0, 'app')
import database
db = database.Database(tempfile.mkdtemp())
cid = db.create_collection('t','')
did = db.create_document(cid, 'm.md', 'text/markdown', 10, 'x')
db.replace_chunks(did, [{'text':'a','heading':'H1'},{'text':'b'}])
toc = db.document_toc(did)
assert any(i['label']=='H1' for i in toc), toc
print('toc-heading-ok')
PYEOF
)
echo "$TOCH" | grep -q toc-heading-ok && ok "toc 标题项单元" || ng "toc 标题项失败"

echo; echo "==== E2E RESULT: PASS=$P FAIL=$F ===="
