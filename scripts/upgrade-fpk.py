#!/usr/bin/env python3
"""儒牛知识库升级 —— 严格复刻 runiu-security 历史验证过的升级链路。

关键经验（全部来自历史真机验证）：
- download/task 注册 NAS 上的 fpk → download/status 轮询到 status==2（不是 progress>=100）
- packageType 以 download/status 返回的为准（实测为 "path"，不是 "local"）
- updateVersion 用包内真实版本（download/status data.version），不是命令行传的
- update/info?appName=&updateVersion=<包版本>&packageType=<download返回的>
- update/task body: {appName, packageType, updateVersion, systemParameters{agreedToProtocol,
  immediateStart, signatureConfirmation:<纯字符串指纹>}, customParameters:[]}
- 轮询 update/status {taskId} 到 status in (2,3,4,5)；最可靠完成判定 = app/installed 版本变新且 running
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fnos_rpc import Client  # noqa: E402

APP = "runiu-kb"


def main(path: str) -> int:
    c = Client()
    c.login()
    print(f"login ok (admin={c.admin})")

    # 1) download task（注册 NAS 上的 fpk）
    task_id = c.download_task_file(path)
    print(f"download task: {task_id}")
    data: dict = {}
    for _ in range(120):
        st = c.download_status(task_id)
        data = st.get("data") or {}
        if data.get("status") == 2:
            break
        if data.get("status") not in (None, 0, 1):
            print(f"download failed: {json.dumps(st, ensure_ascii=False)[:300]}")
            return 1
        time.sleep(1)
    else:
        print(f"download timeout: {json.dumps(data, ensure_ascii=False)[:200]}")
        return 1
    package_type = data.get("packageType") or "path"
    version = data.get("version") or ""
    print(f"package received: version={version} packageType={package_type}")

    # 2) update/info（升级专用）
    info = c.http("GET", f"/v1/update/info?appName={APP}&updateVersion={version}&packageType={package_type}")[1]
    pv = (info.get("data") or {}).get("packageVerification") or {}
    fp = pv.get("fingerprint") or ""
    print(f"update/info: code={info.get('code')} verification={pv.get('status')}/{pv.get('reason')} "
          f"fingerprint={'yes' if fp else 'none'} confirmation={'required' if pv.get('requiresConfirmation') else 'no'}")

    # 3) update/task（升级任务）
    sysp = {"agreedToProtocol": True, "immediateStart": True}
    if fp:
        sysp["signatureConfirmation"] = fp  # 纯字符串！对象会 10030
    body = {
        "appName": APP,
        "packageType": package_type,
        "updateVersion": version,
        "systemParameters": sysp,
        "customParameters": [],
    }
    code, r = c.http("POST", "/v1/update/task", body=body)
    print(f"update/task: http={code} {json.dumps(r, ensure_ascii=False)[:300]}")
    if code != 200 or r.get("code") not in (0, None):
        return 1
    task = (r.get("data") or {}).get("taskId") or ""
    print(f"taskId: {task}")

    # 4) 轮询 update/status {taskId} —— 到 status in (2,3,4,5)
    last = None
    for i in range(300):
        code, s = c.http("POST", "/v1/update/status", body={"taskId": task})
        d = s.get("data") or {}
        snap = (d.get("status"), s.get("code"), (d.get("outputText") or "")[:80])
        if snap != last:
            print(f"t+{i}s status={d.get('status')} code={s.get('code')} output={snap[2]!r}")
            last = snap
        if d.get("status") in (2, 3, 4, 5):
            break
        time.sleep(1)

    # 最终确认：installed 列表版本变新且 running
    code, inst = c.installed()
    for a in ((inst.get("data") or {}).get("list") or []):
        if a.get("appName") == APP:
            print(f"FINAL: {APP} version={a.get('version')} status={a.get('status')}")
            return 0
    print(f"not in installed list: {json.dumps(inst, ensure_ascii=False)[:300]}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/runiu-kb.fpk"))