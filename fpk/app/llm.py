"""OpenAI 兼容 chat/completions 客户端（纯标准库）。

设计对齐 embedder.py：
- 配置存 settings 表：llm_base_url / llm_model / llm_api_key
- 调用 OpenAI 兼容 /v1/chat/completions（懒猫喵喵、飞牛 AI、任意兼容端点均可）
- 未配置时 configured() 返回 False，调用方（event_distill）回落词频统计摘要
- 隐私边界：调用方只送元数据（动作分布/检索词/对象引用/时间），不送文档正文
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 30


class LlmError(RuntimeError):
    pass


def configured(settings_get) -> bool:
    """是否已配置远端 LLM。"""
    return bool(settings_get("llm_base_url")) and bool(settings_get("llm_model"))


def active_model(settings_get) -> str:
    return settings_get("llm_model") or ""


def _headers(settings_get) -> dict:
    h = {"Content-Type": "application/json"}
    key = settings_get("llm_api_key") or ""
    if key:
        h["Authorization"] = "Bearer %s" % key
    return h


def chat(messages: list, settings_get, timeout: int = DEFAULT_TIMEOUT,
         max_tokens: int = 400, temperature: float = 0.3) -> str:
    """单轮补全。返回助手回复文本；失败抛 LlmError。"""
    base = (settings_get("llm_base_url") or "").rstrip("/")
    model = settings_get("llm_model") or ""
    if not base or not model:
        raise LlmError("未配置远端 LLM（llm_base_url / llm_model）")
    body = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }).encode("utf-8")
    req = urllib.request.Request(base + "/v1/chat/completions", data=body,
                                 headers=_headers(settings_get), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise LlmError("LLM 请求失败 HTTP %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:200])) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise LlmError("LLM 请求失败：%r" % e) from e
    try:
        content = obj["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise LlmError("LLM 返回格式异常（choices[0].message.content 缺失）") from e
    if not isinstance(content, str):
        raise LlmError("LLM 返回格式异常（content 非字符串）")
    return content.strip()


def ping(settings_get, timeout: int = 15) -> dict:
    """连通性测试。返回 {ok, error, model, latency_ms, sample}。"""
    model = active_model(settings_get)
    t0 = time.time()
    try:
        out = chat([{"role": "user", "content": "请只回复两个字：连通"}], settings_get,
                   timeout=timeout, max_tokens=16)
        return {"ok": True, "error": "", "model": model,
                "latency_ms": int((time.time() - t0) * 1000), "sample": out[:60]}
    except LlmError as e:
        return {"ok": False, "error": str(e), "model": model,
                "latency_ms": int((time.time() - t0) * 1000), "sample": ""}
