#!/usr/bin/env python3
"""儒牛知识库 · 设备感知（纯标准库、零特权、跨架构）。

目标：在任何安装了飞牛 fnOS 的设备上给出可信的设备画像，侹「AI 能力中心」做路线推荐。
已验证/考虑的设备形态：x86_64 桌面/服务器 CPU、AMD APU 核显、Intel 核显 + NPU、NVIDIA 独显、
ARM64 NAS（rk3588 / 旁路由 / 树莓派）、ARMv7 32 位、VM（virtio）、容器内无设备节点。

- CPU：型号 / 厂商 / 核数 / SIMD（x86: AVX2/AVX512 来自 flags；ARM: NEON/SVE/_DOTPROD 来自 Features）
- 平台：机器架构归一（x86_64/aarch64/armv7/…）、glibc 版本（os.confstr）、发行版（/etc/os-release）、VM/容器特征
- 内存：总容量（/proc/meminfo）
- GPU/NPU：设备节点存在性 **与可访问性**（owner/group/mode + 当前用户是否在组），不可访问时记录 reason；
  /dev/dri/renderD*（sysfs vendor 区分 AMD/Intel/NVIDIA）、/dev/kfd（ROCm）、/dev/nvidia*、/dev/accel/*（NPU）
- 飞牛 AI 引擎与驱动包：dpkg-query 过滤 amd.rocm|migraphx|nvidia|cuda|openvino|intel.*（只列包名与版本）
- 运行库：OpenCV .so、onnxruntime、tesseract

全部只读；任何失败降级为 unknown，绝不抛异常到调用方。
"""
import ctypes.util
import glob
import os
import pwd
import re
import shutil
import subprocess
import sys

_DPKG_TIMEOUT = 6.0
_DRIVER_PATTERNS = (
    ("amd_rocm", re.compile(r"^amd\.rocm", re.I), "AMD ROCm 7.2", "amd.rocm"),
    ("amd_migraphx", re.compile(r"migraphx", re.I), "飞牛AI引擎(AMD MIGraphX)", "amd.migraphx"),
    ("amd_container_toolkit", re.compile(r"amd[-.]container[-.]toolkit", re.I), "AMD-Container-Toolkit", "amd.container-toolkit"),
    ("nvidia_runtime", re.compile(r"nvidia[-.]runtime", re.I), "NVIDIA CUDA Runtime", "nvidia.runtime"),
    ("nvidia_container_toolkit", re.compile(r"nvidia[-.]container[-.]toolkit", re.I), "NVIDIA Container Toolkit", "nvidia.container-toolkit"),
    ("cuda", re.compile(r"(^|[-.])cuda[-.]?\d", re.I), "CUDA 工具库", "cuda"),
    ("openvino", re.compile(r"openvino", re.I), "Intel OpenVINO", "openvino"),
    ("intel_compute", re.compile(r"intel[-.](opencl|compute|level-zero|igc)", re.I), "Intel 计算运行时", "intel.compute-runtime"),
)
_DRIVER_LABELS = {"amd_rocm": "AMD ROCm 7.2", "amd_migraphx": "飞牛AI引擎(AMD MIGraphX)",
                  "amd_container_toolkit": "AMD-Container-Toolkit", "nvidia_runtime": "NVIDIA CUDA Runtime",
                  "nvidia_container_toolkit": "NVIDIA Container Toolkit", "cuda": "CUDA 工具库",
                  "openvino": "Intel OpenVINO", "intel_compute": "Intel 计算运行时"}


# ------------------------------------------------------------------ CPU
# ARM CPU part → 人类可读名称（只列 NAS/嵌入式常见款；未知则用 implementer+part）
_ARM_IMPLEMENTER = {0x41: "ARM", 0x53: "Samsung", 0x4D: "Motorola", 0x51: "Qualcomm", 0x56: "Marvell",
                    0x61: "Apple", 0x69: "Intel", 0x4E: "Nvidia", 0x48: "HiSilicon"}
_ARM_PARTS = {
    (0x41, 0xD03): "Cortex-A53", (0x41, 0xD04): "Cortex-A35", (0x41, 0xD05): "Cortex-A55", (0x41, 0xD07): "Cortex-A57",
    (0x41, 0xD08): "Cortex-A72", (0x41, 0xD09): "Cortex-A73", (0x41, 0xD0A): "Cortex-A75", (0x41, 0xD0B): "Cortex-A76",
    (0x41, 0xD4D): "Cortex-A510", (0x41, 0xD4E): "Cortex-A520", (0x41, 0xD41): "Cortex-A78", (0x41, 0xD4B): "Cortex-A78C",
    (0x41, 0xD4C): "Neoverse V1", (0x41, 0xD4F): "Neoverse V2", (0x41, 0xD44): "Cortex-X2", (0x41, 0xD4E): "Cortex-X3",
    (0x53, 0x001): "Exynos M1/M3", (0x53, 0x002): "Exynos M4/M5",
    (0x51, 0x001): "Kryo 2xx Gold", (0x51, 0x800): "Kryo 2xx Silver",
    (0x4E, 0x004): "Denver 2 / Carmel", (0x48, 0xD01): "Cortex-A72 (HiSilicon)",
}


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _cpu() -> dict:
    info = {"vendor": "unknown", "model": "unknown", "cores": 0, "threads": 0,
            "avx2": False, "avx512": False, "neon": False, "dotprod": False, "sve": False, "flags": ""}
    txt = _read("/proc/cpuinfo")
    if not txt:
        # 非 Linux / 受限环境：退化为 uname
        info["model"] = os.uname().machine
        return info
    # x86: model name / vendor_id / flags；ARM: Features / CPU implementer / CPU part / Hardware|Model
    models = re.findall(r"^model name\s*:\s*(.+)$", txt, re.M)
    vendors = re.findall(r"^vendor_id\s*:\s*(.+)$", txt, re.M)
    flags = re.findall(r"^flags\s*:\s*(.+)$", txt, re.M)
    features = re.findall(r"^Features\s*:\s*(.+)$", txt, re.M)
    impl = re.findall(r"^CPU implementer\s*:\s*(0x[0-9a-fA-F]+)", txt, re.M)
    part = re.findall(r"^CPU part\s*:\s*(0x[0-9a-fA-F]+)", txt, re.M)
    hardware = re.findall(r"^(?:Hardware|Model)\s*:\s*(.+)$", txt, re.M)
    n_proc = len(re.findall(r"^processor\s*:", txt, re.M))
    info["threads"] = n_proc or len(models) or len(flags)
    phys = set(re.findall(r"^physical id\s*:\s*(\d+)", txt, re.M))
    cores_per = re.findall(r"^cpu cores\s*:\s*(\d+)", txt, re.M)
    info["cores"] = (len(phys) * int(cores_per[0])) if (phys and cores_per) else info["threads"]
    if models:
        info["model"] = models[0].strip()
    elif impl and part:
        try:
            name = _ARM_PARTS.get((int(impl[0], 16), int(part[0], 16)))
        except ValueError:
            name = None
        if not name:
            name = "%s %s" % (_ARM_IMPLEMENTER.get(int(impl[0], 16), "ARM"), part[0])
        # 开发板名（rk3588 / 树莓派）比核心名更能说明设备
        board = hardware[0].strip() if hardware else ""
        info["model"] = (board + " · " + name) if board and board.lower() not in name.lower() else name
        info["vendor"] = _ARM_IMPLEMENTER.get(int(impl[0], 16), "arm").lower()
    elif hardware:
        info["model"] = hardware[0].strip()
    if vendors:
        v = vendors[0].strip().lower()
        info["vendor"] = "amd" if "authenticamd" in v else ("intel" if "genuineintel" in v else v)
    if info["vendor"] == "unknown" and info["model"] != "unknown":
        m = info["model"].lower()
        info["vendor"] = ("amd" if "amd" in m or "ryzen" in m else "intel" if "intel" in m or "xeon" in m
                           else "rockchip" if "rk" in m else "broadcom" if "bcm" in m else info["vendor"])
    fl = (flags[0] if flags else "").split() + (features[0] if features else "").lower().split()
    info["avx2"] = "avx2" in fl
    info["avx512"] = any(x.startswith("avx512") for x in fl)
    info["neon"] = "neon" in fl or "asimd" in fl
    info["dotprod"] = "asimddp" in fl or "i8mm" in fl
    info["sve"] = any(x.startswith("sve") for x in fl)
    info["flags"] = " ".join(x for x in fl if x.startswith(("avx", "sse4", "fma", "asimd", "sve", "neon", "dotprod", "i8mm")))
    return info


# ------------------------------------------------------------------ 平台
def _libc_version() -> str:
    """glibc 版本（纯标准库）；musl 返 'musl'；拿不到返 ''。"""
    try:
        v = os.confstr("CS_GNU_LIBC_VERSION")  # 'glibc 2.36'
        if v:
            return v.split()[-1]
    except (ValueError, OSError, AttributeError):
        pass
    try:
        v = os.confstr("CS_GNU_LIBPTHREAD_VERSION")
        if v and "musl" in v.lower():
            return "musl"
    except (ValueError, OSError, AttributeError):
        pass
    # 受限容器里可能拿不到：看 ld 文件名
    for pat in ("/lib/ld-musl-*.so*", "/lib/*/ld-musl-*.so*", "/lib64/ld-linux-*.so*", "/lib/*/ld-linux-*.so*"):
        m = glob.glob(pat)
        if m and "musl" in m[0]:
            return "musl"
    return ""


def _libc_tup(ver: str) -> tuple:
    """'2.36' → (2, 36)，便于比较。"""
    try:
        return tuple(int(x) for x in ver.split(".")[:2])  # type: ignore[return-value]
    except ValueError:
        return (0, 0)


_ARCH_NORM = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64",
              "armv7l": "armv7", "armv6l": "armv6", "armv8l": "armv7", "i686": "i686", "i386": "i686",
              "riscv64": "riscv64", "loongarch64": "loongarch64", "ppc64le": "ppc64le", "s390x": "s390x"}


def _platform() -> dict:
    machine = os.uname().machine.lower()
    osr = dict(re.findall(r'^(\w+)="?([^"\n]*)', _read("/etc/os-release"), re.M))
    # VM / 容器特征（只读，不依赖 systemd-detect-virt）
    virt = ""
    for name, pat in (("vmware", r"VMware"), ("kvm", r"KVM"), ("qemu", r"QEMU"), ("virtualbox", r"VirtualBox"),
                      ("hyperv", r"Microsoft"), ("xen", r"Xen"), ("bhyve", r"BHYVE")):
        if re.search(pat, _read("/sys/class/dmi/id/sys_vendor") + _read("/sys/class/dmi/id/product_name") + _read("/sys/hypervisor/type"), re.I):
            virt = name
            break
    if not virt and (os.path.exists("/proc/xen") or os.path.exists("/proc/vz")):
        virt = "xen" if os.path.exists("/proc/xen") else "openvz"
    container = ""
    if os.path.exists("/.dockerenv"):
        container = "docker"
    elif os.environ.get("TRIM_APP_ID") or os.path.exists("/appvar"):
        container = "lzcapp"  # 懒猫微服应用容器（本开发机）
    elif _read("/proc/1/cgroup").startswith("lxc"):
        container = "lxc"
    return {"arch": _ARCH_NORM.get(machine, machine), "machine": machine, "libc": _libc_version(),
            "distro": osr.get("PRETTY_NAME", ""), "virt": virt, "container": container,
            "kernel": os.uname().release}


# ------------------------------------------------------------------ 内存
def _mem_mb() -> int:
    try:
        with open("/proc/meminfo", "r") as f:
            m = re.search(r"^MemTotal:\s+(\d+)", f.read(), re.M)
            return int(m.group(1)) // 1024 if m else 0
    except OSError:
        return 0


# ------------------------------------------------------------------ GPU / NPU
def _node_access(path: str) -> dict:
    """节点可访问性 + 不可访问原因（owner/group/mode + 当前用户是否在组）。"""
    out = {"accessible": False, "reason": "", "owner": "", "group": "", "mode": ""}
    try:
        st = os.stat(path)
    except OSError:
        out["reason"] = "节点不存在"
        return out
    out["mode"] = oct(st.st_mode & 0o7777)[2:]
    try:
        out["owner"] = pwd.getpwuid(st.st_uid).pw_name
    except (KeyError, OSError):
        out["owner"] = str(st.st_uid)
    try:
        import grp
        out["group"] = grp.getgrgid(st.st_gid).gr_name
    except (KeyError, OSError, ImportError):
        out["group"] = str(st.st_gid)
    if not os.path.exists(path):
        out["reason"] = "节点不存在"
        return out
    try:
        if os.access(path, os.R_OK | os.W_OK):
            out["accessible"] = True
            return out
    except OSError:
        pass
    # 给出可执行的原因描述
    in_group = out["group"] in _user_groups()
    if os.geteuid() == 0:
        out["reason"] = "root 可访问（应用以非 root 运行时不继承）"
    elif in_group:
        out["reason"] = "已在 %s 组但仍无 rw 权限（mode %s）" % (out["group"], out["mode"])
    else:
        out["reason"] = "权限 %s %s:%s，当前用户不在 %s 组" % (out["mode"], out["owner"], out["group"], out["group"])
    return out


def _user_groups() -> set:
    names = set()
    try:
        for g in os.getgroups():
            try:
                import grp
                names.add(grp.getgrgid(g).gr_name)
            except (KeyError, ImportError):
                pass
    except OSError:
        pass
    return names


def _accessible(path: str) -> bool:
    return _node_access(path)["accessible"]


_NPU_DRIVERS = {"amdxdna": "AMD Ryzen AI (XDNA)", "intel_vsec": "Intel NPU", "rknpu": "Rockchip NPU",
                "galcore": "NXP NPU", "qcom_iris": "Qualcomm NPU"}


def _npu_kind(node: str) -> str:
    """从 sysfs uevent 读加速器驱动名；拿不到则按节点名猜。"""
    base = os.path.basename(node)
    for p in ("/sys/class/accel/%s/device/uevent" % base, "/sys/class/accel/%s/device/driver" % base):
        txt = _read(p)
        m = re.search(r"DRIVER=(\S+)", txt)
        if m:
            return _NPU_DRIVERS.get(m.group(1), m.group(1))
        if txt and os.path.isdir(p):
            return _NPU_DRIVERS.get(os.path.basename(txt.strip()), os.path.basename(txt.strip()))
    if "rknpu" in base:
        return _NPU_DRIVERS["rknpu"]
    return "unknown"


def _gpu() -> list:
    gpus = []
    seen = set()
    # /dev/dri/renderD*：用 sysfs vendor 区分厂商
    for card in glob.glob("/sys/class/drm/renderD*/device/vendor"):
        name = card.split("/device/")[0].split("/")[-1]
        node = "/dev/dri/" + name
        if node in seen:
            continue
        seen.add(node)
        vendor = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}.get(_read(card).strip(), "unknown")
        drv = _drm_name(name)
        # virtio-pci = 虚拟机 virtio-gpu，宿主 GPU 透传不暴露计算能力
        if drv.startswith("virtio"):
            vendor = "virtio"
        acc = _node_access(node)
        gpus.append({"vendor": vendor, "name": drv or name, "device": node, "kind": "gpu",
                     "accessible": acc["accessible"], "reason": acc["reason"],
                     "owner": acc["owner"], "group": acc["group"], "mode": acc["mode"]})
    # 无 sysfs 信息时退化为按节点存在性（老内核 / 容器内）
    if not gpus:
        for vendor, nodes in (("amd", ["/dev/kfd"]), ("intel", glob.glob("/dev/dri/renderD*")), ("nvidia", glob.glob("/dev/nvidia*"))):
            for n in nodes:
                if os.path.exists(n) and n not in seen:
                    seen.add(n)
                    acc = _node_access(n)
                    gpus.append({"vendor": vendor, "name": "", "device": n, "kind": "gpu",
                                 "accessible": acc["accessible"], "reason": acc["reason"],
                                 "owner": acc["owner"], "group": acc["group"], "mode": acc["mode"]})
                    break
    # ROCm 计算节点（存在但无驱动时 /dev/kfd 不会出现）
    if os.path.exists("/dev/kfd") and "/dev/kfd" not in seen:
        acc = _node_access("/dev/kfd")
        gpus.append({"vendor": "amd", "name": "kfd (ROCm compute)", "device": "/dev/kfd", "kind": "compute",
                     "accessible": acc["accessible"], "reason": acc["reason"],
                     "owner": acc["owner"], "group": acc["group"], "mode": acc["mode"]})
    for n in glob.glob("/dev/nvidia[0-9]*"):
        if n in seen:
            continue
        acc = _node_access(n)
        gpus.append({"vendor": "nvidia", "name": os.path.basename(n), "device": n, "kind": "gpu",
                     "accessible": acc["accessible"], "reason": acc["reason"],
                     "owner": acc["owner"], "group": acc["group"], "mode": acc["mode"]})
        break
    # NPU / 加速器：Intel NPU、AMD Ryzen AI、Rockchip、Qualcomm
    for n in glob.glob("/dev/accel/accel*") + glob.glob("/dev/accel[0-9]*") + glob.glob("/dev/rknpu*"):
        if n in seen:
            continue
        seen.add(n)
        acc = _node_access(n)
        gpus.append({"vendor": "unknown", "name": _npu_kind(n), "device": n, "kind": "npu",
                     "accessible": acc["accessible"], "reason": acc["reason"],
                     "owner": acc["owner"], "group": acc["group"], "mode": acc["mode"]})
    return gpus


def _drm_name(render: str) -> str:
    for p in ("/sys/class/drm/%s/device/uevent" % render,):
        try:
            with open(p, "r") as f:
                m = re.search(r"DRIVER=(\S+)", f.read())
                if m:
                    return m.group(1)
        except OSError:
            pass
    return ""


# ------------------------------------------------------------------ 驱动包
def _dpkg() -> list:
    """)-> [(name, version)]，只保留 AI 相关包。"""
    if not shutil.which("dpkg"):
        return []
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Status}\n"],
                           capture_output=True, text=True, timeout=_DPKG_TIMEOUT)
    except (subprocess.SubprocessError, OSError):
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or "installed" not in parts[2]:
            continue
        for key, pat, _label, _pkg in _DRIVER_PATTERNS:
            if pat.search(parts[0]):
                out.append((key, parts[0], parts[1]))
                break
    return out


def _opencv() -> bool:
    return any(ctypes.util.find_library(n) for n in ("opencv_core", "opencv_imgproc", "opencv_imgcodecs"))


def _ai_engine() -> dict:
    sock = "/var/run/ai_manager_system.sock"
    return {"installed": os.path.exists("/usr/trim/bin/ai_manager") or os.path.exists(sock),
            "socket": sock, "socket_accessible": _accessible(sock),
            "note": "飞牛 AI 引擎仅供系统组件调用，第三方应用不可直连" if os.path.exists(sock) else ""}


# ------------------------------------------------------------------ 汇总
def device_profile() -> dict:
    """结构化设备画像（纯只读，可随时调用）。"""
    cpu = _cpu()
    gpus = _gpu()
    drivers = _dpkg()
    drv = {}
    for key, pkg, ver in drivers:
        d = drv.setdefault(key, {"installed": [], "version": ""})
        d["installed"].append(pkg)
        d["version"] = ver
    # 全部驱动清单（含未装），供 UI 展示与安装引导
    catalog = []
    for key, _pat, label, pkg in _DRIVER_PATTERNS:
        d = drv.get(key)
        catalog.append({"id": key, "label": label, "appcenter_pkg": pkg,
                        "installed": bool(d), "version": (d or {}).get("version", ""),
                        "packages": (d or {}).get("installed", [])})
    libopencv = _opencv()
    plat = _platform()
    libc_t = _libc_tup(plat.get("libc", ""))
    # 低内存设备（<2GB）单独标出：影响 OCR 线程数与大模型可行性
    mem = _mem_mb()
    low_mem = bool(mem) and mem < 2048
    # 推荐主路线
    has_gpu = any(g["accessible"] for g in gpus if g["kind"] in ("gpu", "compute"))
    intel_gpu = any(g["vendor"] == "intel" and g["kind"] == "gpu" for g in gpus)
    amd_compute = any(g["vendor"] == "amd" and g["kind"] == "compute" for g in gpus)
    nvidia = any(g["vendor"] == "nvidia" for g in gpus)
    if not has_gpu:
        tier = "cpu"
    elif nvidia:
        tier = "nvidia"
    elif amd_compute:
        tier = "amd"
    elif intel_gpu:
        tier = "intel"
    else:
        tier = "cpu"
    return {
        "cpu": cpu, "mem_mb": mem, "gpus": gpus, "tier": tier, "low_memory": low_mem,
        "drivers": drv, "driver_catalog": catalog,
        "virtualized": any(g["vendor"] == "virtio" for g in gpus) or plat.get("virt") == "yes",
        "libs": {"opencv": libopencv,
                 "onnxruntime": bool(ctypes.util.find_library("onnxruntime")),
                 "tesseract": bool(shutil.which("tesseract")),
                 "python": "%d.%d" % (sys.version_info[0], sys.version_info[1])},
        "ai_engine": _ai_engine(),
        # 平台（供依赖资产选型：arch / glibc / 指令集 / 内核 / 容器环境）
        "arch": plat.get("arch") or os.uname().machine,
        "machine": plat.get("machine", ""),
        "libc_version": libc_t,
        "libc": plat.get("libc", ""),
        "distro": plat.get("distro", ""),
        "kernel": plat.get("kernel", ""),
        "container": plat.get("container", ""),
        "cpu_flags": list(cpu.get("flags", [])),
    }


# ------------------------------------------------------------------ 推荐矩阵
# 每条：id, 适用 tier 列表, OCR 路线, 向量化路线, 需要的驱动 key, 说明
_MATRIX = [
    {"id": "nvidia", "tiers": ["nvidia"], "ocr": "ai_engine", "embed": "ai_engine",
     "drivers": ["nvidia_runtime", "cuda"],
     "why": "检测到 NVIDIA 设备：飞牛 AI 引擎可走 CUDA 后端，吞吐最高"},
    {"id": "amd", "tiers": ["amd"], "ocr": "ai_engine", "embed": "ai_engine",
     "drivers": ["amd_rocm", "amd_migraphx"],
     "why": "检测到 /dev/kfd 可用：飞牛 AI 引擎可走 MIGraphX 后端"},
    {"id": "intel", "tiers": ["intel"], "ocr": "openvino", "embed": "openvino",
     "drivers": ["openvino", "intel_compute"],
     "why": "检测到 Intel 核显：可用 OpenVINO 在 GPU 上跑 PP-OCR"},
    {"id": "cpu", "tiers": ["cpu"], "ocr": "paddle_json", "embed": "remote",
     "drivers": [],
     "why": "无可用 GPU：走 CPU 版 PaddleOCR-json（%s，AVX2 %s），向量化建议远端服务"},
]


def ai_pick_asset(name: str, profile: dict) -> tuple:
    """软依赖 ai_deps.pick_asset（避免循环导入；拿不到则视为可用）。"""
    try:
        from . import ai_deps  # type: ignore[no-redef]
        return ai_deps.pick_asset(name, profile)
    except Exception:  # noqa: BLE001
        return {"id": "unknown"}, ""


def recommend(profile: dict) -> dict:
    """按设备画像给出路线建议。返回 {tier, route, missing_drivers, notes}。"""
    tier = profile.get("tier", "cpu")
    arch = profile.get("arch", "x86_64")
    libs = profile.get("libs", {})
    route = dict(next((m for m in _MATRIX if tier in m["tiers"]), _MATRIX[-1]))
    # ---- 按架构修正 CPU 路线：PaddleOCR-json 只有 x86-64 预编译 ----
    if tier == "cpu":
        _asset, why = ai_pick_asset("paddleocr-json", profile)
        if _asset:
            route["ocr"] = "paddle_json"
        elif libs.get("tesseract"):
            route["ocr"] = "tesseract"
            route["why"] = "本机不宜用 PaddleOCR-json（%s）；系统已有 tesseract，走 tesseract（%s，NEON %s）" % (
                why, profile.get("cpu", {}).get("model", "unknown"), "✓" if profile.get("cpu", {}).get("neon") else "✗")
        else:
            route["ocr"] = "remote"
            route["why"] = "本机不宜用 PaddleOCR-json（%s）；OCR 走远端服务，或在应用中心安装 tesseract" % why
    missing = []
    for key in route["drivers"]:
        if key not in profile.get("drivers", {}):
            missing.append(key)
    cpu = profile.get("cpu", {})
    why = route["why"]
    if "%s" in why:
        why = why % (cpu.get("model", "unknown"), "✓" if cpu.get("avx2") else "✗")
    route["why"] = why
    # 任何 tier 下，若已经配了远端服务，优先沿用
    notes = []
    if tier == "cpu" and arch == "x86_64" and not libs.get("onnxruntime") and not libs.get("tesseract"):
        notes.append("本机无 onnxruntime / tesseract：本地 OCR 需安装用户态包 PaddleOCR-json（约 100MB，解压即用）")
    if libs.get("opencv") and arch == "x86_64":
        notes.append("系统已有 OpenCV，PaddleOCR-json 可直接复用图像解码")
    if profile.get("virtualized"):
        notes.append("本机运行在虚拟机中（virtio-gpu），宿主 GPU 不透传计算能力，GPU 加速路线不可用")
    if profile.get("low_memory"):
        notes.append("内存不足 2GB：OCR 线程数自动降为 1，大模型向量化建议走远端")
    if arch != "x86_64":
        notes.append("%s 设备：PaddleOCR-json 不可用；可选 ① 应用中心装 tesseract ② 配置远端 OCR 服务" % arch)
    return {"tier": tier, "route": route, "missing_drivers": missing, "why": why, "notes": notes,
            "arch": arch}


if __name__ == "__main__":
    import json
    p = device_profile()
    print(json.dumps({"profile": p, "recommend": recommend(p)}, ensure_ascii=False, indent=2))
