# 儒牛知识库（runiu-kb）变更日志

## v0.14.0 — 2026-12-31
### 新增：原件双视图（可信查证：结论 ⇄ 原件双向跳转）
- **chunk 锚三列**（迁移 v8）：`page`（PDF/OCR 页码）/ `t_start`（音视频秒，预留）/ `heading`（MD/HTML 标题）；`replace_chunks` 接受 `dict {text, page?, t_start?, heading?}`（str 兼容）；段切碎时锚继承到段内所有块（页码/标题是区间属性，不是首块私有）
- **带锚分块** `chunker.chunk_segments`：PDF 逐页（extractor 新增 `_extract_pdf_pages`）、MD/HTML 按标题切段；无锚文本退化为普通 chunk_text
- **原件预览** `GET /api/documents/:id/raw`：鉴权复用 `_doc_collection`（无权 403）；Content-Type 按扩展名（octet-stream 回落）+ inline Content-Disposition + nosniff + private max-age=3600；BrokenPipe 吞（预览中途关窗）
- **可检索目录** `GET /api/documents/:id/toc`：聚合 chunk 锚（标题优先 → 页码变化 → 无锚退化粗分段），database.document_toc 单测三路
- **前端工作台**：文档行「双视图」按钮 → 全屏工作台（左 chunk 逐块渲染 ⇄ 右 PDF iframe 原件，点左侧滚动右侧 viewer.page=；点 TOC 双向定位）；检索/问答引用角标点击 → 直接跳工作台对应 chunk 并高亮
- MCP `kb.get_document` 返回 chunks 带 page/t_start/heading；E2E §19 新增 12 用例（raw 权限链/Content-Type/逐页提取/锚点入库 as_appuser 降权路/toc 三路/UI 组件/MCP 锚字段）
### 修复（真机排雷）
- E2E §19f 锚点入库间歇失败双根因：①root 直调 mcp.py 在 @appdata 留 root 属主文件（WAL 属主切换事故同源）→ as_appuser 降权 + TRIM_APPDEST 定位；②轮询 30×1s 队列积压不够 → 60×2s
- 清理指纹清单补 `v14`（每轮积压一份 v14.pdf）
### 验证
- 测试机 E2E **191/191**；数据库三锚列就位（runiu-kb 属主确认）；残留空库 kb.db/kb.sqlite3 清理

## v0.12.2 — 2026-12-30
### 优化：UI/UE 全链路走查打磨 + E2E 队列治理
- **动线**：hash 路由（刷新/分享保持视图与选中库）、重渲染恢复滚动位置、空知识库时上传/建源/抓取前置守卫引导（不再静默失败）
- **反馈**：installDep/scanSource 防重复点击（disabled + 完成后 render）、队列有 queued 文档时文档页 3s 自动刷新、全就绪自动停
- **信息密度**：搜索结果头部显示用时/总命中数与截断提示；文档列表超 50 条显示「仅显示最近 N 篇」；分块弹窗超 20 块可一键显示全部（≤500）
- **图谱可用性**：布局空间随节点数自适应（不再堆叠）、SVG 平移/缩放（滚轮+拖拽）、重置视图按钮
- **队列治理（E2E）**：run_e2e 开头轮询清理历史积压测试 fixture（scan.png/e2e.*/语料名等，绝不碰用户真实文档）；关键 wait_ready 窗口 180→420s
- 视觉：fetch 预览失败态 .preview.err 类（替代 inline color）
### 验证
- 测试机 E2E **168/168**；check_ui PASS（232 标识符/114 调用点）；ui_shots 9 视图 0 错误

## v0.12.0 — 2026-12-25
### 新增：LLM 真摘要蒸馏（会话蒸馏质量提升）
- **LLM 客户端** `fpk/app/llm.py`（纯标准库，镜像 embedder.py 模式）：OpenAI 兼容 /v1/chat/completions；配置存 settings（llmBaseUrl/llmModel/llmApiKey）；configured/chat/ping；隐私边界——prompt 只含元数据（成员/时间/动作分布/检索词/对象引用），不送文档正文
- **蒸馏双路径** `event_distill.py`：配置 LLM 时优先真摘要（失败/超时自动回落词频统计，不阻塞蒸馏）；knowledge.engine 记录来源（`llm:<model>` / `events`）；distill 返回 engines 聚合计数
- **设置页**「智能摘要（LLM）」节：地址/模型/Key + 保存/测试连通（POST /api/llm/test，admin+）；未配置时提示词频统计回退
- MCP `kb.llm_test` + `kb.distill_events`（透传 get_setting）；CLI `llm-test`
### 验证
- 本地三路径冒烟 PASS：词频路径（未配置）→ LLM 路径（假端点验证 prompt 含元数据、engine 标记、知识可检索）→ LLM 不可达自动回落；幂等重跑 0 新增
- UI 门禁 PASS（sparkles 图标补齐 IC 表）

## v0.11.0 — 2026-12-24
### 新增：总览页「工作动态」可视化
- `database.event_stats` 增加 `by_day`（近 N 天逐日计数）
- 总览页新增「工作动态」区块：近 14 天逐日热力条形图（纯 CSS，hover 显示日期+次数 tooltip）+ action TopN chips + 会话数/反馈率（复用率·有助率）/活跃成员数；无数据时显示引导文案
- `/events/stats` + `/feedback/stats` 并入总览首屏 Promise.all（一次渲染零额外等待）
- 风格遵守 v4 契约：扁平色块、无渐变无发光、tabular-nums

## v0.10.0 — 2026-12-24
### 新增：统一工作事件层 + 记忆使用反馈（组织记忆平台愿景落地，docs/memory-platform-vision.md）
- **工作事件层** `events` 表（v0.10 迁移）：channel（mcp/http/cli）、action 白名单（search/read/write/upload/delete/collect/distill/source_scan/ocr/recall/feedback）、objectType/objectRef、sessionId、uid；FTS5 全文 + LRU 上限 5000 + 过期 prune
- **自动埋点**：MCP 工具钩子（search/read/write/delete/collect/recall/distill/source_scan 调用后自动上报，失败不影响主链路）；HTTP `/api/search` 同步自动埋点——前端/CLI/MCP 三端搜索全部入事件流，无需手动调用
- **显式上报**：`POST /api/events`（action 白名单外 422）+ MCP `kb.report_event`（补录 Agent 外的工作）+ CLI `event/events/event-stats`
- **记忆使用反馈**：`POST /api/feedback`（used/helpful/experiment/note）+ MCP `kb.feedback`；悬空 memoryId 宽容处理（记忆已删仍接受反馈，存 NULL；非整数 422）——MCP 与 HTTP 两侧同策略
- **对照实验聚合** `GET /api/feedback/stats`：按 experiment 拆分 有效复用率（adopt_rate）与 有助率（helpful_rate），服务端自动聚合；events/stats 按 action/result × 天聚合
- CLI 新增 `event` / `events` / `event-stats` / `feedback` / `feedback-stats`；SKILL.md 同步事件层与反馈说明；CLI 文件不存在友好报错（替代 traceback）
### 验证
- 测试机 E2E **158/158**（§15 新增 9 项：自动埋点/显式上报 201/白名单 422/过滤/stats 聚合/悬空宽容 201/列表规模/MCP 两工具）+ 红线 15/15；正式机 verify_install 15/15

## v0.9.1 — 2026-12-23
### 性能：PDF 图片流守卫（480×）
- `extractor.py`：对象字典带 `/Image`/`/DCTDecode`/`/JPXDecode`/`/CCITTFaxDecode` 的流直接跳过文本抽取——大图片流的二进制熵数据里碰巧含 `Tj`/`TJ` 字节，会触发内容流回溯正则（实测 3.5MB 图片 PDF 1.2s+ → 2.5ms）
- **Rust 化评估** `docs/rust-evaluation.md`：结论=不整体重写（当前画像无语言瓶颈：FTS5<10ms、纯文本解析 2.1ms；低配机上 Meilisearch/Tantivy 反而更耗资源；外部案例全是单点 sidecar 模式），预留 Rust sidecar/ctypes 同签名替换入口

## v0.9.0 — 2026-12-23
### 新增：知识提炼 + 知识图谱 + 多目录批量建源（用户需求：选范围→自动提炼→AI 检索知识含原始文件→图谱）
- **自动提炼** `distill.py`：文档就绪后队列自动触发（`ingest._distill`）；LLM 优先（配置 llmBaseUrl/llmModel 时），未配置降级启发式（中文 2~4 字滑窗词频 + 摘要句抽取）；产物入 `knowledge` 表（FTS5）+ `kg_nodes/kg_edges`
- **知识检索** `GET /api/knowledge/search`：知识条目 FTS 检索，返回含 `doc_id`/`title` 关联原始文件；`GET /api/knowledge` 列表
- **知识图谱** `GET /api/kg/graph`（top 节点+边）/ `GET /api/kg/entity/:id`（邻居 + 关联文档双路：边采样 ∪ 全文回溯）；前端「知识图谱」视图：纯前端力导向 SVG（300 轮迭代，节点大小=权重），点节点看实体详情并可回溯打开原始文档；一键「重新提炼全部」`POST /api/ai/redistill`
- **多目录批量建源** `POST /api/batch/sources`：一次提交 ≤64 个路径（文件夹/存储池），逐个校验授权范围（越界路径 422）→ 建源 → 立即扫描入队
- MCP：`kb.knowledge_search` / `kb.kg_query` / `kb.redistill`（+kb.search 默认附带 knowledge）；CLI：`knowledge` / `kg --entity` / `batch-add` / `redistill`
### 修复（E2E 148 项抓出的真实 bug）
- `kg_entity` 全文回溯路表名错（`chunks`→`document_chunks`）、字段名错（前端 srcId→src_id，图谱边一条都渲染不出来的根因）
- `create_collection` 重名 UNIQUE 约束 500 → 幂等复用已有库
- `delete_collection` 不依赖 FK CASCADE：显式级联删 11 张子表（老库无外键约束 + id 复用会把残留挂到新库）
- 队列与清理并发竞争：`kg_upsert_node/edge` FK 失败静默丢弃（ collection 被并发删除时）；`_distill` 前查文档仍存在
- `_init_schema` 撞 `database is locked` 直接崩死 → 指数退避重试 ×4（队列繁忙时 CLI/MCP 启动不再失败）
- E2E `wait_ready` 轮询助手（队列并发=1 时固定 sleep 不稳）
### 验证
- 测试机 fnos-testbox E2E **148/148** + 红线 15/15 + 队列 lastError 干净（22 个 redistill 并发跑 0 failed）
- 正式机 fnos-heiyu verify 15/15；生产机设备感知实测：AMD 8845HS + 780M + XDNA NPU 硬件在但 render 组不含包用户 → tier=cpu 正确降级并在 UI 解释权限原因
- Playwright 真实渲染 9 视图 0 错误（图谱视图截图验证社区聚类结构合理）

## v0.8.0 — 2026-12-23
### 新增：检索体验对齐 Qsirch + 抓取源排除模式
- **运算符检索** `fpk/app/query_parser.py`（新）：`size:>10mb` / `size:1mb-50mb`（KB/MB/GB，上下界）/ `name:关键词` / `extension:pdf` / `category:doc` + 相邻 OR + `-排除词`；全部编译为 FTS5 MATCH 片段（值白名单转义，注入安全），与语义检索融合链路兼容
- **facets 过滤面**：搜索响应新增 facets（按 collection/category/extension 聚合计数），前端渲染可点击过滤条
- **搜索历史**：按 uid 隔离；`GET /api/search/history`、`DELETE /api/search/history`；桌面/Bearer 用户分开记录；MCP/CLI 搜索（uid=-1）不污染历史
- **抓取源排除模式**：sources.exclude_glob 列（v0.8.0 迁移），folder/web 通用；`fnmatch` 排除 + `excluded` 计数入扫描 stat；前端建/编源 UI；MCP `kb.add_source` excludeGlob、CLI `source-add --exclude`、SKILL.md 同步
- search 响应增加 omitted 提示（无权限库被过滤时）
### 修复
- search history 路由错位：`r0=="history"` 判定在 `_route_search` 内但 dispatch 先按首段分发，history 永远落普通搜索
- CLI members/多用户 E2E 硬编码 collection id=1（旧库自增序列已前进会 FK 失败）→ 动态锚定共享库 id
- E2E 授权根探测硬编码 kbtest → 改为遍历 server env `TRIM_DATA_ACCESSIBLE_PATHS` + 包用户真实 listdir 双重校验（trimacl deny 目录正确跳过，详见 gap-analysis 七节）
### 验证
- 本地 smoke 全绿；测试机 E2E 146/146；发布前双机回归 135/135（授权目录带 deny ACE 正确跳过文件夹节）

## v0.7.0 — 2026-12-23
### 新增：全设备兼容（不针对单一机型，覆盖各类飞牛设备）
- **兼容矩阵** `ai_deps.PACKAGES[*].assets[]`：按 `arch × glibc × 内存` 选资产；当前 paddleocr-json 两资产（glibc≥2.31 x86_64 124MB / glibc≥2.27 x86_64 186MB），ARM/RISC-V 明确不兼容并给原因（上游无 arm64 预编译，issue #689）
- **tesseract 系统包**入矩阵（kind=system）：x86_64/ARM 均可用，不自动下载，返回飞牛应用中心深链 `trim://appcenter/driver/tesseract-ocr` + 安装指引（中文需 chi_sim 语言包）
- **设备画像扩展** `sysinfo.device_profile()`：arch 归一（x86_64/arm64/armv7/riscv64/loongarch64）、glibc 版本（`os.confstr`）、发行版（/etc/os-release）、虚拟化/容器检测、低内存标记（<2GB）
- **路线分流** `recommend(profile)`：①NVIDIA CUDA 可达 → GPU 路线 ②`/dev/dri` render 可达 → AMD/Intel GPU 路线 ③硬件在但权限被阻塞（包用户不在 render/kfd 组）→ 如实报告「硬件存在但被阻塞」 ④纯 CPU → AVX2/AVX512 检测选 paddle_json 或 tesseract ⑤老 glibc/RISC-V → tesseract/远端 ⑥低内存 → 提示远端
- **单包状态** `GET /api/ai/deps/<name>`：installed/compatible/reason/kind/appcenter_pkg/asset
- **自愈**：安装状态文件丢失但二进制在 → 自动补写恢复，不再误报未安装
- **本地引擎探测** `local_runtimes(data_dir)` 修正跨数据目录误报
- 设置页 AI 面板补全（v0.6.0 遗漏）：设备卡/路线推荐/本地 OCR 引擎安装卡（含 ARM 说明）/驱动清单折叠/兼容原因展示
### 修复
- **deploy.sh 静默失败**：upgrade API 返回新版本号但磁盘文件未换（update/info `verification=invalid/certificate_rejected` 被飞牛拒绝）也报成功 → 部署后强制校验远端 server.py md5 与本地一致，不符 exit 1
- `_install_impl` 写状态文件引用已迁移的 `spec["url"]` → KeyError 500（解压已完成但状态丢失）；并入 asset 字段 + 外层 except 兼容
- OCR「测试」按钮走完整 provider 链（远端/本地引擎），返回真实延迟与识别样本；`openAppcenter` 复制深链
### 验证
- 测试机（3.9GB VM，virtio GPU 不可达）E2E **128/128**：兼容矩阵判定、真实下载安装（sha256）、本地 OCR 真实识别、扫描件入库+检索、系统包深链、UI 门禁
- 正式机（94GB 裸机，Radeon 780M 存在但 runiu-kb 不在 render 组）实测：`tier=cpu` + 路线文案如实说明阻塞原因——「硬件存在但被阻塞」场景实证；红线 15/15
- 6 场景矩阵单测全通：本机/ARM 有 tess/ARM 无 tess/老 glibc/RISC-V/NVIDIA

## v0.6.0 — 2026-12-23
### 新增：AI 能力中心（设备感知推荐 + 驱动/依赖安装入口 + 本地 CPU OCR）
- **设备感知** `fpk/app/sysinfo.py`：纯标准库采集 CPU（型号/核数/AVX2/AVX512）、内存、GPU（`/dev/dri` `/dev/kfd` `/dev/nvidia*` 可达性）、飞牛 AI 引擎与驱动包已装清单、OpenCV 运行时；输出 `device_profile` + 分级 `tier`（nvidia/amd/intel/cpu）
- **路线推荐** `GET /api/ai/recommend`：按 tier 给 OCR / 向量化 / 驱动清单；实测测试机（AMD 8845HS + 780M iGPU 不可达）→ `route=cpu ocr=paddle_json embed=remote`
- **依赖安装入口** `GET/POST /api/ai/deps`：①系统驱动类只检测 + 应用中心深链 `trim://appcenter/driver/<pkg>`（不写系统目录、非 root）；②纯用户态包一键安装到 `$TRIM_PKGVAR/ai/<name>/`：https + 主机白名单 + sha256 强校验 + 原子替换；③引擎测试 `POST /api/ai/ocr/test` 返回延迟/行数/样本
- **本地 CPU OCR** `ai_deps.PaddleJsonProvider`：子进程调 PaddleOCR-json（gflags `-port -1` 单次模式、`-use_gpu=false`、`LD_LIBRARY_PATH=<pkg>/lib`、`cwd=<pkg>`），**以包用户非 root 运行、零端口**；识别 JSON 畸形时 text 保留、score/坐标降级 0 不让整页失败
- **provider 链** `ai_deps.active_provider()`：远端（用户配的 ocrBaseUrl）→ 本地 paddle-json → tesseract；入库 `ingest.py` 与设置页「测试」按钮走同一条链
- 设置页「AI 能力中心」：设备卡 / 推荐路线卡 / 依赖状态（已装·版本·测试）/ 驱动清单（已装 vs 未装 + 应用中心入口）
- MCP 新增 `kb.ai_status`；CLI 新增 `ai`、`ai install <pkg>`、`ai test`；SKILL.md 同步
### 修复
- FTS5 可用性探针改为独立内存连接：旧探针在业务库连接上 CREATE/DROP，与 ingest 线程抢锁失败被 `except` 吞掉 → 误报 `fts5:false`
- `PaddleJsonProvider._threads()` 后孤立 `return out` 死代码（会让线程数返 None）
- 设置页 OCR「测试」原本只测远端，本地引擎装好仍报未配置 → 改走 provider 链并返回真实样本
### 验证
- 测试机 fnos-testbox 真机 E2E **121/121**（§13 新增：设备画像 / 路线推荐 / 依赖清单 / 未知依赖 404 / 非法 action / 非管理员 403 / **真实下载安装 124MB+sha256** / **本地引擎真实识别** / **扫描版 PDF 经本地 CPU OCR 入库** / 搜索命中）
- 实测中文识别 4/4 行全对（score 0.90~0.98），**1.1s/页**（含初始化 0.48s）

## v0.5.1 — 2026-12-22
### 新增
- **真实渲染门禁** `scripts/ui_shots.py`：playwright 逐视图真实渲染（8 视图 + pageerror/console.error 断言 + 截图），TCP 桥接 unix socket、自管 server 生命周期。v0.4.1 全黑事故的根治——字符串 grep 门禁永远发现不了 render 缺失/运行时异常
- UI 按 v4 设计规范重做交互细节：topbar 控件统一 30px 基线；刷新改纯图标按钮；文档按扩展名显示类型图标（pdf/slides/sheet/epub/code/scan）；就绪但 0 分块的文档显示「无内容」badge；meta 数字等宽；overview 知识库列表单次 API
### 修复（extractor 乱码三修复）
- FlateDecode 解压失败时原样返回压缩字节，被 Tj 正则刮出二进制乱码块进索引 → 解压失败返回空
- PDF 对象级 `_sane_text` 护栏：提取文本可打印字符占比 < 60% 丢弃（防 CID 字体/未知编码流）
- 图片/二进制魔数走文本兜底，PNG 原文被当正文入库 → 图片返回 `needs_ocr=True`，已知二进制魔数 `ExtractError`，兜底文本须过 sane 检查
### 测试
- ui_shots 8 视图 0 错误（dark）；fixture 回归 scan.pdf/scan.png/scan_real.pdf 全部诚实 `needs_ocr=True`；smoke PASS traceback 0

## v0.5.0 — 2026-12-22
### 新增
- **多源网页抓取**（纯标准库，无第三方依赖）
  - `POST /api/fetch` 网页预览：抓取 → 正文提取（`<article>/<main>` 优先，按文本块密度回退；剔除 script/style/nav/footer/header/head）→ 同站链接列表；不入库
  - 单 URL 入库：`POST /api/documents` 带 `url`（幂等：同 URL 返回已有 doc）；网页副本落盘 `uploads/web/`，`documents.source_url` 新列（ALTER TABLE，老数据兼容）
  - **网站抓取源** `kind=web`：同站 BFS，`depth`（默认 1）/`maxPages`（默认 50）/`allowPrivate`；URL 归一（去 fragment、末段 `index.html|htm|php` → 目录）避免 `/` 与 `/index.html` 重复入库；再扫全跳过
  - **SSRF 防护**：默认拒绝 127/8、10/8、172.16/12、192.168/16、169.254/16、::1、fc00::/7、fe80::/10、0.0.0.0 及 `file://` 等非 http(s) scheme；仅 `allowPrivate=true` 显式放行（UI 需勾选、API 需传参）
  - 限制：单页 5MB、超时 20s、UA 自报 `runiu-kb/webfetch`
- **上传类型扩展**（zipfile + 正则，零依赖）：`.pptx`（按 slideN 数字排序，`<a:t>` 文本，「# 幻灯片 N」）、`.xlsx`（sharedStrings 回填 + 行列表格）、`.epub`（container → OPF spine 顺序，去 HTML 标签）
- UI：抓取源页区分 📂 目录 / 🌐 网站（深度/页数/允许内网）；文档页「🌐 抓取网页」按钮（预览正文 + 字数 + 入库）；网页文档显示来源 URL
- MCP：`kb.fetch_url`；`kb.add_source` 支持 `kind=web`；`kb.add_document` 支持 `url`；CLI：`fetch URL`、`web-add URL`、`source-add --url ... --depth N --max-pages N --allow-private`
- `scripts/run_e2e.sh`：一键真机 E2E（上传脚本+素材 → root 执行 → 打印脚本 sha1 防跑旧版 → 过滤输出）；`scripts/make_fixtures.py` 生成 OCR 素材
### 修复
- 队列竞态：URL 入库先建行后落盘，队列线程捞到「源文件不存在」→ 改先落盘再建行
- 网站源查重用 `source_path`（文件路径）永远匹配不上 → 改用 `normalize_url(source_url)`
### 测试
- e2e_testbox **109/109**（新增 §12d 21 用例：现场起 127.0.0.1:18998 靶站，SSRF 拦截 502 / 非法 scheme / 预览 / 单 URL 入库幂等 / 解析就绪 / 搜索 / 网站源 SSRF 422 / BFS depth=2 pages=2 / URL 归一去重 / 深度二命中 / 再扫全跳过 / 最小 pptx·xlsx·epub 上传解析检索 / UI 门禁 / MCP kb.fetch_url）+ verify_install 15/15
- 正式机 fnos-heiyu：health v0.5.0 / fts5 / `runiu-kb` 用户 / unix socket ✓

## v0.4.1 — 2026-12-22
### 修复
- **前端整页全黑、点菜单无反应**（v0.3.0 / v0.4.0 均受影响）：`async function render()` 在 v0.3.0 写抓取源视图时被误删，所有 `views.*` 都没人调用。已恢复。
### 新增
- `scripts/check_ui.py` UI 静态门禁：解析 `<script>` 校验所有 `onclick` 等内联处理函数和导航 `data-view` 都有定义，关键函数（render/go/api/toast/esc/showModal/setupUpload/loadMe）必须存在。接入 `deploy.sh`（打包前）与 `e2e_testbox.sh`（真机 HTML）。
### 测试
- e2e_testbox 88/88（新增 UI 静态门禁用例）+ verify_install 15/15；正式机 fnos-heiyu health v0.4.1 / render 1 个 / views 8 个 / 非 root / 零端口 ✓

## v0.4.0 — 2026-12-22
### 新增
- **团队多用户与权限**：飞牛网关注入 `X-Trim-Userid` 自动建档（`/api/users/me`）；知识库 `visibility` shared/private + `owner_uid`；`collection_members` 四级角色 reader/editor/admin/owner；列表/检索/上传/删除/reparse 全部按角色校验，全库搜索隔离无权库；用户管理页（owner/admin 可见）与成员管理弹层。
- API：`GET /api/users`（admin）、`PATCH /api/users/{uid}`（改角色需 owner，禁用需 admin）、`GET/POST/DELETE /api/collections/{id}/members`。
- MCP：`kb.list_users/list_members/add_member/remove_member/set_user_role`；CLI：`users / members / member-add / member-del / user-set`。
### 修复
- HTTP handler 每请求一线程 + `threading.local` 缓存 sqlite 连接 → fd 无限泄漏（5 分钟 90+）；改单连接 + RLock。
- `_q_int` default 固定 0 导致 `collectionId` 缺省时全库搜索/列表永远空（v0.1.0 起潜在）。
### 测试
- e2e_testbox 87/87（新增 §12 多用户 40 用例 + §12c MCP/CLI 权限工具）+ verify_install 15/15

## v0.3.0 — 2026-12-22
### 新增
- **授权目录抓取闭环**：`crawler.py` 飞牛授权目录增量扫描（sha256 判重、越界防护、授权回收检测）+ 周期调度器；`/api/folders` 列出已授权目录，抓取源（`/api/sources`，支持递归/间隔/暂停）→ 扫描 → 自动解析入库
- **memories / threads 模型**：记忆（fact/preference/note，供 AI 长期引用）与会话线程（多轮对话保存），`/api/memories`、`/api/threads[/:id/messages]`
- `database.py` 新增 sources/memories/threads/message 共 22 个方法
- MCP 15 工具（+reparse/sources/memories/threads）、CLI 新命令（folders/source-add/sources/source-scan/memory-add/memories/threads）、SKILL.md 同步
- UI：抓取源视图（授权目录列表/建源/扫描/暂停）+ 记忆·会话视图

### 修复
- v0.1.0 遗留 bug：`collectionId` 缺省被当成 0 导致全库搜索/列表永远返回空（`_q_int` 支持 `default=None` 三态）
- fd 泄漏：`threading.local` 每线程缓存 sqlite 连接 → 改单连接 + RLock + `check_same_thread=False`

### 重构
- `server.py` 路由拆分为 10 个 `_route_*` 子函数（`_api` 圈复杂度 115 → 正常），16 个新 API

### 测试
- e2e_testbox 49/49 PASS + verify_install 15/15（fnos-testbox）

## v0.2.0 — 2026-12-22
### 新增
- **OCR**：远端 PaddleX 兼容 OCR 服务（`POST {base}/ocr/raw`，404 回退 `/ocr` JSON 协议）。
  - 扫描版 PDF：解析内嵌 XObject 图片流逐页 OCR，文本按页拼接后正常分块，note `扫描版 OCR n/m 页`
  - 图片文件 png/jpg/bmp/tiff/webp 直送 OCR（不经文本提取，避免二进制噪声入库），note `图片 OCR`
  - 设置页新增 OCR 模块（Base URL / API Key / 测试连通）；`GET/PUT /api/settings` 增 `ocrBaseUrl/ocrApiKey/ocrEnabled`；`POST /api/ocr/test`
  - 未配置时扫描版/图片置 failed 并提示「请在设置里填写 ocr_base_url」
- **文档重新解析**：`POST /api/documents/{id}/reparse`（ready/failed → queued），文档行「重新解析」按钮
- **队列即时唤醒**：`IngestQueue.kick()`（threading.Event），上传/reparse 后零延迟消费，空闲仍按 POLL_INTERVAL 轮询
- `queue.processing` 字段（当前处理中的文档 filename/elapsedSec），首页显示「⏳ 正在处理」
- 首页 OCR 开关卡片；上传 accept 增加图片类型
- 文档删除时同步清理 uploads/ 原文件

### 修复
- 图片文件原先走 latin-1 文本兜底产生二进制噪声 chunk → 现在先判 `is_image` 直送 OCR
- `get_settings().embedApiKey` 布尔写反（`"***" in s`）

### 测试
- `scripts/e2e_testbox.sh` 真机 E2E 11/11（健康/前端 OCR 模块/OCR 连通/扫描版 PDF 入库/图片入库/reparse/搜索/MCP stdio/CLI health/CLI search/清理）
- `scripts/verify_install.py` 红线回归 15/15（非 root/零端口/只写应用目录/FTS5/日志无 ERROR）
- 测试素材 `tests/fixtures/scan.pdf|png`（NotoSansCJK 渲染「儒牛知识库 OCR 真机测试 2026」）
- `scripts/as_appuser.py`：root 下以包用户身份跑 CLI/MCP（测试机 sudoers 不允许 root 再 sudo -u）

## v0.1.1 — 2026-12-22
### 新增
- **语义检索**：远端 embedding 服务接入（`embed_base_url/embed_model/embed_api_key/embed_dim`），向量存 SQLite BLOB，`search.py` 关键词 FTS5 + 余弦相似度融合排序；设置页 embedding 模块 + 连通测试
- **远端接入**：Bearer token 认证（`/api/tokens` 签发/吊销），飞牛网关用户头透传保留本地免鉴权；桌面入口图标
- MCP server / CLI / Skill 同步 embedding 配置能力

## v0.1.0 — 2026-12-22
### 首个可用版本（MVP）
- 纯标准库 Python 后端（无 pip 依赖）：`server.py` unix socket + 飞牛统一网关路由（零端口、非 root、只写应用目录）
- `database.py` SQLite FTS5 全文检索，模型 collections / documents / chunks；上传 → 解析队列（并发 1）→ 分块 → 就绪
- `extractor.py`：PDF（FlateDecode + Tj/TJ 文本流）、Word docx、纯文本/Markdown、HTML 网页
- 单文件 SPA `ui/index.html`：概览 / 知识库 / 文档 / 检索（高亮）/ 设置
- **MCP server**（stdio，6 工具：search/collections/list_documents/get_document/add_document）、**CLI**（`runiu-kb` health/search/collections/docs/get/add）、**SKILL.md** 供飞牛 AI 调用
- `scripts/deploy.sh` 签名打包（fnpack RSA-SHA256）+ 应用中心安装/升级；`verify_install.py` 飞牛红线回归 15 项
