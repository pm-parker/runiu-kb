#!/usr/bin/env python3
"""fnOS WebSocket JSON-RPC client（复用 runiu-security 实证版：镜像 Web UI 加密——
RSA-OAEP-SHA256 包裹 AES-256-CBC 会话密钥；每请求 HMAC-SHA256 签名）。
用于通过官方 app-center 流程安装/升级/卸载 FPK。
环境变量：FNOS_HOST / FNOS_PORT(5667) / FNOS_USER(admin) / FNOS_PASSWORD(必填)。
"""
import base64
import hashlib
import hmac
import json
import os
import random
import string
import ssl
import time
import urllib.error
import urllib.request
import uuid

import websocket  # websocket-client
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as apad
from cryptography.hazmat.primitives.asymmetric import rsa as _rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

HOST = os.environ.get("FNOS_HOST", "<NAS_IP>")
PORT = int(os.environ.get("FNOS_PORT", "5667"))
USER = os.environ.get("FNOS_USER", "admin")
PWD = os.environ["FNOS_PASSWORD"]  # required; never hard-code
BASE = f"https://{HOST}:{PORT}"
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def ub64(s: str) -> bytes:
    return base64.b64decode(s)


def did() -> str:
    return f"{int(time.time()*1000).__format__('x')}-{uuid.uuid4().hex[:13]}-{uuid.uuid4().hex[:13]}"


DEV = did()
# SGe in the bundle: login-family requests that embed `si`
SIGNED_WITH_SI = {"user.login", "user.loginIntl", "user.tokenLogin", "user.authToken",
                  "user.2fa.loginVerify", "user.2fa.resetPassword"}


def rand(n):
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))


class Client:
    def __init__(self):
        self.ws = websocket.create_connection(f"wss://{HOST}:{PORT}/websocket?type=main",
                                              sslopt={"cert_reqs": ssl.CERT_NONE}, timeout=30)
        self.secret = ""     # server-issued HMAC secret (after login)
        self.si = ""         # session identifier (getSI)
        self.token = ""      # fnos-token (cookie-equivalent), sent as header on HTTP
        self.rsa_pub: _rsa.RSAPublicKey | None = None
        self.back_id = ""
        self.uid = None
        self.admin = False
        self.key = os.urandom(32)
        self.iv = os.urandom(16)
        self.n = 0

    def _sid(self):
        # mirrors TK(): `${hex(now_sec,8)}${backId}${hex(seq,4)}`
        self.n += 1
        return f"{int(time.time()):08x}{self.back_id}{self.n:04x}"

    def send(self, req: str, encrypt=False, signed=True, **kw):
        rid = self._sid()
        # login-family requests carry `si` inside the (encrypted or HMAC'd) body
        body = {"reqid": rid, "req": req, **kw, **({"si": self.si} if req in SIGNED_WITH_SI else {})}
        if encrypt:
            # RSA-OAEP(SHA-256) wrap of the 32-byte AES key; AES-256-CBC(JSON) with Pkcs7
            from cryptography.hazmat.primitives import padding as spad
            p = spad.PKCS7(128).padder()
            data = p.update(json.dumps(body).encode()) + p.finalize()
            ct = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).encryptor()
            enc = ct.update(data) + ct.finalize()
            if self.rsa_pub is None:
                raise RuntimeError("RSA public key not set — call login() first")
            rsa = self.rsa_pub.encrypt(self.key, apad.PKCS1v15())  # zJ=false path → JSEncrypt (PKCS#1 v1.5)
            body = {"req": "encrypted", "iv": b64(self.iv), "rsa": b64(rsa), "aes": b64(enc)}
        elif self.secret and signed:
            raw = json.dumps(body, separators=(",", ":"))
            mac = base64.b64encode(hmac_new(self.secret, raw)).decode()
            self.ws.send(mac + raw)
            return self._recv(rid)
        self.ws.send(json.dumps(body, separators=(",", ":")))
        return self._recv(rid)

    def _recv(self, rid):
        return self._recv_json(lambda o: o.get("reqid") == rid)

    def _recv_json(self, match):
        """Read frames until one parses as JSON and satisfies `match`; raises on failure result."""
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                msg = self.ws.recv()
            except websocket.WebSocketTimeoutException as exc:
                raise TimeoutError("websocket recv timed out") from exc
            if isinstance(msg, bytes):
                msg = msg.decode(errors="replace")
            try:
                obj = json.loads(msg)
            except (ValueError, TypeError):
                continue
            if not match(obj):
                continue
            if obj.get("result") not in (None, "success", "succ"):
                raise RuntimeError(f"{obj.get('req', obj.get('reqid'))} failed: {obj}")
            return obj
        raise TimeoutError("no matching frame within 30s")

    def login(self):
        # 1) get RSA public key (plaintext request)
        r = self.send("util.crypto.getRSAPub")
        pub = serialization.load_pem_public_key(r["pub"].encode())
        if not isinstance(pub, _rsa.RSAPublicKey):
            raise TypeError(f"unexpected public key type: {type(pub).__name__}")
        self.rsa_pub = pub
        self.si = r["si"]
        # 2) encrypted login (RSA PKCS#1 v1.5-wrapped AES-256-CBC session key)
        payload = {"user": USER, "password": PWD, "deviceName": "Debian-chrome",
                   "deviceType": "pc", "stay": True, "did": DEV}
        obj = self.send("user.login", encrypt=True, **payload)
        # 3) response `secret` is AES-256-CBC encrypted with OUR session key/iv; decrypted → base64 HMAC key
        self.secret = self._decrypt_secret(obj["secret"])
        self.token = obj["token"]
        self.back_id = obj.get("backId", "")
        self.uid = obj.get("uid")
        self.admin = bool(obj.get("admin"))
        return obj

    def _decrypt_secret(self, enc_b64: str) -> str:
        """XJ = YJ = fJ.decrypt(secret, key, iv).toString(Base64): decrypted bytes ARE the HMAC key."""
        d = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).decryptor()
        raw = d.update(ub64(enc_b64)) + d.finalize()
        raw = raw[:-raw[-1]]  # Pkcs7
        return b64(raw)

    def call(self, req, **kw):
        return self.send(req, **kw)

    # ---- HTTP (app-center) ----
    def http(self, method: str, path: str, body=None, raw=None, ctype="application/json") -> tuple[int, dict]:
        """POST/GET to the /app-center REST API. Always returns (status_code, json_object_or_raw_dict)."""
        url = f"{BASE}/app-center{path}"
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Authorization": f"trim {self.token}", "Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=120) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return e.code, json.loads(body or b"{}")
            except ValueError:
                return e.code, {"raw": body[:200].decode("utf-8", "replace")}

    def installed(self) -> tuple[int, dict]:
        code, r = self.http("GET", "/v1/app/installed?language=zh-CN")
        return code, r

    def app_list(self) -> tuple[int, dict]:
        return self.http("GET", "/v1/app/list?language=zh-CN")

    # ---- manual install (mirrors app-center frontend: upload → install.info/start → status) ----
    def upload_fpk(self, path: str, volume_id: int | None = None) -> str:
        """Official manual-install upload: POST /v1/download/upload (multipart taskID+file[+volumeID]).
        The NAS-side `download/task?packageSourceType=file&path=` route cannot see files under /tmp,
        so the web UI always uploads through this endpoint. Returns the client-generated taskID."""
        import mimetypes
        boundary = "fnosrpc" + uuid.uuid4().hex  # delimiter line = "--" + boundary
        try:
            with open(path, "rb") as f:
                content = f.read()
        except OSError as e:
            raise RuntimeError(f"cannot read fpk {path}: {e}") from e
        fname = path.rsplit("/", 1)[-1]
        task_id = "app-upload-" + uuid.uuid4().hex

        def field(name: str, value: str) -> bytes:
            return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()

        body = field("taskID", task_id)
        if volume_id is not None:
            body += field("volumeID", str(volume_id))
        mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{fname}\"\r\n"
                 f"Content-Type: {mime}\r\n\r\n").encode() + content + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        code, r = self.http("POST", "/v1/download/upload", raw=body,
                            ctype=f"multipart/form-data; boundary={boundary}")
        if code != 200 or (isinstance(r, dict) and r.get("code") not in (0, None, 200)):
            raise RuntimeError(f"download/upload failed: {code} {json.dumps(r, ensure_ascii=False)[:300]}")
        return task_id

    def download_task_file(self, path: str, volume_id: int | None = None) -> str:
        """packageSourceType=file: register an FPK already on the NAS. Returns downloadTaskId."""
        body: dict = {"packageSourceType": "file", "path": path}
        if volume_id is not None:
            body["volumeID"] = volume_id
        code, r = self.http("POST", "/v1/download/task", body=body)
        if code != 200 or r.get("code") not in (0, None):
            raise RuntimeError(f"download/task failed: {code} {json.dumps(r, ensure_ascii=False)[:300]}")
        return r["data"]["downloadTaskId"]

    def download_status(self, task_id: str) -> dict:
        code, r = self.http("GET", f"/v1/download/status?downloadTaskId={task_id}")
        return {"http": code, **(r if isinstance(r, dict) else {})}

    def install_info(self, app_name: str, version: str, package_type: str = "thirdparty") -> dict:
        code, r = self.http("GET", f"/v1/install/info?appName={app_name}&version={version}&packageType={package_type}")
        return {"http": code, **(r if isinstance(r, dict) else {})}

    def install_task(self, app_name: str, version: str, package_type: str = "thirdparty", **system_parameters) -> dict:
        body = {"appName": app_name, "version": version, "packageType": package_type,
                "systemParameters": {**system_parameters}}
        code, r = self.http("POST", "/v1/install/task", body=body)
        return {"http": code, **(r if isinstance(r, dict) else {})}

    def install_status(self, app_name: str, version: str) -> dict:
        code, r = self.http("POST", "/v1/install/status", body={"appName": app_name, "version": version})
        return {"http": code, **(r if isinstance(r, dict) else {})}


def hmac_new(secret: str, raw: str) -> bytes:
    # QJ(): HmacSHA256(json, Base64.parse(secret)) — the secret is base64; the key is the DECODED bytes
    key = base64.b64decode(secret) if secret else b""
    return hmac.new(key, raw.encode(), hashlib.sha256).digest()


if __name__ == "__main__":
    c = Client()
    c.login()
    print("login ok: admin=", c.admin, "uid=", c.uid)
    code, inst = c.installed()
    lst = (inst.get("data") or {}).get("list") if isinstance(inst, dict) else None
    print(f"GET /v1/app/installed -> {code}; {len(lst or [])} installed:",
          [a.get("appName") or a.get("name") for a in (lst or [])][:30])