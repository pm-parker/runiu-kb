#!/usr/bin/env python3
"""儒牛知识库 · 设备感知（纯标准库，零特权）。

采集本机硬件与飞牛 AI 相关依赖现状，供「AI 能力中心」做路线推荐：

- CPU：型号 / 核数 / AVX2 / AVX512（/proc/cpuinfo flags）
- 内存：总容量（/proc/meminfo）
- GPU：设备节点存在性与可访问性（/dev/dri/renderD*、/dev/kfd、/dev/nvidia*、/dev/accel/*）
- 飞牛 AI 引擎与驱动包：dpkg -l 过滤 amd.rocm|migraphx|nvidia|cuda|openvino|intel.*
  （只列包名与版本，不依赖 root；dpkg 不存在时返回 unknown）
- 运行库：OpenCV .so 是否在系统路径（ctypes.util.find_library）；onnxruntime / tesseract 有无

全部只读，失败降级为 unknown，绝不抛异常到调用方。
"""
import ctypes.util
import glob
import os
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
def _cpu() -> dict:
    info = {"vendor": "unknown", "model": "unknown", "cores": 0, "threads": 0,
            "avx2": False, "avx512": False, "flags": ""}
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return info
    models = re.findall(r"^model name\s*:\s*(.+)$", txt, re.M)
    vendors = re.findall(r"^vendor_id\s*:\s*(.+)$", txt, re.M)
    flags = re.findall(r"^flags\s*:\s*(.+)$", txt, re.M)
    info["threads"] = len(models) or len(flags)
    phys = set(re.findall(r"^physical id\s*:\s*(\d+)", txt, re.M))
    cores_per = re.findall(r"^cpu cores\s*:\s*(\d+)", txt, re.M)
    info["cores"] = (len(phys) * int(cores_per[0])) if (phys and cores_per) else info["threads"]
    if models:
        info["model"] = models[0].strip()
    if vendors:
        v = vendors[0].strip().lower()
        info["vendor"] = "amd" if "authenticamd" in v else ("intel" if "genuineintel" in v else v)
    if not vendors and info["model"] != "unknown":
        m = info["model"].lower()
        info["vendor"] = "amd" if "amd" in m else ("intel" if "intel" in m else info["vendor"])
    fl = (flags[0] if flags else "").split()
    info["avx2"] = "avx2" in fl
    info["avx512"] = any(x.startswith("avx512") for x in fl)
    info["flags"] = " ".join(x for x in fl if x.startswith(("avx", "sse4", "fma")))
    return info


# ------------------------------------------------------------------ 内存
def _mem_mb() -> int:
    try:
        with open("/proc/meminfo", "r") as f:
            m = re.search(r"^MemTotal:\s+(\d+)", f.read(), re.M)
            return int(m.group(1)) // 1024 if m else 0
    except OSError:
        return 0


# ------------------------------------------------------------------ GPU
def _accessible(path: str) -> bool:
    try:
        return os.access(path, os.R_OK | os.W_OK)
    except OSError:
        return False


def _gpu() -> list:
    gpus = []
    # 先按厂商归类设备节点
    vendor_nodes = {
        "amd": ["/dev/kfd"] + glob.glob("/dev/dri/renderD*"),
        "intel": glob.glob("/dev/dri/renderD*"),
        "nvidia": glob.glob("/dev/nvidia*") + glob.glob("/dev/dri/renderD*"),
    }
    # 用 sysfs 区分 /dev/dri/renderD* 归属（vendor 字符串）
    dri_vendor = {}
    for card in glob.glob("/sys/class/drm/renderD*/device/vendor"):
        try:
            with open(card, "r") as f:
                v = f.read().strip()
            dri_vendor[card.split("/device/")[0].split("/")[-1]] = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}.get(v, "unknown")
        except OSError:
            pass
    for name, vendor in dri_vendor.items():
        node = "/dev/dri/" + name
        drv = _drm_name(name)
        # virtio-pci = 虚拟机 virtio-gpu，宿主 GPU 透传不暴露计算能力
        if drv.startswith("virtio"):
            vendor = "virtio"
        gpus.append({"vendor": vendor, "name": drv, "device": node,
                     "accessible": _accessible(node), "kind": "gpu"})
    if not gpus:
        # 无 sysfs 信息时退化为按节点存在性
        for vendor, nodes in vendor_nodes.items():
            for n in nodes:
                if os.path.exists(n):
                    gpus.append({"vendor": vendor, "name": "", "device": n, "accessible": _accessible(n), "kind": "gpu"})
                    break
    if os.path.exists("/dev/kfd"):
        gpus.append({"vendor": "amd", "name": "kfd (ROCm compute)", "device": "/dev/kfd",
                     "accessible": _accessible("/dev/kfd"), "kind": "compute"})
    for n in glob.glob("/dev/nvidia[0-9]*"):
        gpus.append({"vendor": "nvidia", "name": os.path.basename(n), "device": n, "accessible": _accessible(n), "kind": "gpu"})
        break
    # NPU / 加速器（Intel NPU、Qualcomm 等）
    for n in glob.glob("/dev/accel/*") + glob.glob("/dev/accel*"):
        gpus.append({"vendor": "unknown", "name": os.path.basename(n), "device": n, "accessible": _accessible(n), "kind": "npu"})
        break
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
        "cpu": cpu, "mem_mb": _mem_mb(), "gpus": gpus, "tier": tier,
        "drivers": drv, "driver_catalog": catalog,
        "virtualized": any(g["vendor"] == "virtio" for g in gpus),
        "libs": {"opencv": libopencv,
                 "onnxruntime": bool(ctypes.util.find_library("onnxruntime")),
                 "tesseract": bool(shutil.which("tesseract")),
                 "python": "%d.%d" % (sys.version_info[0], sys.version_info[1])},
        "ai_engine": _ai_engine(),
        "arch": os.uname().machine,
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


def recommend(profile: dict) -> dict:
    """按设备画像给出路线建议。返回 {tier, route, missing_drivers, notes}。"""
    tier = profile.get("tier", "cpu")
    route = dict(next((m for m in _MATRIX if tier in m["tiers"]), _MATRIX[-1]))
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
    libs = profile.get("libs", {})
    if not libs.get("onnxruntime") and not libs.get("tesseract"):
        notes.append("本机无 onnxruntime / tesseract：本地 OCR 需安装用户态包 PaddleOCR-json（约 100MB，解压即用）")
    if libs.get("opencv"):
        notes.append("系统已有 OpenCV，PaddleOCR-json 可直接复用图像解码")
    if profile.get("virtualized"):
        notes.append("本机运行在虚拟机中（virtio-gpu），宿主 GPU 不透传计算能力，GPU 加速路线不可用")
    return {"tier": tier, "route": route, "missing_drivers": missing, "why": why, "notes": notes}


if __name__ == "__main__":
    import json
    p = device_profile()
    print(json.dumps({"profile": p, "recommend": recommend(p)}, ensure_ascii=False, indent=2))
