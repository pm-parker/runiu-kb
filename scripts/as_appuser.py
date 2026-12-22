#!/usr/bin/env python3
"""以 runiu-kb 包用户身份执行命令（root 下用 preexec_fn 降权，不依赖 sudo/runuser/setpriv）。
用法：as_appuser.py <cmd> [args...]   stdin 透传（给 MCP stdio 用）
"""
import os, pwd, subprocess, sys

u = pwd.getpwnam("runiu-kb")


def demote():
    # 子进程内：先降权再清环境；任一步失败把原因写到 fd 2（subprocess 只会报 "Exception occurred in preexec_fn"）
    try:
        os.setgid(u.pw_gid)
        os.setgroups([u.pw_gid])
        os.setuid(u.pw_uid)
        os.environ["HOME"] = u.pw_dir
    except Exception as e:  # noqa: BLE001
        os.write(2, ("as_appuser demote failed: %r\n" % (e,)).encode())
        raise


if len(sys.argv) < 2:
    sys.exit("usage: as_appuser.py <cmd> [args...]")
rc = subprocess.call(sys.argv[1:], preexec_fn=demote)
sys.exit(rc)
