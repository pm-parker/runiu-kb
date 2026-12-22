# 儒牛知识库 vs 喵喵知识库 · 差距分析

> 目标软件指纹来源：懒猫商店详情页 + `meowkb.pcfast.heiyu.space` 实测探测（源码本机不可达）。
> 当前版本：runiu-kb v0.5.1（测试机 fnos-testbox + 正式机 fnos-heiyu 均 running）。

## 一、能力对照总表

| 能力 | 喵喵知识库 | 儒牛知识库 v0.1.1 | 差距等级 |
|------|-----------|------------------|---------|
| 知识库（空间）管理 | ✓ collections | ✓ collections CRUD | **对齐** |
| 文档上传/解析队列 | ✓ queue concurrency=1 | ✓ queue concurrency=1 | **对齐** |
| FTS5 全文检索 | ✓ sqlite 3.46 FTS5 | ✓ sqlite 3.40 FTS5 + bm25 | **对齐** |
| 语义检索 | 关键词为主 | ✓ embedding 远端配置 + 余弦融合 | **反超** |
| 检索高亮摘要 | ✓ | ✓ `<mark>` 高亮 | **对齐** |
| PDF 文本型解析 | ✓ | ✓ 纯标准库 xref/FlateDecode/Tj | **对齐** |
| Word .docx 解析 | ✓ | ✓ zipfile+XML `<w:t>` | **对齐** |
| 网页解析 | ✓ | ✓ html.parser | **对齐** |
| 扫描版 PDF OCR | ✓（关键词含 OCR） | ✓ **v0.2.0 已补**：远端 PaddleX OCR（pod-right pp-ocrv6），逐页/图片直送 | 对齐 |
| 懒猫网盘联动抓取 | ✓ | ~ fnos_api.py 有授权目录客户端，未接 UI/队列 | **差距** |
| 多源抓取（喵喵搜索） | ✓ | ✗ | **差距** |
| MCP | ✓（关键词） | ✓ stdio 6 工具 | **对齐** |
| CLI / Skill | 未证实 | ✓ cli.py + SKILL.md | **反超** |
| memories（记忆沉淀） | ✓ memories 计数 | ✗ | **差距** |
| threads（会话线程） | ✓ threads 计数 | ✗ | **差距** |
| 文档重新解析 reparse | 未证实 | ✓ **v0.2.0 已补**：POST /api/documents/{id}/reparse + 队列 kick 立即消费 | 反超 |
| 团队多用户 | 个人中台 | 个人单用户 | **对齐（规划团队）** |
| 远端接入 | Bearer + 委托头 | Bearer + X-Trim-Userid | **对齐** |
| 桌面入口/图标 | ✓ | ✓ 应用中心可见可开 | **对齐** |

## 二、差距明细（按优先级）

### P1 · 功能缺口（用户可感知）

1. **OCR 扫描版 PDF**：喵喵关键词含 OCR；儒牛扫描版只标 `needs_ocr` 置 failed。
   方案：调飞牛已有 OCR 能力或外部 tesseract（纯标准库无 OCR，需 subprocess）。
2. **授权目录抓取未闭环**：`fnos_api.py` 已有 `user_folders/shared_folders/check_acl/semantic_paths`，
   但无「授权目录 → 自动入库」接线（无目录扫描任务、无 UI 入口）。喵喵核心卖点是联动网盘多源抓取。
3. **memories / threads 数据模型缺失**：喵喵有 memories、threads 计数（对话记忆沉淀）。
   儒牛只有 collections/documents/chunks。团队版/记忆沉淀的前置。
4. **文档 reparse**：设计文档 §6 有 `POST /api/documents/<id>/reparse`，未实现（改解析器后无法重跑旧文档）。

### P2 · 体验/集成缺口

5. **多源抓取**：喵喵联动「喵喵搜索」多源抓取网页；儒牛仅手动上传。依赖飞牛侧搜索能力，Phase2。
6. **上传类型覆盖**：当前 accept `.pdf,.docx,.txt,.md,.html,.json,.csv`；缺 `.doc`（旧版）、`.pptx`、`.xlsx`、`.epub`。
7. **queue 语义对齐**：喵喵 health 暴露 `queue.concurrency/processing`；儒牛暴露 queued/ready/failed/total。补 `processing` 布尔更贴近。

### P3 · 架构差异（非差距，是路线选择）

8. **技术栈**：喵喵 FastAPI+uvicorn（重依赖）；儒牛纯标准库（飞牛原生红线）。解析生态靠自写，OCR 是主要代价。
9. **认证**：喵喵懒猫委托头；儒牛飞牛 `X-Trim-Userid` + Bearer。语义对齐。

## 三、建议路线（对齐设计文档 §10 里程碑）

| 版本 | 补齐差距 |
|------|---------|
| v0.2.0 | reparse + OCR（飞牛已有能力优先）+ queue.processing |
| v0.3.0 | 授权目录抓取闭环（fnos_api 接线 UI+队列）+ memories/threads 模型 |
| v0.4.0 | 团队多用户 + 多源抓取 + 上传类型扩展 |

## 四、结论

**核心检索链路（空间/文档/队列/FTS5/语义/高亮/MCP/桌面入口）已与喵喵对齐，语义检索、CLI、Skill 三项反超。**
**2026-12-22 更新**：OCR 与 reparse 已在 v0.2.0 补齐并真机 E2E（11/11）。剩余真实差距：授权目录抓取闭环、memories/threads（v0.3.0）；团队/多源/上传类型（v0.4.0）。

---

## 五、v0.5.0 后状态（2026-12-22 交付）

| 原差距 | 状态 | 版本 |
|--------|------|------|
| OCR 扫描版 PDF / 图片 | ✅ 已补齐（远端 PaddleX/PP-OCRv6） | v0.2.0 |
| 文档 reparse | ✅ 已补齐 | v0.2.0 |
| queue.processing | ✅ 已补齐（当前处理中文档详情） | v0.2.0 |
| 授权目录抓取闭环 | ✅ 已补齐（增量扫描 + 调度 + 越界防护 + sha 判重） | v0.3.0 |
| memories / threads 模型 | ✅ 已补齐（UI + API + MCP + CLI） | v0.3.0 |
| 团队多用户 / 权限 | ✅ 已补齐（四级角色 + 私有库 + 全库检索隔离 + 用户管理） | v0.4.0 |
| 前端整页全黑（render 被误删） | ✅ 已修复 + UI 静态门禁防复发 | v0.4.1 |
| 多源网页抓取（单 URL / 网站源 BFS） | ✅ **已补齐**（SSRF 拦截 + 正文提取 + 同站 BFS + URL 归一去重 + 预览入库 + MCP/CLI） | **v0.5.0** |
| 上传类型扩展（pptx/xlsx/epub） | ✅ **已补齐**（纯标准库 zipfile+XML 零依赖）；旧 `.doc` 二进制 OLE 格式需外部工具，按纯标准库红线暂不纳 | **v0.5.0** |

**结论**：喵喵知识库全部规划项已收口。儒牛知识库实现全功能对齐，并在**语义检索、CLI、Skill、团队权限、网站 BFS 抓取、飞牛原生零特权**六项反超。唯一未覆盖项为旧版 `.doc`（OLE2 二进制）与「联动外部搜索引擎」（飞牛侧暂无内置搜索中台）。