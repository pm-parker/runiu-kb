#!/usr/bin/env bash
# 儒牛知识库：打包 → 传到 NAS → 走应用中心链路安装/升级 → 轮询到结束。
# 用法：scripts/deploy.sh              # 全流程（默认升级；首次安装走 install-fpk.py）
#       scripts/deploy.sh --build      # 只打包
#       scripts/deploy.sh --nosign     # 无签名调试包
#       scripts/deploy.sh --install    # 首次安装（应用未装过时）
# 前提：本机能 `ssh <目标别名>` 到 NAS；目标别名默认 fnos-testbox（FNOS_TARGET 切换）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FPK="$ROOT/fpk"
NAME=runiu-kb
VER="$(grep -oP '^version\s*=\s*"?\K[0-9.]+' "$FPK/manifest" || true)"
[ -n "$VER" ] || { echo "无法从 fpk/manifest 解析版本号" >&2; exit 1; }
OUT="$FPK/$NAME-$VER.fpk"
# 开发者证书（fnpack build 不带 --key/--cert 时会静默出无签名包，必须显式传）
CERT_DIR="${FNPACK_CERT_DIR:-$HOME/.config/fnpack/certificates}"
CERT_KEY="$CERT_DIR/developer.key"
CERT_CRT="$CERT_DIR/developer.crt"

require_cert() {
  [ -r "$CERT_KEY" ] && [ -r "$CERT_CRT" ] || {
    echo "开发者证书缺失：$CERT_KEY / $CERT_CRT（fnpack cert status 查看；上架级包必须签名）" >&2
    echo "调试可用：scripts/deploy.sh --nosign" >&2; exit 1; }
}

# 打包后自检：结构完整 + 签名 META-INF + app.tgz sha256 与 checksums 一致 + 无运行态垃圾
verify_signature() {
  python3 - "$1" <<'PY'
import hashlib, io, json, sys, tarfile
p = sys.argv[1]
ok = True
with tarfile.open(p) as t:
    names = {m.name for m in t.getmembers()}
    for need in ("manifest", "config/privilege", "config/resource", "ICON.PNG", "ICON_256.PNG",
                 "app.tgz", "cmd/main", "wizard", "META-INF/signature.json",
                 "META-INF/checksums.json", "META-INF/developer.crt"):
        if need not in names:
            print("缺文件:", need); ok = False
    if not ok:
        print("RELEASE PACKAGE: FAIL"); sys.exit(1)
    sig = json.loads(t.extractfile("META-INF/signature.json").read())
    sums = json.loads(t.extractfile("META-INF/checksums.json").read())
    app = t.extractfile("app.tgz").read()
    want = next(f["sha256"] for f in sums["files"] if f["path"] == "app.tgz")
    got = hashlib.sha256(app).hexdigest()
    print("签名算法:", sig["algorithm"], "证书指纹:", sig["certificate_sha256"][:16], "…")
    print("app.tgz sha256 校验:", "OK" if got == want else "MISMATCH")
    ok = ok and got == want
    inner = tarfile.open(fileobj=io.BytesIO(app))
    inames = [m.name for m in inner.getmembers()]
    junk = [x for x in inames if x.startswith(("app/", "var/", "appdata/")) or "__pycache__" in x or x.endswith((".sock", ".pid", ".pyc"))]
    print("app.tgz 条目:", len(inames), "运行态垃圾:", junk[:5] or "无")
    ok = ok and not junk
    for need in ("server.py", "ui/index.html", "ui/config", "VERSION"):
        if need not in inames:
            print("app.tgz 缺:", need); ok = False
print("RELEASE PACKAGE:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
PY
}

build() {
  cd "$FPK"
  bash -n cmd/main cmd/*_init cmd/*_callback
  python3 -m py_compile app/*.py
  # 版本号随包：server /api/health 读 app/VERSION（飞牛不把 manifest 装进应用目录）
  printf '%s\n' "$VER" > app/VERSION
  # 运行态垃圾绝不能进包：本地沙箱跑出来的库副本/日志/缓存会让包体积翻倍且泄状态
  # app.sock：本地沙箱留下的 unix socket，fnpack 复制目录时 open 报 "no such device or address" 直接打包失败
  rm -rf app/var app/appdata app/__pycache__ "$FPK"/*.fpk
  find app -xdev \( -name '*.sock' -o -name '*.pid' \) -delete
  mkdir -p wizard
  # UI 静态门禁：onclick/导航引用的函数必须已定义（v0.4.0 曾因 render() 被误删整页全黑，E2E 只 grep 字符串漏检）
  python3 "$ROOT/scripts/check_ui.py" app/ui/index.html || { echo "UI 静态检查失败" >&2; exit 1; }
  [ -f wizard/README ] || printf '# 本应用无安装向导（无需用户填写端口/路径）\n# fnpack 打包检查要求 wizard/ 目录存在，保留本文件占位。\n' > wizard/README
  chmod +x cmd/*
  if [ "${NOSIGN:-0}" = 1 ]; then
    fnpack build --nosign
  else
    require_cert
    fnpack build --key "$CERT_KEY" --cert "$CERT_CRT"
  fi
  mkdir -p "$ROOT/dist"
  if [ "${NOSIGN:-0}" != 1 ]; then
    verify_signature "$FPK/$NAME.fpk"
  fi
  rm -f "$OUT"; mv -f "$FPK/$NAME.fpk" "$OUT"
  cp -f "$OUT" "$ROOT/dist/$NAME-$VER.fpk"
  ls -la "$OUT"
}

case "${1:-}" in
  --build) build; exit 0 ;;
  --nosign) NOSIGN=1 build; exit 0 ;;
  --release) build; exit 0 ;;
esac

build
TGT="${FNOS_TARGET:-fnos-testbox}"
# 飞牛登录凭据：优先环境变量 FNOS_PASSWORD/FNOS_USER，否则按目标机用本地 600 权限凭据文件
FNOS_PW_FILE="$HOME/.config/fnos/admin.passwd"
FNOS_USER_DEFAULT="admin"
if [ -s "$HOME/.config/fnos/admin.user" ]; then
  FNOS_USER_DEFAULT="$(tr -d '\r\n' < "$HOME/.config/fnos/admin.user")"
fi
if [ "$TGT" = "fnos-testbox" ]; then
  FNOS_PW_FILE="$HOME/.config/fnos/testbox.passwd"
  FNOS_USER_DEFAULT="$(id -un)"
fi
if [ -z "${FNOS_PASSWORD:-}" ] && [ -s "$FNOS_PW_FILE" ]; then
  FNOS_PASSWORD="$(tr -d '\r\n' < "$FNOS_PW_FILE")"
fi
export FNOS_USER="${FNOS_USER:-$FNOS_USER_DEFAULT}"
: "${FNOS_PASSWORD:?需要环境变量 FNOS_PASSWORD（飞牛登录密码），或提供 $FNOS_PW_FILE}"
PC="ssh -o ConnectTimeout=8 -o BatchMode=yes $(awk -v h="$TGT" '$1=="Host"{c=($2==h)} c&&$1=="ProxyJump"{print $2; exit}' ~/.ssh/config) -W $(awk -v h="$TGT" '$1=="Host"{c=($2==h)} c&&$1=="HostName"{print $2; exit}' ~/.ssh/config):22"
scp -O -o BatchMode=yes -o ProxyCommand="$PC" "$OUT" "$TGT:~/$NAME-$VER.fpk" 2>/dev/null || scp -o BatchMode=yes -o ProxyCommand="$PC" "$OUT" "$TGT:~/$NAME-$VER.fpk"
scp -O -o BatchMode=yes -o ProxyCommand="$PC" "$ROOT/scripts/upgrade-fpk.py" "$ROOT/scripts/install-fpk.py" "$ROOT/scripts/fnos_rpc.py" "$TGT:~/rpc111/" 2>/dev/null || scp -o BatchMode=yes -o ProxyCommand="$PC" "$ROOT/scripts/upgrade-fpk.py" "$ROOT/scripts/install-fpk.py" "$ROOT/scripts/fnos_rpc.py" "$TGT:~/rpc111/"
# 已装过 → upgrade；未装过 → install。密码经 stdin 传入，不进命令行
INSTALLED="$(ssh -o BatchMode=yes "$TGT" "cd ~/rpc111 && PYTHONPATH=~/.nasdeps FNOS_HOST=127.0.0.1 FNOS_USER=$FNOS_USER FNOS_PASSWORD=\$(cat) python3 -c '
from fnos_rpc import Client
c = Client(); c.login()
_, r = c.http(\"GET\", \"/v1/app/installed?language=zh-CN\")
apps = [a.get(\"appName\") for a in (r.get(\"data\") or {}).get(\"list\") or []]
print(\"yes\" if \"runiu-kb\" in apps else \"no\")
' 2>/dev/null | tail -1" <<< "$FNOS_PASSWORD")"
echo "installed check: $INSTALLED"
if [ "$INSTALLED" = "yes" ]; then
  ssh -o BatchMode=yes "$TGT" "cd ~/rpc111 && PYTHONPATH=~/.nasdeps FNOS_HOST=127.0.0.1 FNOS_USER=$FNOS_USER FNOS_PASSWORD=\$(cat) python3 upgrade-fpk.py ~/$NAME-$VER.fpk 2>&1 | tail -25" <<< "$FNOS_PASSWORD"
else
  ssh -o BatchMode=yes "$TGT" "cd ~/rpc111 && PYTHONPATH=~/.nasdeps FNOS_HOST=127.0.0.1 FNOS_USER=$FNOS_USER FNOS_PASSWORD=\$(cat) python3 install-fpk.py ~/$NAME-$VER.fpk 2>&1 | tail -30" <<< "$FNOS_PASSWORD"
fi

# 硬校验：磁盘文件必须真的换新（API installed 列表可能假成功：显示新版本但文件未变）
# 校验：本地 server.py 与远端 md5 一致；不符 → exit 1
sleep 4
APP_DIR=/vol1/@appcenter/runiu-kb
REMOTE_MD5="$(ssh -o BatchMode=yes "$TGT" "md5sum $APP_DIR/server.py 2>/dev/null | cut -d' ' -f1")"
LOCAL_MD5="$(md5sum "$ROOT/fpk/app/server.py" | cut -d' ' -f1)"
echo "verify: remote md5=${REMOTE_MD5:-none} local md5=$LOCAL_MD5"
if [ "$REMOTE_MD5" != "$LOCAL_MD5" ]; then
  echo "DEPLOY FAILED: 远端 server.py 与本地不一致（升级静默失败，检查 update/info verification 输出）" >&2
  exit 1
fi
echo "DEPLOY OK: $NAME $VER @ $TGT"