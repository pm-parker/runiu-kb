#!/usr/bin/env python3
"""儒牛知识库 · 向量嵌入（远端接入，纯标准库 urllib）。

用户要求④：支持从远端接入 embedding。
- 配置存 settings 表：embed_base_url / embed_model / embed_api_key / embed_dim
- 调用 OpenAI 兼容 /v1/embeddings 接口（懒猫喵喵、飞牛 AI、任意兼容端点均可）
- 未配置时语义检索降级为纯 FTS5（不阻塞主流程）
- 批量嵌入：一次请求多条文本，减少往返
"""
import json
import os
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 30.0
BATCH_SIZE = 16


class EmbedError(Exception):
    pass


def configured(settings_get) -> bool:
    """是否已配置远端 embedding。"""
    return bool(settings_get("embed_base_url")) and bool(settings_get("embed_model"))


def _headers(settings_get) -> dict:
    h = {"Content-Type": "application/json"}
    key = settings_get("embed_api_key") or ""
    if key:
        h["Authorization"] = "Bearer %s" % key
    return h


def embed_texts(texts: list, settings_get) -> list:
    """批量嵌入。返回 list[list[float]]，与输入一一对应。失败抛 EmbedError。"""
    base = (settings_get("embed_base_url") or "").rstrip("/")
    model = settings_get("embed_model") or ""
    if not base or not model:
        raise EmbedError("未配置远端 embedding（embed_base_url / embed_model）")
    if not texts:
        return []
    body = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(base + "/v1/embeddings", data=body, headers=_headers(settings_get), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise EmbedError("embedding 请求失败 HTTP %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:200])) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise EmbedError("embedding 请求失败：%r" % e) from e
    data = obj.get("data") or []
    # 按 index 排序保证与输入对应
    data = sorted(data, key=lambda d: d.get("index", 0))
    out = []
    for d in data:
        vec = d.get("embedding")
        if not isinstance(vec, list):
            raise EmbedError("embedding 返回格式异常（data[].embedding 缺失）")
        out.append([float(x) for x in vec])
    if len(out) != len(texts):
        raise EmbedError("embedding 返回条数 %d ≠ 请求条数 %d" % (len(out), len(texts)))
    return out


def embed_one(text: str, settings_get) -> list:
    return embed_texts([text], settings_get)[0]


def cosine(a: list, b: list) -> float:
    """余弦相似度。维度不一致返回 0。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def test_connection(settings_get) -> dict:
    """连通性测试：嵌入一条短文本，返回 {ok, dim, error}。"""
    try:
        vec = embed_one("儒牛知识库连通性测试", settings_get)
        return {"ok": True, "dim": len(vec), "error": ""}
    except EmbedError as e:
        return {"ok": False, "dim": 0, "error": str(e)}