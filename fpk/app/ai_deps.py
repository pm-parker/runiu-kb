#!/usr/bin/env python3
"""儒牛知识库 · AI 依赖管理（用户态包安装器 + OCR Provider 抽象）。

## 职责边界（飞牛红线）
- **系统驱动**（ROCm / MIGraphX / CUDA Runtime / Container Toolkit）**不由本应用安装**：
  只检测已装/未装，给出应用中心包名与引导（`driver_catalog`）。安装系统驱动需 root，违反非 root 红线。
- **用户态依赖**（PaddleOCR-json = onnxruntime + PP-OCR 模型，解压即用）可一键安装到
  `$TRIM_PKGVAR/ai/<name>/`，sha256 校验 + 防 zip-slip，零特权、零系统目录写入。

## 下载源安全
- 只允许 https 且主机在白名单（默认 GitHub Releases；用户可在设置里添加镜像如 ghproxy）。
- 下载后 sha256 **必须**匹配清单里登记的值，否则删除并报错。

## OCR Provider 链
`recognize_any(image, mime, settings_get, data_dir)` 依次尝试：
  1. RemoteOCR（ocr_base_url 已配）
  2. LocalPaddleJson（ai/paddleocr-json 已安装）
  3. LocalTesseract（系统 tesseract 存在）
首个 available 的生效；都不可用抛 OcrError 并带安装指引。
"""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

DEFAULT_DATA_DIR = os.environ.get("TRIM_PKGVAR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "var")
AI_DIR_NAME = "ai"
DOWNLOAD_TIMEOUT = 600.0
MAX_ARCHIVE_MB = 512
WHITELIST_HOSTS = ("github.com", "api.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")

# 用户态包清单：name -> spec。
# assets 按设备画像选：arch（normalized）/ libc_min / flavor（指令集下限，空=无）。
# sha256 为空表示清单未登记（拒绝安装，防止下载到被篡改包）。
GH = "https://github.com/hiroi-sora/PaddleOCR-json/releases/download/v1.4.1/"
PACKAGES = {
    "paddleocr-json": {
        "label": "PaddleOCR-json (CPU)",
        "desc": "Paddle Inference CPU + PP-OCRv3 中英日韩俄模型，解压即用，约 124MB；单页约 1s。仅 x86-64（官方无 ARM 预编译）",
        "version": "1.4.1",
        "size_hint": "约 124 MB",
        "kind": "userland",
        "binary": "PaddleOCR-json",
        "test_lang": "ch",
        "arches": ("x86_64",),
        # 注意：官方只有 x86-64 包；ARM 设备走 tesseract/远端
        "assets": [
            {"id": "debian_x64_glibc2.31", "arch": "x86_64", "libc_min": (2, 31), "flavor": "",
             "url": GH + "PaddleOCR-json_v1.4.1_debian_x64_glibc2.31.tar.xz",
             "sha256": "92a8e5bfe668e1ddec161cd3525c90756cc4c7c608e451a7a2872eb9066d456b",
             "note": "官方稳定版（Paddle Inference 2.3.2，无 AVX512 也有正常性能）"},
        ],
    },
    # 系统包（不自动下载）：ARM 设备 / 无 PaddleOCR 预编译版的平台走这里，由应用中心安装
    "tesseract": {
        "label": "Tesseract OCR",
        "desc": "系统级 OCR（x86-64 / ARM 均可），需应用中心安装；中文需 chi_sim 语言包。速度较慢但全平台可用",
        "version": "",
        "size_hint": "约 15 MB",
        "kind": "system",
        "binary": "tesseract",
 "appcenter_pkg": "tesseract-ocr",
        "test_lang": "chi_sim+eng",
        "arches": ("x86_64", "aarch64", "armv7l", "armv8l", "riscv64"),
        "assets": [],
    },
}


def _vcmp(a, b) -> int:
    """比较两个版本元组，任一为空视为 -1。"""
    if not a or not b:
        return -1 if a else (1 if b else 0)
    for x, y in zip(a, b):
        if x != y:
            return 1 if x > y else -1
    return (len(a) > len(b)) - (len(a) < len(b))


def pick_asset(name: str, profile: "dict | None") -> tuple:
    """按设备画像选资产 -> (asset|None, reason)。reason 为空表示选中。"""
    spec = PACKAGES.get(name)
    if not spec:
        return None, "未知依赖：%s" % name
    assets = spec.get("assets") or []
    if not assets:
        if spec.get("kind") == "system":
            return None, "系统包，需从应用中心安装（%s）" % spec.get("appcenter_pkg", spec.get("label", name))
        # 兼容旧结构：单一 url/sha256
        if spec.get("url"):
            return {"url": spec["url"], "sha256": spec.get("sha256", ""), "id": "legacy"}, ""
        return None, "该包未登记任何资产"
    arch = (profile or {}).get("arch", "")
    libc = (profile or {}).get("libc_version") or ()
    flags = set((profile or {}).get("cpu_flags") or [])
    # 1) 架构过滤
    cand = [a for a in assets if a.get("arch") in ("", "any", arch)]
    if not cand:
        have = sorted({a.get("arch", "") for a in assets})
        return None, "此设备为 %s，该包仅提供 %s 预编译版（官方无 ARM 计划）；建议改用 tesseract 或远端 OCR" % (
            arch or "未知架构", "/".join(have))
    # 2) glibc 下限
    cand2 = []
    for a in cand:
        need = a.get("libc_min") or ()
        if need and libc and _vcmp(libc, need) < 0:
            continue
        cand2.append(a)
    if not cand2:
        need = min((tuple(a.get("libc_min") or ()) for a in cand), key=lambda t: (len(t), t))
        return None, "系统 glibc %s 低于要求 %s" % (".".join(map(str, libc)), ".".join(map(str, need)))
    # 3) 指令集下限（flavor 如 'avx2'）
    for a in cand2:
        need = a.get("flavor") or ""
        if need and need not in flags:
            continue
        return a, ""
    return None, "CPU 不满足指令集要求（%s）" % "/".join(sorted({a.get("flavor") for a in cand2 if a.get("flavor")}))

# 系统驱动 → 应用中心引导（包名来自飞牛应用中心「驱动」页，仅作展示与复制，不自动安装）
DRIVER_GUIDE = {
    "amd_rocm": {"label": "AMD ROCm 7.2", "appcenter": "amd.rocm", "needs": "AMD 独显 + /dev/kfd"},
    "amd_migraphx": {"label": "飞牛AI引擎(AMD MIGraphX)", "appcenter": "amd.migraphx", "needs": "ROCm 7.2"},
    "amd_container_toolkit": {"label": "AMD-Container-Toolkit", "appcenter": "amd.container-toolkit", "needs": "ROCm 7.2"},
    "nvidia_runtime": {"label": "NVIDIA CUDA Runtime", "appcenter": "nvidia.runtime", "needs": "NVIDIA 独显"},
    "nvidia_container_toolkit": {"label": "NVIDIA Container Toolkit", "appcenter": "nvidia.container-toolkit", "needs": "CUDA Runtime"},
    "cuda": {"label": "CUDA 工具库", "appcenter": "cuda", "needs": "NVIDIA 独显"},
    "openvino": {"label": "Intel OpenVINO", "appcenter": "openvino", "needs": "Intel 核显"},
    "intel_compute": {"label": "Intel 计算运行时", "appcenter": "intel.compute-runtime", "needs": "Intel 核显"},
}


class DepError(Exception):
    pass


# ------------------------------------------------------------------ 路径
def ai_dir(data_dir: str = "") -> str:
    return os.path.join(data_dir or DEFAULT_DATA_DIR, AI_DIR_NAME)


def pkg_dir(name: str, data_dir: str = "") -> str:
    return os.path.join(ai_dir(data_dir), name)


def _state_file(name: str, data_dir: str = "") -> str:
    return os.path.join(pkg_dir(name, data_dir), ".installed.json")


# ------------------------------------------------------------------ 下载安全
def _check_url(url: str, extra_hosts: tuple = ()) -> None:
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https":
        raise DepError("下载地址必须为 https：%s" % url)
    host = (u.hostname or "").lower()
    allowed = WHITELIST_HOSTS + tuple(h.lower() for h in extra_hosts if h)
    if not any(host == h or host.endswith("." + h) for h in allowed):
        raise DepError("下载源不在白名单：%s（可在设置里添加镜像主机）" % host)


def _download(url: str, dest: str, sha256: str, extra_hosts: tuple = ()) -> None:
    _check_url(url, extra_hosts)
    req = urllib.request.Request(url, headers={"User-Agent": "runiu-kb/%s" % (_version() or "0")})
    h = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(dest, "wb") as f:
            for chunk in iter(lambda: resp.read(1 << 16), b""):
                total += len(chunk)
                if total > MAX_ARCHIVE_MB * 1024 * 1024:
                    raise DepError("安装包超过 %d MB 上限" % MAX_ARCHIVE_MB)
                h.update(chunk)
                f.write(chunk)
    except urllib.error.HTTPError as e:
        raise DepError("下载失败 HTTP %s（%s）" % (e.code, url)) from e
    except (urllib.error.URLError, OSError) as e:
        raise DepError("下载失败：%r" % e) from e
    got = h.hexdigest()
    if sha256 and got != sha256.lower():
        try:
            os.remove(dest)
        except OSError:
            pass
        raise DepError("sha256 校验失败：期望 %s，实际 %s" % (sha256[:12], got[:12]))
    if not sha256:
        raise DepError("该包尚未登记 sha256，拒绝安装（防止下载到被篡改的包）")


def _safe_extract(archive: str, dest: str) -> None:
    """解压到 dest，防 zip-slip / tar 路径穿越。"""
    dest_abs = os.path.abspath(dest)
    def _ok(p: str) -> bool:
        return os.path.abspath(p).startswith(dest_abs + os.sep) or os.path.abspath(p) == dest_abs
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                if not _ok(os.path.join(dest, m.filename)):
                    raise DepError("压缩包含非法路径：%s" % m.filename)
            z.extractall(dest)
    else:
        with tarfile.open(archive, "r:*") as t:
            for m in t.getmembers():
                if not _ok(os.path.join(dest, m.name)):
                    raise DepError("压缩包含非法路径：%s" % m.name)
                if m.issym() or m.islnk():
                    # 链接目标必须在包内
                    if not _ok(os.path.join(dest, os.path.dirname(m.name), m.linkname)):
                        raise DepError("压缩包含非法链接：%s -> %s" % (m.name, m.linkname))
            t.extractall(dest)
    # 可执行位：二进制加 +x
    for root, _dirs, files in os.walk(dest):
        for f in files:
            p = os.path.join(root, f)
            try:
                with open(p, "rb") as fh:
                    if fh.read(4) == b"\x7fELF":
                        os.chmod(p, 0o755)
            except OSError:
                pass


def _version() -> str:
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"), "r") as f:
            return f.read().strip()
    except OSError:
        return ""


# ------------------------------------------------------------------ 安装/卸载/状态
def installed(name: str, data_dir: str = "") -> dict:
    """-> {installed, version, path, binary, ok}"""
    spec = PACKAGES.get(name)
    if not spec:
        raise DepError("未知依赖：%s" % name)
    sf = _state_file(name, data_dir)
    d = pkg_dir(name, data_dir)
    info = {"installed": False, "version": "", "path": d, "binary": "", "ok": False}
    if os.path.isfile(sf):
        try:
            with open(sf, "r", encoding="utf-8") as f:
                st = json.load(f)
            info["installed"] = True
            info["version"] = st.get("version", "")
        except (OSError, ValueError):
            info["installed"] = False
    binp = _find_binary(name, data_dir)
    info["binary"] = binp
    try:
        info["ok"] = info["installed"] and bool(binp) and os.access(binp, os.X_OK)
    except OSError:
        info["ok"] = False
    # 自愈：二进制在但状态文件丢（如旧版写状态失败）→ 视为已安装并补写
    if binp and not info["installed"] and info["ok"] is False and _xok(binp):
        try:
            with open(sf, "w", encoding="utf-8") as f:
                json.dump({"name": name, "version": spec.get("version", ""), "recovered": True,
                           "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, f, ensure_ascii=False)
            info.update({"installed": True, "ok": True, "version": spec.get("version", ""), "recovered": True})
        except OSError:
            info["ok"] = True
    return info


def _xok(path: str) -> bool:
    """可执行？失败视为否。"""
    try:
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _find_binary(name: str, data_dir: str = "") -> str:
    spec = PACKAGES.get(name, {})
    want = spec.get("binary", "")
    d = pkg_dir(name, data_dir)
    if not os.path.isdir(d):
        return ""
    cands = []
    for root, _dirs, files in os.walk(d):
        for f in files:
            if f == want:
                cands.append(os.path.join(root, f))
        if cands:
            break
    return cands[0] if cands else ""


def install(name: str, data_dir: str = "", extra_hosts: tuple = (), progress: "dict | None" = None,
            mirror_prefix: str = "", profile: "dict | None" = None) -> dict:
    """下载 → sha256 校验 → 解压到 ai/<name>/ → 落 .installed.json。返回 installed() 结果。

    profile：设备画像（sysinfo.device_profile()），用于按架构/glibc/指令集选资产；None 则只用当前环境自检测。
    mirror_prefix：可选下载镜像前缀（如 https://ghproxy.net/），拼接在原始 URL 前；主机须在白名单。
    所有失败（网络 / 校验 / 磁盘 / 平台不匹配）统一抛 DepError，调用方只需处理这一种异常。"""
    try:
        if profile is None:
            try:
                from . import sysinfo  # type: ignore[no-redef]
                profile = sysinfo.device_profile()
            except Exception:  # noqa: BLE001
                profile = {}
        return _install_impl(name, data_dir, extra_hosts, progress, mirror_prefix, profile)
    except DepError:
        raise
    except (OSError, tarfile.TarError, zipfile.BadZipFile, RuntimeError, ValueError, KeyError, TypeError) as e:
        raise DepError("安装失败：%r" % e) from e


def _install_impl(name: str, data_dir: str, extra_hosts: tuple, progress: "dict | None", mirror_prefix: str = "",
                  profile: "dict | None" = None) -> dict:
    spec = PACKAGES.get(name)
    if not spec:
        raise DepError("未知依赖：%s" % name)
    # 按设备画像选资产；不匹配时给出具体原因（架构/glibc/指令集）
    asset, why = pick_asset(name, profile)
    if not asset:
        raise DepError("该包不适用于当前设备：%s" % why)
    if not asset.get("sha256"):
        raise DepError("该包尚未登记 sha256，暂不能自动安装；请到 %s 手动下载后放入 %s" % (asset.get("url", ""), pkg_dir(name, data_dir)))
    d = pkg_dir(name, data_dir)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        raise DepError("无法创建目录 %s：%r" % (d, e)) from e
    archive = os.path.join(d, "download.tmp")
    if progress is not None:
        progress["stage"] = "downloading"
    url = (mirror_prefix.rstrip("/") + "/" + asset["url"]) if mirror_prefix else asset["url"]
    _download(url, archive, asset["sha256"], extra_hosts)
    if progress is not None:
        progress["stage"] = "extracting"
    # 解压到临时目录再原子替换，避免半成品
    tmp = d + ".tmp"
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
    except OSError as e:
        raise DepError("无法准备临时目录 %s：%r" % (tmp, e)) from e
    try:
        _safe_extract(archive, tmp)
        # 若压缩包只有一层目录，提升其内容
        entries = [e for e in os.listdir(tmp) if not e.startswith(".")]
        if len(entries) == 1 and os.path.isdir(os.path.join(tmp, entries[0])):
            inner = os.path.join(tmp, entries[0])
            for e in os.listdir(inner):
                shutil.move(os.path.join(inner, e), os.path.join(tmp, e))
            os.rmdir(inner)
        os.remove(archive)
        shutil.rmtree(d, ignore_errors=True)
        os.rename(tmp, d)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            os.remove(archive)
        except OSError:
            pass
        raise
    try:
        with open(_state_file(name, data_dir), "w", encoding="utf-8") as f:
            json.dump({"name": name, "version": spec["version"], "asset": asset.get("id", ""),
                       "url": asset["url"], "sha256": asset["sha256"],
                       "arch": (profile or {}).get("arch", ""), "libc": list((profile or {}).get("libc_version") or []),
                       "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, f, ensure_ascii=False)
    except (OSError, ValueError) as e:
        raise DepError("无法写入安装状态：%r" % e) from e
    return installed(name, data_dir)


def uninstall(name: str, data_dir: str = "") -> dict:
    try:
        shutil.rmtree(pkg_dir(name, data_dir), ignore_errors=True)
        return installed(name, data_dir)
    except OSError as e:
        raise DepError("卸载失败：%r" % e) from e


def status(data_dir: str = "", profile: "dict | None" = None) -> list:
    """全部用户态包状态（含当前设备兼容性 compatible/reason）。"""
    out = []
    for n, s in PACKAGES.items():
        item = dict(installed(n, data_dir), name=n, label=s["label"], desc=s["desc"], size_hint=s["size_hint"],
                    sha256_registered=bool(s.get("sha256")) or any(a.get("sha256") for a in s.get("assets", [])),
                    version_available=s["version"])
        asset, why = pick_asset(n, profile)
        item["compatible"] = bool(asset) or s.get("kind") == "system" and _arch_ok(s, profile)
        item["reason"] = "" if item["compatible"] else why
        item["asset"] = asset.get("id", "") if asset else ""
        item["kind"] = s.get("kind", "userland")
        item["appcenter_pkg"] = s.get("appcenter_pkg", "")
        out.append(item)
    return out


def _arch_ok(spec: dict, profile: "dict | None") -> bool:
    arches = spec.get("arches") or ()
    arch = (profile or {}).get("arch", "")
    return (not arches) or (not arch) or (arch in arches)


# ------------------------------------------------------------------ 镜像配置（存 settings）
def _settings_host(get_setting, key: str) -> str:
    return (get_setting(key) or "").strip() if get_setting else ""


def extra_hosts_from_settings(get_setting) -> tuple:
    raw = _settings_host(get_setting, "ai_mirror_hosts")
    return tuple(h.strip().lower() for h in re.split(r"[,\s;]+", raw) if h.strip())


def mirror_prefix_from_settings(get_setting) -> str:
    """可选：下载 URL 前缀镜像（如 https://ghproxy.net/），仅当用户显式填写。"""
    return _settings_host(get_setting, "ai_mirror_prefix").rstrip("/")


# ------------------------------------------------------------------ 本地运行时探测
def local_runtimes(data_dir: str = "") -> dict:
    """-> {paddleocr_json: {found, binary}, tesseract: {found, binary}, opencv: bool}

    data_dir 必须与 status()/provider 用同一个，否则跨数据目录误报。
    """
    out = {"paddleocr_json": {"found": False, "binary": ""}, "tesseract": {"found": False, "binary": "tesseract"}, "opencv": False}
    for n in PACKAGES:
        b = _find_binary(n, data_dir)
        if b:
            out[n.replace("-", "_")] = {"found": True, "binary": b}
    out["tesseract"]["found"] = bool(shutil.which("tesseract"))
    try:
        import ctypes.util
        out["opencv"] = any(ctypes.util.find_library(x) for x in ("opencv_core", "opencv_imgproc"))
    except Exception:
        pass
    return out


def _last_json(text: str):
    """stdout 混有引擎日志行，取最后一个能解析的 JSON 对象行。"""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


# ------------------------------------------------------------------ Provider 抽象
def ocr_err(msg: str):
    import ocr
    return ocr.OcrError(msg)


class OcrProvider:
    """统一 OCR 接口。子类实现 available() / ocr_image()。"""
    name = "base"
    kind = "local"

    def available(self) -> bool:
        return False

    def describe(self) -> dict:
        return {"name": self.name, "kind": self.kind, "available": self.available()}

    def ocr_image(self, image: bytes, mime: str) -> list:
        """-> [(text, conf, cx, cy)]，与 ocr.recognize 同形。"""
        raise ocr_err("未实现")

    def test(self) -> dict:
        return {"ok": False, "error": "该引擎不支持连通测试"}


class RemoteProvider(OcrProvider):
    """远端 PaddleX 兼容服务（ocr.py 已有）。"""
    name = "remote"
    kind = "remote"

    def __init__(self, settings_get):
        self.sg = settings_get

    def available(self) -> bool:
        import ocr
        return ocr.configured(self.sg)

    def describe(self) -> dict:
        import ocr
        d = super().describe()
        d["url"] = (self.sg("ocr_base_url") or "").strip()
        d["enabled"] = ocr.configured(self.sg)
        return d

    def ocr_image(self, image: bytes, mime: str) -> list:
        import ocr
        return ocr.recognize(image, mime, self.sg)

    def test(self) -> dict:
        import ocr
        return ocr.test_connection(self.sg)


class PaddleJsonProvider(OcrProvider):
    """PaddleOCR-json 本地 CPU 引擎（实测 v1.4.1）。

    调用：`PaddleOCR-json -image_path=<file> -ensure_ascii=false -cpu_threads=N -port=-1`
      - gflags 单横线风格；-image_path 只接受文件路径（不支持 stdin）
      - -port=-1 单次模式，不开 TCP 端口（符合飞牛零端口红线）
      - 必须 LD_LIBRARY_PATH=<pkg>/lib（libpaddle_inference / libopencv 4.10 在包内）
      - cwd 必须是包根，models/ 用相对路径
    stdout 最后一行是 JSON：{"code":100,"data":[{"text","score","box"}]}；101=无文字；其它=错误
    """

    name = "paddleocr-json"
    kind = "local"

    def __init__(self, data_dir: str = "", lang: str = "ch"):
        self.dd = data_dir
        self.lang = lang

    def binary(self) -> str:
        return _find_binary("paddleocr-json", self.dd)

    def available(self) -> bool:
        b = self.binary()
        if not b:
            return False
        try:
            return os.access(b, os.X_OK)
        except OSError:
            return False

    def describe(self) -> dict:
        d = super().describe()
        d["binary"] = self.binary()
        st = installed("paddleocr-json", self.dd)
        d["version"] = st.get("version", "")
        return d

    def ocr_image(self, image: bytes, mime: str) -> list:
        b = self.binary()
        if not b:
            raise ocr_err("PaddleOCR-json 未安装")
        pkg = os.path.dirname(os.path.dirname(b))  # bin/ 的上级 = 包根
        lib = os.path.join(pkg, "lib")
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = lib + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        tmp = os.path.join(tempfile.gettempdir(), "runiu-kb-ocr-%d-%d.png" % (os.getpid(), int(time.time() * 1000) % 100000))
        try:
            with open(tmp, "wb") as f:
                f.write(image)
        except OSError as e:
            raise ocr_err("写入临时文件失败：%r" % e) from e
        # v1.4.1 为 gflags 风格（单横线）；-port -1 单次模式不开端口；cwd=包根使 models/ 相对路径生效
        cmd = [b, "-image_path=" + tmp, "-ensure_ascii=false", "-cpu_threads=" + str(self._threads()), "-port=-1"]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=180, cwd=pkg, env=env)
        except subprocess.TimeoutExpired:
            raise ocr_err("PaddleOCR-json 识别超时") from None
        except OSError as e:
            raise ocr_err("PaddleOCR-json 启动失败：%r" % e) from e
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if r.returncode != 0:
            raise ocr_err("PaddleOCR-json 退出码 %d：%s" % (r.returncode, r.stderr.decode("utf-8", "replace")[:200]))
        obj = _last_json(r.stdout.decode("utf-8", "replace"))
        if obj is None:
            raise ocr_err("PaddleOCR-json 输出无 JSON")
        code = obj.get("code")
        if code == 101:  # No text found
            return []
        if code not in (100, 0):
            raise ocr_err("PaddleOCR-json 报错 code=%s：%s" % (code, str(obj.get("data"))[:160]))
        out = []
        for it in (obj.get("data") or []):
            if not isinstance(it, dict):
                continue
            txt = (it.get("text") or "").strip()
            if not txt:
                continue
            try:
                score = float(it.get("score") or 0.0)
                box = it.get("box") or []
                xs = [float(p[0]) for p in box] or [0.0]
                ys = [float(p[1]) for p in box] or [0.0]
                cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
            except (TypeError, ValueError, IndexError, KeyError):
                # 引擎输出畸形：保留文本，置信度/坐标降级为 0，不让整页识别失败
                score, cx, cy = 0.0, 0.0, 0.0
            out.append((txt, score, cx, cy))
        return out

    def _threads(self) -> int:
        n = os.cpu_count() or 2
        return max(1, min(8, n // 2))

    def test(self) -> dict:
        """真实调用一次引擎（放大点阵字母），验证可执行、动态库、模型齐全。"""
        png = _tiny_letter_png()
        t0 = time.time()
        try:
            lines = self.ocr_image(png, "image/png")
        except Exception as e:  # noqa: BLE001 — 对用户展示任何失败原因
            return {"ok": False, "error": str(e)}
        ms = int((time.time() - t0) * 1000)
        if lines:
            best = max(lines, key=lambda t: t[1])
            return {"ok": True, "error": "", "engine": self.name, "latency_ms": ms,
                    "lines": len(lines), "sample": best[0], "confidence": round(best[1], 2)}
        return {"ok": True, "error": "", "engine": self.name, "latency_ms": ms, "lines": 0,
                "sample": "", "confidence": 0.0,
                "note": "引擎可用（可执行、动态库与模型齐全）；点阵测试图无真实文字行，请上传扫描件验证效果"}


class TesseractProvider(OcrProvider):
    """系统 tesseract（若存在）。"""
    name = "tesseract"
    kind = "local"

    def __init__(self, lang: str = "chi_sim+eng"):
        self.lang = lang

    def available(self) -> bool:
        return bool(shutil.which("tesseract"))

    def describe(self) -> dict:
        d = super().describe()
        d["binary"] = shutil.which("tesseract") or ""
        return d

    def ocr_image(self, image: bytes, mime: str) -> list:
        b = shutil.which("tesseract")
        if not b:
            raise ocr_err("tesseract 不可用")
        tmp = os.path.join(tempfile.gettempdir(), "runiu-kb-%d.png" % os.getpid())
        try:
            with open(tmp, "wb") as f:
                f.write(image)
        except OSError as e:
            raise ocr_err("写入临时文件失败：%r" % e) from e
        try:
            r = subprocess.run([b, tmp, "-", "-l", self.lang, "--psm", "6"],
                               capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise ocr_err("tesseract 识别超时") from None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if r.returncode != 0:
            raise ocr_err("tesseract 退出码 %d" % r.returncode)
        text = r.stdout.decode("utf-8", "replace")
        return [(ln.strip(), 1.0, 0.0, float(i) * 16) for i, ln in enumerate(text.splitlines()) if ln.strip()]

    def test(self) -> dict:
        t0 = time.time()
        try:
            lines = self.ocr_image(_tiny_letter_png(), "image/png")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        return {"ok": True, "error": "", "engine": self.name, "latency_ms": int((time.time() - t0) * 1000),
                "lines": len(lines)}


def _tiny_letter_png() -> bytes:
    """生成一张 64x64 含字母 A 的灰度 PNG（纯标准库 zlib + struct，不依赖 Pillow）。"""
    import struct
    import zlib
    w = h = 96
    # 用 5x7 点阵放大 12 倍画 "A"（det 模型要求文字高度 ≥ ~24px）
    glyph = ["01110", "10001", "10001", "11111", "10001", "10001", "10001"]
    scale = 12
    rows = []
    for y in range(h):
        row = bytearray([0])  # filter 0
        for x in range(w):
            gy, gx = y // scale, x // scale
            on = 0 <= gy < 7 and 0 <= gx < 5 and glyph[gy][gx] == "1"
            v = 0 if on else 255  # 黑字白底
            row.append(v)
        rows.append(bytes(row))
    raw = b"".join(rows)
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


# ------------------------------------------------------------------ Provider 链
def build_chain(settings_get, data_dir: str = "") -> list:
    """按优先级返回 provider 列表（第一个 available 的生效）。"""
    forced = (settings_get("ocr_engine") or "").strip() if settings_get else ""
    chain = [RemoteProvider(settings_get), PaddleJsonProvider(data_dir), TesseractProvider()]
    if forced:
        chain.sort(key=lambda p: 0 if p.name == forced else 1)
    return chain


def active_provider(settings_get, data_dir: str = "") -> "OcrProvider | None":
    for p in build_chain(settings_get, data_dir):
        if p.available():
            return p
    return None


def configured_any(settings_get, data_dir: str = "") -> bool:
    return active_provider(settings_get, data_dir) is not None


def recognize_any(image: bytes, mime: str, settings_get, data_dir: str = "") -> list:
    p = active_provider(settings_get, data_dir)
    if not p:
        raise ocr_err("未配置任何 OCR 引擎：请在设置 → AI 能力中心配置远端 OCR 服务，或一键安装本地 PaddleOCR-json")
    return p.ocr_image(image, mime)


def ocr_image_any(image: bytes, mime: str, settings_get, data_dir: str = "") -> str:
    """按链路识别单图 → 文本（与 ocr.ocr_image 同形）。"""
    import ocr
    return ocr.lines_to_text(recognize_any(image, mime, settings_get, data_dir))


def ocr_pdf_any(data: bytes, settings_get, data_dir: str = "", max_pages: int = 0) -> tuple:
    """扫描版 PDF 逐页走链路 OCR → (text, done, total)。复用 ocr._pdf_image_objects 提取内嵌图。"""
    import ocr
    imgs = ocr._pdf_image_objects(data, max_pages=max_pages or ocr.MAX_PAGES_PER_DOC)
    if not imgs:
        return "", 0, 0
    pages = []
    for i, (mime, img) in enumerate(imgs):
        try:
            pages.append(ocr.lines_to_text(recognize_any(img, mime, settings_get, data_dir)))
        except Exception:  # noqa: BLE001 — 单页失败不影响其它页；首页失败说明整体不可用
            pages.append("")
            if i == 0:
                raise
    text = "\n\n".join(p for p in pages if p.strip())
    return text, len(pages), len(imgs)


def providers_status(settings_get, data_dir: str = "") -> list:
    return [p.describe() for p in build_chain(settings_get, data_dir)]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="儒牛知识库 AI 依赖管理")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("runtimes")
    sp = sub.add_parser("test")
    sp.add_argument("name", nargs="?", default="paddleocr-json")
    ip = sub.add_parser("install")
    ip.add_argument("name")
    a = ap.parse_args()
    if a.cmd == "status":
        print(json.dumps({"packages": status(), "runtimes": local_runtimes()}, ensure_ascii=False, indent=2))
    elif a.cmd == "runtimes":
        print(json.dumps(local_runtimes(), ensure_ascii=False, indent=2))
    elif a.cmd == "test":
        cls = {"paddleocr-json": lambda: PaddleJsonProvider(), "tesseract": lambda: TesseractProvider()}.get(a.name)
        if not cls:
            print("未知引擎：%s" % a.name)
            sys.exit(2)
        print(json.dumps(cls().test(), ensure_ascii=False, indent=2))
    elif a.cmd == "install":
        print(json.dumps(install(a.name), ensure_ascii=False, indent=2))
