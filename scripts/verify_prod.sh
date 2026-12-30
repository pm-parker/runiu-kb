#!/bin/bash
# 正式机验证（在 fnos-heiyu 上以 root 执行）：health 版本 + render() 存在 + 非 root
sleep 5
S=/vol1/@appcenter/runiu-kb/app.sock
curl -s -m 10 --unix-socket $S http://x/api/health | python3 -c 'import sys,json; d=json.load(sys.stdin); print("health", d["status"], "v"+d["version"], "fts5", d["sqlite"]["fts5"])'
echo "render() 定义数: $(curl -s -m 10 --unix-socket $S http://x/ | grep -c 'async function render')"
echo "views 数: $(curl -s -m 10 --unix-socket $S http://x/ | grep -cE '^views\.[[:alnum:]_]+ = async')"
PU=$(ps -o user= -p "$(cat /vol1/@appdata/runiu-kb/runiu-kb.pid 2>/dev/null)" 2>/dev/null | tr -d " "); [ "$PU" = "runiu-kb" ] && echo "非 root ✓ ($PU)" || echo "✗ 进程异常 (user=$PU)"
ss -tlnp 2>/dev/null | grep -q runiu-kb && echo "✗ 有 TCP 监听" || echo "零 TCP 端口 ✓"
