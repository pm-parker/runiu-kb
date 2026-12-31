# 儒牛知识库 v1.0 产品重设计：查证型知识库

> 输入：用户产品描述（去掉算力仓/局域网探测相关）+ 现有 v0.12.2 代码资产（20 表、12k 行、双机在跑）。
> 定位一句话：**散落资料的本地查证中枢——任何格式进来，每句回答都能点回原文。**

## 一、产品骨架（三条主线）

```text
接入层  上传(PDF/Office/MD/图片/音视频) + NAS 目录关联 + 网页抓取
           ↓ 解析管线（版面感知）
资产层  文档(chunk 带页码/时间锚) → 知识(提炼) → 图谱(关联) → 笔记(人写的)
           ↓
问答层  勾选来源 → RAG 回答 → 角标 → 双视图查证（文字 ⇄ 原件）
```

现有 v0.12.2 已覆盖：接入层大部（缺音视频）、FTS5+语义检索、知识/图谱、事件层、多用户。
**本次设计补齐的是问答层 + 查证体验 + 音视频接入。**

## 二、版本规划（4 个版本到 v1.0）

### v0.13 问答与引用（核心主轴，先做）

**目标：每条结论都能点回原文。**

后端：
- 新表 `ask_logs(id, uid, collection_ids, question, answer, created_at)` + 引用以 JSON 存 answer 内
- `POST /api/ask` `{question, collectionIds[], topK}`：
  1. 对每个勾选 collection 跑既有 `search.search()`（FTS+语义融合，复用 query_parser）
  2. 取 top-K chunk（默认 12，按 score 去重相邻合并）
  3. 拼 prompt：系统约束「只依据资料回答；引用格式 [n]；资料不足就说不足」+ 编号上下文（每块带 文档名/知识库/页码锚）
  4. `llm.chat()` 调用；无 LLM 配置时返回 422 + 引导文案（或降级「检索结果摘要模式」：直接返回 top chunks 无生成）
  5. 回答落 ask_logs；响应 `{answer, citations[], tookMs}`
- citation 结构：`{n, docId, filename, collectionId, chunkId, seq, page?, tStart?, snippet}`
- **引用校验**：解析回答里的 [n] 标记，只保留真实存在的 chunk 编号（防幻觉角标）

前端：
- 「检索」页升级为双模式 Tab：**检索 / 问答**
- 问答模式：来源多选勾选器（复用 collections 列表，checkbox）+ 输入框 + 回答流式渲染（SSE 或轮询，MVP 可一次性返回）
- 角标渲染：回答文本里 `[n]` → `<sup class="cite" onclick="jumpRef(n)">`；hover 显 snippet tooltip；点击开双视图定位到该 chunk
- 回答下方「引用来源」列表（编号+文档名+库+片段预览）

验收：勾 2 个库提问 → 回答含 ≥1 个可点击角标 → 点击定位到分块。

### v0.14 原件双视图与详情面板

**目标：点角标 → 左文字右原件，双向可查。**

后端：
- `GET /api/documents/:id/raw`：stream 原件（uploads/ 或网页副本），带 Content-Type/X-Frame-Options:NONE；权限走 `_can_read`
- **chunk 锚改造（表迁移 v6）**：`document_chunks` 加 `page INTEGER, t_start REAL, heading TEXT`
  - PDF：extractor 逐页解析时记录页码（现有 _extract_pdf 改产出 (page,text) 流）→ chunker 按页边界切，page 入库
  - 扫描版 PDF：OCR provider 返回页级结果 → 同上
  - 音视频（v0.15 接入后）：whisper segments 起始时间 → t_start
  - markdown/txt：首个 `#` 标题行 → heading
- `GET /api/documents/:id/toc`：聚合 chunks 的 heading/page 生成目录树（MVP：扁平页码列表；PDF 书签解析 Phase2）

前端：
- **双视图弹窗 → 全屏工作台**：左侧文字分块流（当前引用块高亮、可检索过滤框），右侧原件
  - PDF：`<embed>` 浏览器原生（Chrome/Firefox 均支持 #page=N 跳页）；图片直接 img；音视频 `<video>` + currentTime 定位
  - 右上角「新窗口打开原件」
- **右侧详情面板**（工作台内第三栏或抽屉）：文档元信息、所属库、解析状态、知识条目（knowledge 里 source_ref 指向该文档的）、笔记（v0.16 前只读展示 memories）
- 目录侧栏：TOC 列表，点击 → 文字滚动到对应 chunk + 原件跳页

验收：问答角标 → 双视图打开 → 左侧自动滚动到引用块并高亮 → 右侧 PDF 跳到对应页。

### v0.15 音视频接入（ASR）

**目标：音视频和 PDF 一样是一等公民，引用可跳时间点。**

后端：
- 上传白名单 + accept：mp3/wav/m4a/flac/ogg/mp4/mkv/mov/webm/avi（视频只抽音轨不存大文件预览问题：原件照存）
- 新 provider（ai_deps 体系）：**faster-whisper 二进制发行版**（用户态、CPU 可跑、非 root，与 PaddleOCR-json 同模式）
  - PACKAGES 加 `faster-whisper`：github release 资产矩阵（x86_64/arm64 + glibc 检测），一键装
  - 模型默认 small（int8，~460MB）；设备画像内存充足时推荐 medium
  - 无 GPU 机器：int8 CPU 转写（small 约 1~2x 实时速率，1 小时音频 30~60 分钟，队列并发=1 下提示用户耗时）
  - 远端降级：支持 OpenAI 兼容 /v1/audio/transcriptions 端点配置（设置页 ASR 区块）
- ingest：音视频 → 抽音轨（mp4/mkv 用 ffmpeg？——**无 ffmpeg 依赖方案**：whisper 直接吃 mp4/mkv 容器内的音轨（faster-whisper 通过 PyAV 解码；二进制发行版自带）→ 纯音频直接转写
- 转写结果：segments(start, end, text) → 拼接文本入库 + 每 segment 一个 chunk（t_start 锚）+ 说话人分离留空位（Phase2：pyannote 级别太重，MVP 不做，UI 预留说话人字段）
- 队列：ASR 任务标记长耗时（queue 已有 processing 状态，加 estimated 预估提示）

前端：
- 文档列表音视频图标 + 时长显示
- 双视图右侧 `<video controls>`，引用角标点击 → currentTime = t_start 跳转播放
- TOC 显示时间轴列表（mm:ss 可点击）

验收：上传 10 分钟 mp3 → 转写完成 → 检索命中 → 角标 → 视频/音频跳到对应秒。

### v0.16 概览 · 追问 · 笔记 · 收尾（v1.0）

**冷启动概览**：
- 知识库详情首屏「资料概览」卡：复用 distill.summary（LLM 或启发式）+ top 术语 + 文档类型分布 + 最近入库
- **推荐追问**：`GET /api/collections/:id/suggest`——启发式：top terms + 高频实体（kg_nodes）组合成 5 个问题模板（「X 是什么」「X 和 Y 的关系」「包含 X 的文档有哪些」）；配 LLM 时让 LLM 基于 summary+terms 生成更自然的问题
- 前端：概览卡内问题 chip，点击直接填入问答输入框并执行

**项目分组**：
- 新表 `projects(id, name, created_at)` + collections 加 project_id
- 侧栏：项目 → 可折叠的知识库组；未分组归「独立知识库」
- 项目页：聚合统计 + 跨库问答（ask 已支持多选，项目即快捷全选）

**笔记层**：
- 新表 `notes(id, uid, doc_id, chunk_id, body, created_at, updated_at)`——对 chunk 的批注，纯本地不入检索索引（避免污染）
- 双视图左侧每块「笔记」按钮 → 内联编辑；详情面板聚合显示该文档全部笔记
- 笔记可导出 markdown（查证→笔记→导出的闭环）

**Provider 预设**：
- 设置页 LLM 区块加预设下拉：DeepSeek / Qwen(通义/DashScope) / OpenRouter / Gemini(OpenAI 兼容层) / 自定义；选中自动填 base URL 模板
- 说明文案：GPT/Claude 原生接口格式不同，建议走兼容网关（OpenRouter/LiteLLM/one-api）
- ASR 区块同款预设（whisper 本地 / OpenAI 兼容端点）

**杂项收口**：
- 旧 Office 格式引导文案（.doc → 建议转 .docx；WPS/Office 另存即可）
- 移动端问答体验专项：角标点击 → 底部抽屉式引用卡（双视图在小屏降级为单视图切换）

### 明确不做（本设计周期）

- 局域网算力舱/模型探测（用户砍掉）
- 说话人分离（ASR MVP 预留字段）
- PDF 书签树解析（TOC 用页码/标题扁平列表够用）
- 证据判断重排（FTS+语义融合排序够用，LLM 重排成本高）
- 旧 Office 解析（引导转存）
- 实时文件 watch（保留定时 re-scan + mtime）

## 三、数据模型变更汇总

| 迁移 | 表.列 | 版本 |
|---|---|---|
| v6    | ask_logs 新表                            | v0.13 |
| v6    | document_chunks + page, t_start, heading | v0.14 |
| v7    | projects 新表 + collections.project_id   | v0.16 |
| v7    | notes 新表                               | v0.16 |

（迁移沿用现有 SCHEMA_VERSION ALTER/CREATE 模式，向后兼容）

## 四、风险与对策

| 风险 | 对策 |
|---|---|
| LLM 回答幻觉角标（编 [n]） | 引用校验器只放行真实 chunk 编号；回答文本中无效 [n] 删除 |
| 无 LLM 配置时问答不可用 | 降级「检索模式」返回 top chunks + 提示配置；UI 不给空错误 |
| chunk 加列后旧数据 page=NULL | 角标跳转优雅降级：无 page 只滚文字不跳原件页；提供「重新解析」补锚 |
| faster-whisper 二进制在各发行版的依赖 | 资产矩阵按 glibc 过滤（与 v0.7.0 同套机制）；不满足→远端 ASR 引导 |
| 音视频长耗时阻塞队列（并发=1） | 预估提示 + 队列状态可见；长期可拆第二队列，本周期不做 |
| PDF `<embed>` 跳页兼容性 | #page=N 主流内核可用；不支持时降级新窗口打开让用户自翻 |
| 上下文超长（top12 大 chunk） | chunker 已按 512 字切，12 块 ≈ 6k 字，安全；仍加 maxChars 截断保护 |

## 五、工作量与顺序

| 版本 | 后端 | 前端 | 量级 |
|---|---|---|---|
| v0.13 | ask 端点+校验+ask_logs | 问答 Tab+多选+角标 | 中（llm/search 复用度高） |
| v0.14 | raw+锚迁移+toc | 工作台+详情面板+TOC | 大（extractor 改逐页流） |
| v0.15 | ASR provider+ingest | 视频视图+时间轴 | 中大（新依赖链） |
| v0.16 | suggest+projects+notes | 概览卡+分组+笔记 | 中（4 个小特性） |

每版照旧：本地冒烟 → 测试机 E2E（新增 §14 问答引用/§15 双视图/§16 ASR 用例）→ 正式机 → GitHub release。
