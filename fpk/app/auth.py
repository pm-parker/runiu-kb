#!/usr/bin/env python3
"""儒牛知识库 · 认证层（纯标准库）。

对齐喵喵知识库认证语义：Bearer token 或飞牛应用间委托头。
飞牛侧认证来源（按优先级）：
1. X-Trim-Userid / X-Trim-Uid 头（飞牛统一网关注入，标识当前用户）
2. Authorization: Bearer <token>（API token，存 api_tokens 表，供远端接入/CLI/MCP）
两者任一通过即放行；个人单用户阶段 uid 仅做标识不做权限隔离。
"""
import secrets

from database import Database


def issue_token(db: Database, label: str = "") -> str:
    """签发新 API token（32 字节 hex）。"""
    token = secrets.token_hex(32)
    db.create_token(token, label)
    return token


def check_auth(db: Database, headers) -> tuple:
    """返回 (ok, uid, reason)。headers: dict-like（小写键）。"""
    # 飞牛网关用户标识
    uid_raw = headers.get("x-trim-userid") or headers.get("x-trim-uid") or ""
    uid = None
    if uid_raw:
        try:
            uid = int(uid_raw)
        except ValueError:
            uid = None

    # Bearer token
    auth = headers.get("authorization") or ""
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if token and db.token_valid(token):
        return True, uid if uid is not None else 0, ""

    if uid is not None:
        return True, uid, ""

    return False, None, "缺少 Authorization: Bearer <token> 或飞牛用户标识"


def ensure_default_token(db: Database) -> str:
    """首次启动签发一个默认 token（label='default'），供远端接入/CLI/MCP 使用。"""
    tokens = db.list_tokens()
    if tokens:
        return tokens[0]["token"]
    return issue_token(db, "default")