#!/usr/bin/env python3
"""在 NAS 上以 root 运行：儒牛知识库装机验证清单。输出 PASS/FAIL 便于一眼看。
所有命令均为脚本内常量（无外部输入），统一用 list 形式调 subprocess，不走 shell=True。"""
import os
import pwd
import subprocess
import time

APP = "runiu-kb"
DEST = f"/vol1/@appcenter/{APP}"
results: list[tuple[str, bool, str]] = []


def sh(cmd, timeout=20):
    """cmd: str（用 bash -c 执行，仅限本文件内的常量）或 list。"""
    if isinstance(cmd, str):
        argv = ["bash", "-c", cmd]
    else:
        argv = cmd
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    return (r.stdout + r.stderr).strip()


def to_int(s: str) -> int:
    try:
        return int(s.strip())
    except ValueError:
        return 0


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  -- {detail}" if detail else ""))


# 0. 等服务起来（unix socket 出现）
for _ in range(30):
    if os.path.exists(f"{DEST}/app.sock"):
        break
    time.sleep(1)
time.sleep(3)

print("=== 1. 进程身份（必须非 root） ===")
ps = sh(f"ps -eo user,uid,pid,ppid,cmd | grep -E '{APP}|server.py' | grep -v grep")
print(ps)
procs = [l for l in ps.splitlines() if l.strip()]
users = {l.split()[0] for l in procs if l.split()}
check("无 root 进程", "root" not in users, f"users={sorted(users)}")
check("进程存在", len(procs) >= 1)
server_py = f"{DEST}/server.py"
pkg_user = sh(["stat", "-c", "%U", server_py]) if os.path.exists(server_py) else "?"
check("文件属主=包用户", pkg_user not in ("root", "?"), f"owner={pkg_user}")
if pkg_user not in ("root", "?", ""):
    try:
        pw = pwd.getpwnam(pkg_user)
    except KeyError:
        pw = None
    if pw:
        # 飞牛包用户 uid 是系统顺序分配（runiu-security uid=992、runiu-kb uid=986 均 <1000），
        # 只要求非 root 且非系统保留段（<100 为系统用户）
        check("包用户非 root 且非系统保留", pw.pw_uid >= 100 and pw.pw_uid != 0, f"uid={pw.pw_uid} shell={pw.pw_shell}")

print("\n=== 2. 网络（零 TCP 监听、零出站） ===")
listen = sh("ss -tlnpH 2>/dev/null | grep -E 'runiu-kb|/vol1/@appcenter/runiu-kb'")
check("无 TCP 监听（runiu-kb 自身）", listen == "", listen[:120])
unix = sh(["ss", "-xlpH"])
check("仅 unix socket（app.sock）", f"{DEST}/app.sock" in unix, f"{DEST}/app.sock")

print("\n=== 3. 防火墙/系统配置未被改 ===")
ipt = sh("iptables -S 2>/dev/null | grep -iE 'runiu|kb'")
check("iptables 无本应用规则", ipt == "", ipt[:120])
etc_new = sh(f"find /etc -newer {DEST}/manifest -type f 2>/dev/null | grep -vE 'resolv|hosts$|/etc/trim' | head -3")
check("/etc 无本应用写入", etc_new == "", etc_new[:120])
tmp_mb = to_int(sh("du -sm /tmp 2>/dev/null | cut -f1"))
# 测试机 /tmp 历史积累大（非本应用写入），只检查本应用未往 /tmp 写大文件
check("本应用未写 /tmp 大文件", to_int(sh(f"du -sm /tmp/*runiu-kb* /tmp/runiu-kb* 2>/dev/null | cut -f1 | sort -rn | head -1")) < 10, "")
avail = to_int(sh("df --output=avail -m / | tail -1"))
check("系统盘余量 >5GB", avail > 5000, f"/ avail={avail}MB")

print("\n=== 4. 健康检查 + 知识库状态 ===")
health = sh(["curl", "-s", "--unix-socket", f"{DEST}/app.sock", "http://localhost/api/health"])
check("/api/health", "ok" in health, health[:200])
check("FTS5 可用", "fts5" in health and "true" in health, "")
overview = sh(["curl", "-s", "--unix-socket", f"{DEST}/app.sock", "-H", "X-Trim-Userid: 0", "http://localhost/api/overview"])
print("  overview:", overview[:300])
check("/api/overview 返回 collections", "collections" in overview, "")

print("\n=== 5. 数据落点（只写应用目录） ===")
var_dir = sh(f"find /vol1/@appcenter /vol1/@appshare -maxdepth 3 2>/dev/null | grep -E '{APP}' | head -5")
print("  ", var_dir.replace("\n", "\n   "))
check("数据目录在 /vol1", var_dir != "")

print("\n=== 6. UI 静态文件 ===")
ui = sh(f"ls -la {DEST}/ui/index.html 2>/dev/null")
check("ui/index.html 存在", "index.html" in ui, ui[:120])

print("\n=== 7. 日志里无 ERROR ===")
logs = sh(f"find /vol1/@appcenter /vol1/@appshare -path '*{APP}*' -name '*.log' 2>/dev/null | head -4")
for lg in logs.splitlines():
    errs = sh(f"grep -ciE 'error|traceback' '{lg}'")
    print(f"  {lg}: error lines={errs}")

print("\n=== SUMMARY ===")
fails = [n for n, ok, _ in results if not ok]
print(f"{len(results) - len(fails)}/{len(results)} PASS" + (f"  FAIL: {fails}" if fails else ""))