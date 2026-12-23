# 儒牛知识库 vs 喵喵知识库 · 差距分析

> 目标软件指纹来源：懒猫商店详情页 + `meowkb.pcfast.heiyu.space` 实测探测（源码本机不可达）。
> 当前版本：runiu-kb v0.9.0（测试机 fnos-testbox + 正式机 fnos-heiyu 均 running，E2E 双机 135/135，含授权目录守卫跳过逻辑）。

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

---

## 六、v0.6.0 AI 能力中心（2026-12-23 交付）

> 需求来源：用户看到飞牛应用中心「驱动 / AI 引擎」页（AMD ROCm 7.2、飞牛AI引擎(AMD MIGraphX)、NVIDIA CUDA Runtime 等），要求「软件内提供驱动/依赖的安装入口，并结合设备信息来推荐；另需 CPU 可用的 OCR 方案」。

### 平台能力边界（真机实证）
- 飞牛 AI 引擎 `ai_manager` **只对 root 开放 unix socket**（OCR det/rec 模型、txt2vec 向量化都在里面），第三方应用无权调用 → 只能做「安装入口 + 引导」，不能做「替代」
- 测试机实况：AMD 8845HS + 780M iGPU 但 **`/dev/dri` render 组空、无 `/dev/kfd`** → GPU 路线在这类机器跑不起来，**CPU 是默认路线**
- 系统无 onnxruntime / tesseract；有 OpenCV 4.6

### 落地方案（三层）
| 层 | 实现 | 性质 |
|----|------|------|
| 设备感知 | `sysinfo.py`：CPU/AVX/内存/GPU 可达性/AI 引擎/驱动包 → `tier`（nvidia/amd/intel/cpu） | 纯标准库 |
| 依赖入口 | `GET/POST /api/ai/deps`：系统驱动 = 检测 + 应用中心深链；用户态包 = https+白名单+sha256 一键装到 `$TRIM_PKGVAR/ai/` | 非 root、不写系统目录 |
| 本地 OCR | `ai_deps.PaddleJsonProvider`：PaddleOCR-json 子进程，`-port -1` 零端口，`LD_LIBRARY_PATH` 用户态加载 | **包用户身份运行** |

### 实测数据（测试机，以 `runiu-kb` 包用户身份）
- 安装：GitHub 124MB，sha256 校验通过，`installed ok=True version=1.4.1`
- 识别：中文 4/4 行全对，置信度 0.90~0.98
- 速度：**1.1 秒/页**（含初始化 0.48s；纯推理约 0.6s/页）
- 扫描版 PDF 2 页 → 入库 `ready chunks=2` → 搜索命中

### 与喵喵对照
喵喵的 OCR 走懒猫平台托管的远端 PaddleX 服务（用户零配置但有网络依赖）。儒牛现在提供**三级降级链**：远端（用户自配）→ 本地 CPU 引擎（一键装、离线可用）→ tesseract（系统有则用），并把 GPU 路线作为可选加速——在**无 GPU / 内网离线**场景下可用性反超。

## 七、v0.8.0 检索体验对齐 Qsirch（2026-12-23 交付）

### 新增
- **运算符检索**（query_parser.py，纯标准库）：`size:>10mb` `size:1mb-50mb` `name:报告` `extension:pdf` `category:doc` + 相邻 OR + `-排除词`，全部编译到 FTS5 MATCH 片段，注入安全（值白名单转义）
- **facets 过滤面**：搜索响应带按 collection/category/extension 聚合计数，前端渲染可点击的过滤条
- **搜索历史**：按用户隔离（uid 维度），GET/DELETE `/api/search/history`，桌面 uid 与 Bearer uid 分开记录，MCP/CLI 搜索（uid=-1）不污染历史
- **抓取源排除模式**：sources.exclude_glob（folder/web 通用），`*草稿*`、`备份/*` 逗号分隔，扫描时 fnmatch 排除 + 统计 excluded 计数；前端建源/编辑源 UI + MCP/CLI/Skill 三端同步

### trimacl 深水区发现（重要平台知识）
- 飞牛 /vol1 挂载带 `trimacl` 选项（自研内核 ACL，`/usr/trim/bin/trimacl` 查询，NPC 语法 `trimacl -m a:u:UID:rwx:sfd file`）
- **server 建源强制路径必须在进程 env `TRIM_DATA_ACCESSIBLE_PATHS` 清单内**（即使包用户 POSIX 可读也会拒）——正确的产品行为
- 用户可在文件管理器对授权目录单独设 **deny ACE**（如 `<deny> uid:986` 压过 allow），此时包用户 listdir 直接 EACCES → E2E 与产品都应跳过该目录而非报错
- E2E 授权根探测：遍历 server env 授权清单 + 包用户真实 listdir 探测，两者都过才跑文件夹用例，否则正确跳过（测试机/正式机当前都因 deny/清单为空而跳过，135/135）

### E2E 扩充
- 146 用例：运算符 10（size 范围/单位/上下界、name、extension、category、OR、-排除、组合）、facets 结构、历史 4（写入/隔离/清除/uid 维度）、排除模式 4（入库/扫描排除/不可搜/清理）、UI×5
- 抓出 3 个真 bug：search history 路由错位（r0==history 判在 _route_search 但 dispatch 先按首段分发）、CLI members 硬编码 id=1、多用户段硬编码 collection id=1（旧库自增序列已前进）→ 全部改动态锚定

---
