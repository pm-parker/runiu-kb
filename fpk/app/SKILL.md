# 儒牛知识库 Skill

> 飞牛 fnOS 原生知识库应用。让 AI agent 能发现并调用知识库能力（检索/上传/管理）。

## 能力

- **kb.search**：全文检索（FTS5）+ 可选语义检索；支持运算符 `size:>10MB` / `name:xx` / `extension:pdf` / `category:image` / `-word` 排除 / `OR`，响应含 facets 过滤面 + `knowledge` 知识条目（含原始文件引用）；搜索历史按用户隔离（GET/DELETE /api/search/history）
- **kb.get_document**：文档详情 + 分块（v0.14 起分块带 page/heading 锚）；原文预览 GET /api/documents/:id/raw（PDF/图片 inline）、目录 /toc
- **kb.ask**：RAG 问答——严格依据勾选知识库回答，结论附 [n] 引用角标（编号经真实性校验，指向具体文档分块）；未配置 LLM 或调用失败自动降级为检索摘要模式；kb.ask_history 查问答历史
- **kb.list_collections**：列出知识库
- **kb.list_documents**：列出文档
- **kb.get_document**：文档详情 + 分块预览
- **kb.add_document**：上传文档（支持 PDF/Word/PPT/Excel/EPUB/图片/文本）或传 `url` 抓取单网页入库；**入库后自动提炼**（摘要级知识条目 + 实体 + 共现边）
- **kb.fetch_url**：抓取单个网页正文预览（不入库，默认拦截内网防 SSRF）
- **kb.reparse**：重新解析文档（OCR/解析器变更后重跑，文件保留；提炼同步重跑）
- **kb.list_sources / kb.add_source / kb.scan_source**：多源抓取（`kind=folder` 飞牛授权目录增量同步，`kind=web` 网站同站 BFS 抓取）
- **POST /api/batch/sources**（或 CLI `batch-add`）：批量选多个文件夹/存储池路径一键建源+立即扫描+自动提炼（≤64 个路径）
- **GET /api/knowledge**：知识条目列表（摘要级，含 doc_id/source_ref 关联原始文件）
- **GET /api/kg/graph**：知识图谱视图（节点=实体，边=共现关联，含 weight）
- **GET /api/kg/entity/:id**：实体详情（邻居节点 + 关联原始文档 + 关联知识条目）
- 提炼引擎自动选择：配置了 LLM（settings llmBaseUrl/llmModel）走 LLM 结构化抽取，否则本地启发式（中文 n-gram 频次 + 停用词过滤），任何失败不阻塞入库
- **kb.distill_events**：会话蒸馏——把最近工作事件（检索/阅读/收藏）沉淀为可检索的会话摘要知识；配置 LLM 时生成真摘要（engine=llm:<model>），否则词频统计（engine=events）
- **kb.llm_test**：测试远端 LLM 连通性（智能摘要，OpenAI 兼容 /v1/chat/completions）
- **kb.list_users / kb.list_members / kb.add_member / kb.remove_member**：团队用户与四级权限（reader/editor/admin/owner）
- **kb.list_memories / kb.add_memory / kb.delete_memory**：记忆（fact/preference/note，供 AI 长期引用）
- **kb.list_threads / kb.save_thread**：会话线程（保存多轮对话）
- **kb.report_event**：上报工作事件（统一工作事件层）；内置工具（search/read/write/delete/collect/recall/distill/source_scan）调用后自动上报，无需手动调用；此工具用于补录 Agent 外的工作（线下沟通、文档传递等）
- **kb.feedback**：记忆使用反馈（是否被采用/是否有帮助）；`experiment` 字段支持 ±记忆对照实验，服务端自动聚合 有效复用率（adopt_rate）与 有助率（helpful_rate）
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

# 检索（响应含 knowledge 知识条目 + facets）
python3 /vol1/@appcenter/runiu-kb/cli.py search "检索词" --limit 10

# RAG 问答（严格依据知识库回答，结论附 [n] 引用角标）
python3 /vol1/@appcenter/runiu-kb/cli.py ask "这两份方案在定价上的差异？" --collection 1 --collection 2
python3 /vol1/@appcenter/runiu-kb/cli.py ask-history --limit 5

# 只看提炼的知识条目 / 知识图谱
python3 /vol1/@appcenter/runiu-kb/cli.py knowledge --collection 1

# 会话蒸馏（工作事件 → 摘要知识）与 LLM 连通测试
python3 /vol1/@appcenter/runiu-kb/cli.py distill-events
python3 /vol1/@appcenter/runiu-kb/cli.py llm-test
python3 /vol1/@appcenter/runiu-kb/cli.py kg --collection 1
python3 /vol1/@appcenter/runiu-kb/cli.py kg --entity 42        # 实体详情（邻居+原文档+知识）

# 批量选择多个文件夹/存储池目录一键建源+扫描+提炼
python3 /vol1/@appcenter/runiu-kb/cli.py batch-add /vol1/1000/文档 /vol1/1000/照片说明 --collection 1

# 上传文档（支持 pdf/docx/pptx/xlsx/epub/图片/文本）
python3 /vol1/@appcenter/runiu-kb/cli.py add /path/to/file.pptx --collection 1

# 抓取网页（预览 / 直接入库）
python3 /vol1/@appcenter/runiu-kb/cli.py fetch https://example.com/article
python3 /vol1/@appcenter/runiu-kb/cli.py web-add https://example.com/article --collection 1

# 重新解析（改了 OCR 配置后）
python3 /vol1/@appcenter/runiu-kb/cli.py reparse 12

# 抓取源（本地授权目录 / 网站 BFS）
python3 /vol1/@appcenter/runiu-kb/cli.py folders                      # 查看已授权目录
python3 /vol1/@appcenter/runiu-kb/cli.py source-add --path /vol1/1000/文档 --collection 1 --label 产品资料 --exclude '*.草稿.md, 备份/*'
python3 /vol1/@appcenter/runiu-kb/cli.py source-add --url https://docs.example.com/ --collection 1 --depth 1 --max-pages 30 --exclude '*/tag/*'
python3 /vol1/@appcenter/runiu-kb/cli.py sources                      # 列表
python3 /vol1/@appcenter/runiu-kb/cli.py source-scan 1               # 立即增量扫描

# 团队用户与知识库成员（v0.4.0）
python3 /vol1/@appcenter/runiu-kb/cli.py me
python3 /vol1/@appcenter/runiu-kb/cli.py users
python3 /vol1/@appcenter/runiu-kb/cli.py members --collection 1
python3 /vol1/@appcenter/runiu-kb/cli.py member-add --collection 1 --uid 1002 --role editor

# 记忆（AI 长期引用）
python3 /vol1/@appcenter/runiu-kb/cli.py memory-add "用户偏好简洁中文回复" --kind preference
python3 /vol1/@appcenter/runiu-kb/cli.py memories --kind preference

# 会话线程
python3 /vol1/@appcenter/runiu-kb/cli.py thread-save --role user --content "帮我总结这份合同" --title 合同咨询
python3 /vol1/@appcenter/runiu-kb/cli.py thread-save --role assistant --content "要点：…" --thread 1
python3 /vol1/@appcenter/runiu-kb/cli.py threads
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

## 授权目录抓取（v0.3.0）

飞牛「文件管理」里对应用授权的文件夹，可建为抓取源定时增量扫描：
- 只读原文件（复制入库解析，不改原文件）；
- sha256 判重，授权回收后目录自动标错并暂停；
- 后台调度器每 60s 检查到期源（每源 `interval_sec`，默认 1 小时）；
- 越界防护：源路径必须在 `authorized_roots()` 内（`crawler.is_under`）。

## 数据目录

`$TRIM_PKGVAR`（飞牛数据卷），默认 `/vol1/@appdata/runiu-kb`。