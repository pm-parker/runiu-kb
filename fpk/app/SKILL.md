# 儒牛知识库 Skill

> 飞牛 fnOS 原生知识库应用。让 AI agent 能发现并调用知识库能力（检索/上传/管理）。

## 能力

- **kb.search**：全文检索（FTS5）+ 可选语义检索
- **kb.list_collections**：列出知识库
- **kb.list_documents**：列出文档
- **kb.get_document**：文档详情 + 分块预览
- **kb.add_document**：上传文档
- **kb.health**：服务健康 + 统计

## 接入方式

### 1. MCP server（stdio）

```bash
# 飞牛应用目录内
python3 /vol1/@appcenter/runiu-kb/mcp.py
```

环境变量：
- `TRIM_APPDEST`：包目录（默认自动探测）
- `TRIM_PKGVAR`：数据目录
- `RUNIUKB_TOKEN`：Bearer token（可选，自动签发默认 token）

### 2. CLI

```bash
# 服务健康
python3 /vol1/@appcenter/runiu-kb/cli.py health

# 知识库列表
python3 /vol1/@appcenter/runiu-kb/cli.py collections

# 检索
python3 /vol1/@appcenter/runiu-kb/cli.py search "检索词" --limit 10

# 上传文档
python3 /vol1/@appcenter/runiu-kb/cli.py add /path/to/file.pdf --collection 1
```

### 3. HTTP API（远端接入）

经飞牛统一网关（unix socket）：

```bash
curl --unix-socket /vol1/@appcenter/runiu-kb/app.sock \
  -H "Authorization: Bearer <token>" \
  http://localhost/api/search?q=检索词
```

Token 签发：设置页或 `POST /api/tokens`。

## 认证

- **飞牛网关**：`X-Trim-Userid` 头（同组身份自动放行）
- **Bearer token**：设置页签发，供 CLI / MCP / 远端接入

## 数据目录

`$TRIM_PKGVAR`（飞牛数据卷），默认 `/vol1/@appdata/runiu-kb`。