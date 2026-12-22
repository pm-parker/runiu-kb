#!/usr/bin/env python3
"""儒牛知识库卸载：走 fnOS app-center 官方 API。

路由（从 /usr/trim/www/assets/index-*.js 实测抽取）：
    GET  /v1/uninstall/info     —— 只读，返回卸载所需参数/向导
    POST /v1/uninstall/start    —— 执行卸载
    （没有 status 轮询接口；完成判定 = /v1/app/installed 里 appName 消失）

用法（在 NAS 本机）：python3 uninstall-fpk.py [appName] [--yes]
不带 --yes 只调 info（只读），用于确认参数；带 --yes 才真正卸载。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fnos_rpc import Client  # noqa: E402

APP = "runiu-kb"


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    app = args[0] if args else APP
    yes = "--yes" in sys.argv
    c = Client()
    c.login()
    print(f"login ok (admin={c.admin})")

    def find():
        _, r = c.http("GET", "/v1/app/installed?language=zh-CN")
        for a in (r.get("data") or {}).get("list") or []:
            if a.get("appName") == app:
                return a
        return None

    inst = find()
    if not inst:
        print(f"{app} 未安装（已卸载？）")
        return 0
    ver = inst.get("version")
    print(f"installed: {app} {ver} status={inst.get('status')}")

    code, r = c.http("GET", f"/v1/uninstall/info?appName={app}&version={ver}&language=zh-CN")
    print(f"uninstall/info: http={code}")
    print(json.dumps(r, ensure_ascii=False, indent=1)[:2500])
    if not yes:
        print("\n（只读探测。加 --yes 才真正卸载）")
        return 0

    # 参数按 info 的返回对齐：飞牛各接口惯例是 {appName, version, systemParameters?}
    info = (r.get("data") or {}) if isinstance(r, dict) else {}
    body = {"appName": app, "version": ver}
    wiz = info.get("wizardInfo") or {}
    if wiz:
        # 向导里若出现「是否保留数据/删除数据」类开关，默认选择彻底删除（产品语义：卸载即清理）
        for k, v in wiz.items():
            if isinstance(v, dict) and "default" in v and any(
                    s in k.lower() for s in ("delete", "remove", "clean", "data", "retain", "keep")):
                body[k] = True if "retain" not in k.lower() and "keep" not in k.lower() else False
    print("uninstall/start body:", json.dumps(body, ensure_ascii=False))
    code, r = c.http("POST", "/v1/uninstall/start", body=body)
    print(f"uninstall/start: http={code} {json.dumps(r, ensure_ascii=False)[:400]}")
    if code != 200 or (isinstance(r, dict) and r.get("code") not in (0, None)):
        return 1

    for i in range(180):
        time.sleep(3)
        cur = find()
        if cur is None:
            print(f"t+{3 * (i + 1)}s：{app} 已从已安装列表消失 → 卸载完成")
            return 0
        if i % 10 == 0:
            print(f"t+{3 * (i + 1)}s 仍在列表（status={cur.get('status')}）")
    print("超时：仍在已安装列表")
    return 1


if __name__ == "__main__":
    sys.exit(main())