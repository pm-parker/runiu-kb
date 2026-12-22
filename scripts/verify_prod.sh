#!/bin/bash
# 正式机验证（在 fnos-heiyu 上以 root 执行）：health 版本 + render() 存在 + 非 root
sleep 5
S=/vol1/@appcenter/runiu-kb/app.sock
curl -s --unix-socket $S http://x/api/health | python3 -c 'import sys,json; d=json.load(sys.stdin); print("health", d["status"], "v"+d["version"], "fts5", d["sqlite"]["fts5"])'
echo "render() 定义数: $(curl -s --unix-socket $S http://x/ | grep -c 'async function render')"
echo "views 数: $(curl -s --unix-socket $S http://x/ | grep -c '^views\.\w* = async')"
pgrep -u runiu-kb -f runiu-kb/server.py >/dev/null && echo "非 root ✓" || echo "✗ 进程异常"
ss -tlnp 2>/dev/null | grep -q runiu-kb && echo "✗ 有 TCP 监听" || echo "零 TCP 端口 ✓"
