#!/usr/bin/env bash
# 一键跑真机 E2E：上传 e2e_testbox.sh + 辅助文件到测试机 → root 执行 → 过滤输出只看结果行。
# 用法: bash scripts/run_e2e.sh [fnos-testbox|fnos-heiyu]   （密码自动从 ~/.config/fnos/<name>.passwd 读）
#
# 背景：e2e_testbox.sh 本身是在测试机上以 root 执行的脚本，不含上传步骤；手动 scp 容易忘，
# 导致跑的是旧版脚本（v0.5.0 时 §12d 因此没执行却报 88/88 PASS）。
set -u
TGT="${1:-fnos-testbox}"
PWFILE="$HOME/.config/fnos/testbox.passwd"
[ "$TGT" = fnos-testbox ] || PWFILE="$HOME/.config/fnos/admin.passwd"
[ -f "$PWFILE" ] || { echo "缺密码文件 $PWFILE" >&2; exit 2; }
PW=$(tr -d '\r\n' < "$PWFILE")
ROOT=$(cd "$(dirname "$0")/.." && pwd)

# 素材：真实文字扫描版 PDF/PNG（PIL 渲染，本地 scripts/make_fixtures.py 生成）。本地缺且测试机上已有则保留测试机副本
mkdir -p "$ROOT/scripts/fixtures"
HAVE_LOCAL=1; for f in scan.pdf scan.png; do [ -s "$ROOT/scripts/fixtures/$f" ] || HAVE_LOCAL=0; done
if [ "$HAVE_LOCAL" = 1 ]; then
  ssh "$TGT" "rm -rf /tmp/kbfix && mkdir -p /tmp/kbfix" </dev/null
  scp -q "$ROOT/scripts/fixtures/scan.pdf" "$ROOT/scripts/fixtures/scan.png" "$TGT:/tmp/kbfix/" </dev/null
else
  # 不删 /tmp/kbfix，保留测试机上已有的素材
  ssh "$TGT" "mkdir -p /tmp/kbfix; [ -s /tmp/kbfix/scan.pdf ] && [ -s /tmp/kbfix/scan.png ] || echo '缺素材：请从 scripts/make_fixtures.py 生成后 scp 到 $TGT:/tmp/kbfix/'" </dev/null
fi
scp -q "$ROOT/scripts/e2e_testbox.sh" "$ROOT/scripts/as_appuser.py" "$ROOT/scripts/check_ui.py" "$TGT:/tmp/kbfix/" </dev/null
# 版本指纹：把本地脚本的 sha 写进去，执行时打印，防止再跑旧版
SHAL=$(sha1sum "$ROOT/scripts/e2e_testbox.sh" | cut -c1-8)
echo "== 上传完成 e2e_testbox.sh sha1=$SHAL → $TGT:/tmp/kbfix/"
ssh "$TGT" "sudo -S -p '' bash -c 'echo \"  e2e script sha1=\$(sha1sum /tmp/kbfix/e2e_testbox.sh | cut -c1-8) (local $SHAL)\"; bash /tmp/kbfix/e2e_testbox.sh'" <<<"$PW" 2>&1 \
  | grep -vE '^  (ok|search|crawl|depth|rescan|preview|web|ext|2 unique|installed|depth2|socket|health|token|collections|overview|settings|ocr|上传|素材|u[23] |me:|root users|1002|uid|doc|queue|chunk|page)' \
  | grep -vE '^(PASS:|## )'
