# 儒牛知识库 · runiu-kb

> 飞牛 fnOS 原生知识库应用。通吃 PDF、Word、PPT、Excel、EPUB、图片 OCR 与网页多源抓取，极速解析、秒级检索。
> SQLite FTS5 全文检索 + 可选语义检索；内置 MCP / CLI / Skill，让 AI 直接用你的知识库。

原生 FPK 打包，**纯标准库 Python，零 pip 依赖，零网络端口，非 root 运行**——安装即用，不依赖 Docker。

```text
┌──────────────────────────────────────────────────────────────────┐
│  飞牛 fnOS 应用中心  ──安装──▶  儒牛知识库.fpk（签名，~100 KB）      │
│                                        │                          │
│                   unix socket ◀───────┴──────▶ 飞牛统一网关（零端口）│
│                                        │                          │
│         ┌──────────────┬───────────────┼──────────────┬─────────┐ │
│      解析队列        SQLite FTS5     网页/目录抓取    远端 OCR /   │ │
│   PDF docx pptx     全文检索        SSRF 防护       embedding   │ │
│   xlsx epub img     + 语义融合      同站 BFS        （可选）      │ │
│         └──────────────┴───────────────┼──────────────┴─────────┘ │
│                                        │                          │
│               MCP server ── CLI ── SKILL.md  ◀── AI agent 接入    │
└──────────────────────────────────────────────────────────────────┘
```

## 功能

| 模块 | 能力 |
| ------ | ------ |
| **解析** | PDF（文本流 + 扫描版 OCR）、Word `.docx`、PPT `.pptx`、Excel `.xlsx`、EPUB、图片（OCR）、纯文本/Markdown、HTML 网页——全部纯标准库实现 |
| **检索** | SQLite FTS5 全文检索 + 关键词高亮；可选接远端 embedding 做关键词 × 余弦相似度融合排序 |
| **多源抓取** | 飞牛授权目录增量同步（sha256 判重、越界防护、授权回收检测）；单 URL 预览/入库；网站同站 BFS 抓取源。默认拦截内网地址防 SSRF |
| **OCR** | 远端 PaddleX 兼容服务（`POST {base}/ocr/raw`，404 回退 `/ocr`），扫描版 PDF 逐页识别、图片直送 |
| **团队** | 多用户 + 四级权限（owner / admin / editor / reader），知识库可设共享或私有，成员管理 |
| **AI 接入** | MCP server（stdio，15 个 `kb.*` 工具）、CLI（`runiu-kb`）、`SKILL.md`；记忆（fact/preference/note）与会话线程模型 |
| **安全** | Bearer token 远端接入；仅写应用目录；非 root；零端口（经飞牛网关路由） |

## 安装

### 从 Release 下载

到 [Releases](https://github.com/pm-parker/runiu-kb/releases) 下载 `runiu-kb-x.y.z.fpk`，在飞牛 fnOS **应用中心 → 手动安装** 选择该文件。

要求 fnOS ≥ 1.2.1202，x86_64。

### 从源码构建

```bash
git clone https://github.com/pm-parker/runiu-kb.git
cd runiu-kb
bash scripts/deploy.sh --build          # 产出 fpk/runiu-kb-<ver>.fpk（已签名）
NOSIGN=1 bash scripts/deploy.sh --build # 不签名（仅本地测试）
```

依赖：`python3`（标准库即可）、`fnpack`（飞牛官方打包工具）、签名证书（见 `scripts/deploy.sh` 顶部 `CERT_DIR`）。

## 使用

### 网页端

应用中心启动后点击桌面图标进入。左侧导航：概览 / 知识库 / 文档 / 检索 / 抓取源 / 记忆·会话 / 用户 / 设置。

### MCP（让 AI 用你的知识库）

```jsonc
// 飞牛 AI 或任意 MCP 客户端配置
{
  "mcpServers": {
    "runiu-kb": {
      "command": "python3",
      "args": ["/vol1/@appcenter/runiu-kb/app/mcp.py"],
      "env": { "RUNIUKB_TOKEN": "<设置页签发的 token>" }
    }
  }
}
```

15 个工具：`kb.search` `kb.list_collections` `kb.list_documents` `kb.get_document` `kb.add_document` `kb.fetch_url` `kb.reparse` `kb.list_sources` `kb.add_source` `kb.scan_source` `kb.list_users` `kb.list_members` `kb.add_member` `kb.remove_member` `kb.list_memories` `kb.add_memory` `kb.delete_memory` `kb.list_threads` `kb.save_thread` `kb.health`。

### CLI

```bash
runiu-kb health
runiu-kb search "授权目录" --limit 5
runiu-kb collections
runiu-kb add ./笔记.md --collection <id>
runiu-kb fetch https://example.com/article      # 预览正文（不入库）
runiu-kb web-add https://example.com/article     # 抓取入库
runiu-kb source-add /vol1/1000/Documents --recursive
runiu-kb source-scan <source_id>
```

### HTTP API（远端接入）

设置页签发 Bearer token 后：

```bash
curl -H "Authorization: Bearer <token>" \
  https://<nas>/runiu-kb/api/search?q=知识库&collectionId=0
```

## 配置（设置页）

| 项 | 说明 |
| ---- | ------ |
| OCR | `ocrBaseUrl`（如 `http://192.168.x.x:8008`）、`ocrApiKey`、`ocrEnabled`；内置连通测试 |
| 语义检索 | `embedBaseUrl` / `embedModel` / `embedApiKey` / `embedDim`；配置后检索自动融合 |
| Token | 签发 / 吊销远端接入 Bearer token |

## 目录结构

```text
fpk/
  manifest              飞牛应用清单
  cmd/                  生命周期脚本（main / *_init / *_callback）
  app/
    server.py           HTTP over unix socket + 路由（飞牛网关透传）
    database.py         SQLite FTS5，schema v3
    extractor.py        纯标准库文档解析
    ocr.py              远端 OCR 客户端
    webfetch.py         网页抓取 + SSRF 防护 + 同站 BFS
    crawler.py          授权目录增量扫描
    search.py           FTS5 + 语义融合
    embedder.py         远端 embedding
    mcp.py  cli.py      MCP server / CLI
    SKILL.md            AI agent 技能说明
    ui/index.html       单文件 SPA
scripts/
  deploy.sh             签名打包 + 测试机安装/升级
  run_e2e.sh            一键真机 E2E（前后端独立验证）
  smoke_local.sh        本地冒烟
  ui_shots.py           真实渲染门禁（playwright，防 UI 运行时异常）
  check_ui.py           UI 静态门禁（函数引用完整性）
  verify_install.py     飞牛红线回归（非 root / 零端口 / 只写应用目录 …）
docs/
  design.md  gap-analysis.md
CHANGELOG.md
```

## 验证

每个版本发布前都经过：

1. `smoke_local.sh` 本地冒烟（API 全链路）
2. `ui_shots.py` 8 视图真实渲染，断言零 pageerror / console.error
3. `run_e2e.sh` **真机前后端 E2E**（v0.5.0 起 109 项：健康 / 解析 / OCR / 检索 / 抓取 / 多用户权限 / MCP / CLI / UI 门禁）
4. `verify_install.py` 飞牛红线回归 15 项

## 版本

| 版本 | 重点 |
| ------ | ------ |
| v0.9.x | 知识提炼 + 知识图谱 + 多目录/整池批量建源；图片 PDF 解析 480×；Rust 化评估（结论：不重写，预留 sidecar） |
| v0.8.0 | 检索对齐 Qsirch：FTS5 运算符 AND/OR/NOT/精确/括号；facets 分面；搜索历史；抓取排除 glob |
| v0.7.0 | 全设备兼容：资产矩阵 arch×glibc×mem；tesseract 系统包路线；部署远端 md5 硬校验 |
| v0.6.0 | AI 能力中心：设备感知路线推荐；驱动/依赖一键安装（非 root）；本地 CPU OCR（PaddleOCR-json） |
| v0.5.1 | UI 按 v4 克制工程风重做；真实渲染门禁；解析器乱码三修复 |
| v0.5.0 | 多源网页抓取（单 URL + 同站 BFS + SSRF 防护）；上传类型扩展 pptx/xlsx/epub |
| v0.4.x | 团队多用户与四级权限；v0.4.1 修复前端全黑 + UI 静态门禁 |
| v0.3.0 | 授权目录抓取闭环；memories / threads 模型 |
| v0.2.0 | 远端 OCR；文档 reparse；队列即时唤醒 |
| v0.1.x | MVP：FTS5 检索 / 解析 / MCP / CLI / Skill；语义检索；Bearer 远端接入 |

详见 [CHANGELOG.md](CHANGELOG.md)。

## 参考与对标

设计参考懒猫微服「喵喵知识库」（`cloud.lazycat.app.meowkb`）的定位与数据模型，在飞牛 fnOS 上以原生、零依赖、零特权方式重新实现。差距分析见 [docs/gap-analysis.md](docs/gap-analysis.md)。开发/部署/发版全流程与踩坑见 [docs/dev-playbook.md](docs/dev-playbook.md)；性能与 Rust 化评估见 [docs/rust-evaluation.md](docs/rust-evaluation.md)。

## License

MIT
