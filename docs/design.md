# 儒牛知识库（runiu-kb）设计文档

> 飞牛 fnOS 原生知识库应用。参考懒猫微服「喵喵知识库」（cloud.lazycat.app.meowkb，服务名 lkb v0.0.4）实现，
> 按飞牛原生 FPK 范式重做。面向个人，后续团队版。

## 0. 用户决策（2026-12-22 确认）

| # | 决策点 | 结论 |
|---|--------|------|
| 1 | 打包形态 | **飞牛原生 FPK，不依赖 docker**。自带前后端服务；飞牛已有的 runtime（python3）直接用 |
| 2 | 用户范围 | **先个人**，后续版本规划团队 |
| 3 | 扩展能力 | **包含 MCP + CLI + Skill** |
| 4 | 检索 | **支持远端接入 + 直接支持 FTS5** |
| 5 | 命名 | **儒牛知识库**（appname: `runiu-kb`） |

## 1. 参考实现指纹（喵喵知识库实测）

服务探测 `meowkb.pcfast.heiyu.space`（懒猫 ingress，仅 `/api/health` 免认证放行）：

```json
{"status":"ok","service":"lkb","version":"0.0.4",
 "sqlite":{"ok":true,"version":"3.46.1","fts5":true},
 "dataDir":"/data","collections":0,"documents":0,"readyDocuments":0,
 "memories":0,"threads":0,"queue":{"concurrency":1,"queued":0,"processing":false}}
```

- **技术栈**：FastAPI + uvicorn，数据目录 `/data`，队列并发=1（异步解析任务队列）
- **数据模型**：`collections`（知识库/空间）→ `documents`（文档）→ `document_chunks`（分块）；另有 `memories`、`threads`、`queue`
- **检索**：SQLite FTS5 全文检索（无向量库）
- **认证**：`Www-Authenticate: Bearer`，错误文案「缺少 Authorization: Bearer \<token\> 或合法的应用间委托头」→ 同时接受 Bearer token 和懒猫应用间委托头
- **来源**：通吃 PDF、Word 与网页；联动懒猫网盘及喵喵搜索多源抓取
- **关键词**：知识库, AI搜索, PDF解析, OCR, MCP

> 源码本机不可达（`/vol1/@apphome/...` 是懒猫 box 路径，本容器只有 /appvar 根），以上为实测指纹。

## 2. 架构选型

### 2.1 运行时：纯标准库 Python（飞牛原生范式）

飞牛 fnOS 系统自带 python3（实测测试机 3.11.2，sqlite 3.40.1，FTS5 可用）。**不自带依赖、不用 docker**：

- 后端：`http.server.BaseHTTPRequestHandler` + `socketserver.ThreadingMixIn + UnixStreamServer`（仿 runiu-security server.py）
- 只监听 unix socket（`$TRIM_APPDEST/app.sock`），零 TCP 端口，经飞牛统一网关访问
- 非 root：`config/privilege` 声明 `run-as: package`
- 数据目录：`$TRIM_PKGVAR`（飞牛保证包用户可写）

### 2.2 文档解析：纯标准库实现（无 pypdf/python-docx）

| 格式 | 方案 | 说明 |
|------|------|------|
| PDF | 纯标准库 PDF 文本提取 | 解析 xref/stream，FlateDecode（zlib）解压，Tj/TJ 操作符提取文本；扫描件（无文本层）标记为需 OCR（Phase2） |
| Word (.docx) | zipfile + XML 解析 | docx = zip，`word/document.xml` 提取 `<w:t>` 文本节点 |
| HTML | html.parser | 去 script/style，提取正文文本 |
| Markdown | 正则清洗 | 去标记符，保留结构 |
| 纯文本/代码 | 直接读 | utf-8 容错解码 |

### 2.3 分块：段落 + 句子边界（仿 meowkb chunker.py）

- `DEFAULT_CHUNK_SIZE = 800`，`DEFAULT_CHUNK_OVERLAP = 120`
- 先按段落（空行）切，段落超长再按句子边界（。！？.!?）切，相邻块保留 overlap

### 2.4 检索：FTS5 关键词 + 可选语义

- **MVP**：SQLite FTS5 全文检索（`document_chunks` 建虚拟表，`MATCH` 查询，bm25 排序）
- **远端接入**：设置页配置 OpenAI 兼容 embedding 端点（base_url + api_key + model），对 chunk 向量化存 `document_chunks.embedding`（JSON 数组），检索时算余弦相似度，与 FTS5 结果融合（RRF 或加权）
- 未配置 embedding 时纯 FTS5，配置后自动升级为混合检索

### 2.5 认证与远端接入

- **飞牛网关认证**：`X-Trim-Userid` 头识别用户（仿 runiu-security）
- **Bearer token**：设置页签发 API token，供 CLI / MCP / 远端接入使用（仿 meowkb 双认证）
- **应用间委托**：飞牛统一网关同组身份连入 socket（`chmod 0o660`）

## 3. 功能范围

### MVP（v0.1.0）

1. **知识库（空间）管理**：创建/重命名/删除知识库，每个知识库独立文档集
2. **文档上传与管理**：上传 PDF/Word/HTML/MD/TXT，列表、状态（解析中/就绪/失败）、删除、重新解析
3. **异步解析队列**：上传后入队，后台 worker 解析→分块→入库（仿 meowkb queue，并发=1）
4. **FTS5 全文检索**：跨知识库/单知识库搜索，高亮摘要
5. **文档详情**：分块预览、来源信息
6. **设置页**：embedding 端点配置、API token 签发、关于页
7. **飞牛桌面入口**：应用中心图标 + 桌面启动

### Phase 2（团队版 + 增强）

- 团队空间与成员权限
- OCR（扫描件 PDF，调外部 tesseract 或飞牛已有能力）
- 懒猫网盘/飞牛文件联动抓取（授权目录自动入库）
- memories / threads（对话记忆沉淀，仿 meowkb）
- 语义检索调优（重排、多路召回）

### 扩展能力（纳入 MVP 骨架，实现随版本推进）

- **MCP server**：暴露 `kb.search` / `kb.list_collections` / `kb.get_document` 等工具，供飞牛 AI / 外部 agent 调用
- **CLI**：`runiu-kb` 命令行（search / add / list），走 Bearer token + unix socket
- **Skill**：飞牛/懒猫 skill 清单，让 agent 能发现并调用知识库能力

## 4. 数据模型（SQLite）

```sql
-- 知识库（空间）
CREATE TABLE collections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  description TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);

-- 文档
CREATE TABLE documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  content_type TEXT DEFAULT '',
  size_bytes INTEGER DEFAULT 0,
  sha256 TEXT DEFAULT '',
  status TEXT DEFAULT 'queued',        -- queued|processing|ready|failed
  error TEXT DEFAULT '',
  chunk_count INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);

-- 分块（FTS5 虚拟表 + 向量列）
CREATE TABLE document_chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  text TEXT NOT NULL,
  embedding TEXT DEFAULT NULL          -- JSON float 数组，语义检索用
);
CREATE VIRTUAL TABLE document_chunks_fts USING fts5(
  text, content='document_chunks', content_rowid='id', tokenize='unicode61'
);

-- 检索日志（可选，用于调优）
CREATE TABLE search_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT, collection_id INTEGER, results INTEGER, ts TEXT DEFAULT (datetime('now'))
);

-- API token
CREATE TABLE api_tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT NOT NULL UNIQUE,
  label TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now'))
);
```

触发器维护 FTS5 同步（insert/update/delete document_chunks → 同步 fts 表）。

## 5. 后端模块

```
fpk/app/
├── server.py          # HTTP 服务（unix socket）+ 路由 + 静态托管 UI
├── database.py        # SQLite schema + 连接管理（WAL）
├── chunker.py         # 段落+句子边界分块
├── extractor.py       # PDF/Word/HTML/MD/TXT 文本提取（纯标准库）
├── embedder.py        # OpenAI 兼容 embedding 客户端（urllib）
├── search.py          # FTS5 + 向量混合检索
├── queue.py           # 异步解析队列（线程 worker，并发=1）
├── auth.py            # Bearer token + X-Trim-Userid
├── fnos_api.py        # 飞牛开放 API 客户端（授权目录，复用 runiu-security）
├── mcp.py             # MCP server（stdio/sse，Phase2 细化）
├── cli.py             # 命令行入口
└── ui/                # Vue3 构建产物（desktop_uidir）
```

## 6. API 设计（仿 meowkb 路由）

```
GET  /api/health                    # 免认证：status/service/version/sqlite/counts
GET  /api/collections               # 知识库列表
POST /api/collections               # 创建知识库 {name, description}
PATCH /api/collections/<id>         # 重命名/改描述
DELETE /api/collections/<id>        # 删除
GET  /api/documents?collection_id=  # 文档列表
POST /api/documents                 # 上传（multipart 或 base64 JSON）
GET  /api/documents/<id>            # 文档详情 + 分块预览
DELETE /api/documents/<id>          # 删除
POST /api/documents/<id>/reparse    # 重新解析
GET  /api/search?q=&collection_id=&limit=   # 检索
GET  /api/settings                  # 设置（embedding 配置、token 列表）
PUT  /api/settings                  # 更新设置
POST /api/tokens                    # 签发 API token
DELETE /api/tokens/<id>             # 吊销
GET  /api/status                    # 运行状态（队列、解析进度）
```

认证：除 `/api/health` 外，需 `Authorization: Bearer <token>` 或飞牛网关同组身份。

## 7. 前端（Vue3 + Vite）

仿 runiu-security ui-src 范式：
- `ui-src/` Vue3 + Vite，构建产物输出到 `fpk/app/ui`（`base: './'`，`emptyOutDir: false`）
- 页面：知识库浏览 / 文档上传管理 / 搜索 / 设置（embedding + token）/ 关于
- server.py 静态托管 `ui/`，SPA fallback 到 index.html

## 8. 打包与部署（仿 runiu-security）

- `fpk/manifest`：appname=runiu-kb，desktop_uidir=ui，desktop_applaunchname=runiu-kb.main，ctl_stop=true，source=thirdparty，platform=x86，checkport=false
- `fpk/config/privilege`：`run-as: package`
- `fpk/config/resource`：api-scope（trim.file.*，授权目录抓取用）
- `fpk/cmd/main`：start/stop/status，unix socket + 健康检查（仿 runiu-security）
- `fpk/cmd/install_init|upgrade_init|uninstall_init`：零特权清理
- `scripts/pack-fpk.py`：app.tgz（无 app/ 前缀）+ manifest checksum(md5) + ICON + cmd + config
- `scripts/deploy.sh`：fnpack build（显式 --key/--cert 签名）+ unshare -r uid0 + 真机验证
- 真机：fnos-testbox（192.168.11.127），经 pod-left 跳板（fnos-ssh）

## 9. 关键约束（飞牛红线）

- 禁止 run-as=root 长期运行服务（run-as=package）
- 禁止 chmod 777、特权容器
- 文件接口走飞牛统一网关（unix socket），零 TCP 端口
- 数据目录 `$TRIM_PKGVAR`，不写 /etc /opt /usr /var/lib
- 回调脚本永远 exit 0（非零回滚安装）
- fnpack build 必须显式传 --key/--cert（否则静默无签名包）
- wizard/install 必须是文件不是目录
- 图标：桌面读 `/var/apps/<appname>/ICON.PNG`，应用中心用 `ICON_256.PNG`

## 10. 里程碑（实际执行记录，2026-12-22）

| 版本 | 内容 | 真机 E2E |
|------|------|------|
| v0.1.0 | MVP：空间/文档/解析队列/FTS5 检索/设置页/桌面入口 | verify_install 15/15 |
| v0.1.1 | 语义检索（embedding 配置 + 余弦融合）+ MCP server（stdio）+ CLI + Skill；修复桌面打开 404 | verify_install 15/15 |
| **v0.2.0** | **reparse + OCR（远端 PaddleX 兼容服务，扫描版 PDF 逐页 / 图片直送）+ queue.processing 字段 + 队列 kick 唤醒 + 图片类型上传** | **e2e_testbox 11/11 + verify_install 15/15** |
| v0.3.0 | 授权目录抓取闭环（crawler.py 增量扫描 + 周期调度 + 越界防护 + sha 判重；飞牛 ACL 授权 + 包用户 POSIX 直读）+ memories/threads 模型 + 全库搜索修复（collectionId 缺省被当成 0） | e2e_testbox 49/49 + verify_install 15/15 |
| **v0.4.0** | **团队多用户与权限：飞牛网关注入 `X-Trim-Userid` 自动建档、私有/共享知识库、reader/editor/admin/owner 四级角色、全库检索按权限隔离、用户管理页；MCP/CLI 同步 5 个权限工具；单连接 db 修复 fd 泄漏** | **e2e_testbox 87/87 + verify_install 15/15** |
| **v0.4.1** | **修复 v0.3.0/v0.4.0 前端整页全黑（`async function render()` 被误删，点菜单无反应）；新增 `scripts/check_ui.py` UI 静态门禁（onclick/导航引用的函数必须已定义）并接入 deploy.sh 打包前 + E2E** | **e2e_testbox 88/88 + verify_install 15/15；正式机 fnos-heiyu health/render/非 root/零端口 ✓** |

### v0.3.0 授权目录机制（测试机全链路实证）
- **真实机制 = ACL 授权 + 包用户 POSIX 直读**，不是 API 代理读文件。`trim.file.list/read` 均 Not Found；`fnos_api.user_folders(uid)`（`trim.file.getUserAccessibleFolders`，uid=0 报 Appstore Error，需用本机普通用户 uid 1000）+ `shared_folders()` 返回授权根列表。
- crawler 只读原文件（复制入库解析，不改原文件）；sha256 判重；授权回收后目录自动标错并暂停；后台调度器每 60s 检查到期源；源路径必须在 `authorized_roots()` 内（`is_under`）。

### v0.4.0 权限模型
- **零迁移设计**：`collections.owner_uid` 默认 0 = 全局共享（老数据人人可编辑）；`visibility` shared/private；`collection_members(collection_id, uid, role)` 四级 reader<editor<admin<owner；`users(uid, username, role owner/admin/member, disabled)`。
- **超级视角**：Bearer token（远端接入）或 uid=0（后台调度）= owner，不受角色限制；飞牛网关注入 uid 的登录用户按角色校验（`_require(cid, need)`）。
- **隔离范围**：知识库列表只返回可见库；文档列表/搜索全库模式过滤无权结果；搜索指定库需 reader；上传/删除/reparse 需 editor；改库需 admin；删库/成员管理需 owner；用户管理需 admin（改角色需 owner）。
- **踩坑**：`_q_int` 的 default 之前固定 0，导致 `collectionId` 缺省时变成 `collection_id=0` 永远无命中（v0.1.0 就存在，所有测试都带 `--collection 1` 所以没暴露）；现显式传 `default=None` 表示「不限制」。
- **踩坑**：HTTP handler 每请求一个线程，`threading.local` 缓存 sqlite 连接会无限泄 fd（实测 5 分钟 90+ fd）→ 改单连接 + RLock（`check_same_thread=False`），知识库写入量小完全够用。
- v0.4.0 未纳入（推 v0.5.0）：多源抓取（联动搜索）、上传类型扩展（.doc/.pptx/.xlsx/.epub）。

### v0.4.1 前端全黑事故复盘
- **现象**：用户打开应用「切换菜单没反应，都是黑的」。
- **根因**：写 `views.sources` 时用 `const views = {};` 作 edit 锚点替换，把锚点后面的整个 `async function render()` 定义（含导航高亮 + `main.innerHTML = await views[state.view]()`）误删。`views.xxx` 全是 async 函数，没有 render 就永远没人调用它们。
- **为什么漏检**：E2E 和 verify_install 只 grep `views.sources` / `openMembers` 等**字符串存在**，从没在浏览器里执行过 UI；render 缺失不影响任何字符串匹配。
- **修复 + 防复发**：`scripts/check_ui.py` 解析 `<script>` 收集已定义标识符（function/const/let/var/解构/views.x=/state.x=），对比 `on*="..."` 属性和裸调用，报出未定义的；并要求 `render/go/api/toast/esc/showModal/hideModal/setupUpload/loadMe` 必须存在、导航 `data-view` 必须有对应 `views.x`。已接入 `deploy.sh`（打包前 exit 1）和 `e2e_testbox.sh`（把真机取到的 HTML 喂进去）。对 v0.4.0 原文件验证：准确报出 `关键函数缺失: ['render']`。
- 残余风险：check_ui 只能挡「引用未定义」，挡不了运行时异常（如 API 返 null 导致 `.map` 报错）。后续可用 node 跑一遍 `views.*()` 配 mock api 做真实渲染测试。

### v0.5.0 多源网页抓取与上传类型扩展
- **多源抓取（`webfetch.py`）**：零依赖标准库 `urllib.request + ipaddress + html.parser` 实现单 URL 预览（`POST /api/fetch`）、单 URL 幂等入库（`POST /api/documents` 带 `url`）、同站 BFS 网站抓取源（`sources.kind='web'`，支持 `depth`/`max_pages`/`allow_private`）。
- **SSRF 防护**：DNS 解析全部 A/AAAA 后用 `ipaddress` 校验，默认阻断回环/私网/链路本地/未指定/组播/保留地址及非 `http(s)` scheme；仅 `allowPrivate=true` 显式放行内网靶站。限制单页 5MB、20s 超时。
- **正文提取与 URL 去重**：优先提取 `<article>/<main>`，剔除 `<script/style/nav/footer/header/aside/head>`；`normalize_url` 去 fragment 并将末段 `index.html|htm|php` 归一为目录，防止 `/` 与 `/index.html` 重复入库。
- **文件落盘与队列竞态修复**：`documents` 表新增 `source_url` 列（兼容老库）；网页副本按 URL sha256 前 24 位写入 `uploads/web/`，**先落盘再建行**，避免队列线程抢跑报「源文件不存在」；查重键改用 `normalize_url(source_url)`。
- **上传类型扩展（`extractor.py`）**：纯标准库 `zipfile` + 正则实现 `.pptx`（按 slideN 序号提取 `<a:t>`）、`.xlsx`（回填 `sharedStrings.xml` 行列输出）、`.epub`（按 `container.xml → OPF spine` 顺序提取正文）。旧 `.doc`（OLE2 二进制）因零依赖红线暂不纳入。
- **测试防呆**：新增 `scripts/run_e2e.sh`（一键上传脚本+素材 → 打印本地/远端 sha1 指纹防止跑旧版 → root 执行）与 `scripts/make_fixtures.py`（自动生成真实中文扫描件素材）。

### v0.2.0 OCR 架构决策
- 飞牛本机无 OCR 能力：测试机无 tesseract/pdftotext/pdftoppm；飞牛 `ai_manager` gRPC socket 是 root-only，第三方包无权访问 → **必须走远端 OCR 服务**。
- 协议：`POST {base}/ocr/raw`，`Content-Type: image/png|jpeg`，body=原始字节 → `{"model":"PP-OCRv6_small","results":[{"text","confidence","box"}],"timing"}`（实测 pod-right pp-ocrv6，中文识别置信度 0.93）。404/405 时回退 PaddleX JSON 协议 `POST {base}/ocr {"file":b64,"fileType":1}`。
- 扫描版 PDF：`extractor.extract` 返回 `("", needs_ocr=True)` → `ocr.ocr_pdf` 解出内嵌图片流（纯标准库解析 PDF XObject，FlateDecode/DCTDecode 均支持）逐页送 OCR → 文本按页拼接 → 正常分块入库，note 记 `扫描版 OCR n/m 页`。
- 图片文件（png/jpg/bmp/tiff/webp）：ingest 先判 `is_image`，**不经 extractor**（避免 latin-1 兜底把二进制噪声当文本）直送 OCR，note `图片 OCR`。
- 未配 OCR 时：扫描版/图片置 failed 并给明确文案「请在设置里填写 ocr_base_url」，不留半成品 chunk。
- 降权跑 CLI/MCP 的测试辅助：`scripts/as_appuser.py`（root 下 `preexec_fn` setgid/setuid，不依赖 sudo -u/runuser/setpriv——测试机 sudoers 不允许 root 再 sudo）。

### v0.6.0 AI 能力中心（设备感知推荐 + 驱动/依赖安装入口）

#### 背景（用户 m03191 需求）
飞牛应用中心「驱动 / AI 引擎」页有：AMD ROCm 7.2、飞牛AI引擎(AMD MIGraphX)、AMD-Container-Toolkit、NVIDIA CUDA Runtime、NVIDIA Container Toolkit、open-vm-tools 等。用户要求：软件内提供这些依赖的安装入口，结合当前设备信息推荐；并提供 CPU 方案下的 OCR。

#### 实证（测试机 fnos-testbox，root 实测 2026-12-23）
- **硬件**：AMD Ryzen 7 PRO 8845HS + Radeon 780M iGPU，AVX512F，无 `/dev/kfd`、无 NVIDIA；`/dev/dri/renderD128` `crw-rw---- root:render`，**render 组空**。
- **ai_manager**（飞牛 AI 引擎，Go 二进制 28MB，root 运行）：三硬件后端 NVIDIA CUDA（驱动 580/610）/ **AMD MIGraphX + ROCm 7.21** / Intel OpenVINO，另 rk3588 NPU / Ryzen AI XDNA / Qualcomm QNN；模型 `txt2vec_medium`（文本向量化）、`img2vec`、`det_model/rec_model`（OCR）。**对外只有 root-only unix socket**（`/var/run/ai_manager_system.sock`、`_internal.sock`），第三方应用无权调用。
- **系统库**：OpenCV 4.6（core/imgproc/imgcodecs）有；**onnxruntime / tesseract / pdftotext 均无**；Python 3.11 标准库可用。
- **结论**：①第三方应用不能用「飞牛 AI 引擎」的 OCR/向量化，只能做安装入口引导；②GPU 路线在这台机器（iGPU + 无 kfd）跑不起来；③**CPU 路线是默认**，GPU 是可选加速。

#### 方案：三层能力中心

**第一层：设备感知（`fpk/app/sysinfo.py`）**
- 纯标准库采集：`/proc/cpuinfo`（型号、核数、AVX2/AVX512）、`/proc/meminfo`、`ls /dev/dri /dev/kfd /dev/nvidia*`、`lscpu` 无需 root；读 `/usr/trim/` 下的驱动包名/版本（`dpkg -l` 仅列名匹配 `amd.rocm|migraphx|nvidia-runtime|cuda-|openvino`）。
- 输出结构化 `device_profile`：`{cpu:{vendor, model, cores, avx2, avx512}, mem_mb, gpu:[{vendor: amd|nvidia|intel, name, device_node, accessible}], ai_engine:{installed, backends}, opencv: bool}`。
- **推荐矩阵**：
  | 设备 | OCR 推荐 | 向量化推荐 | 说明 |
  |------|---------|-----------|------|
  | 无 GPU / iGPU 不可达 | **CPU：PaddleOCR-json 或 RapidOCR（onnxruntime CPU）** | CPU：`txt2vec` 走远端服务或 `gguf` 小模型 | 默认路线，本机实测场景 |
  | NVIDIA 独显 + CUDA Runtime | 飞牛 AI 引擎（需用户确认开放网关）或自建 PaddleOCR GPU | 同左 | 最高吞吐 |
  | AMD 独显 + ROCm/MIGraphX | 同上 | 同左 | 需 `/dev/kfd` 可达 |
  | Intel iGPU + OpenVINO | OpenVINO PP-OCR | OpenVINO bge | 需 render 组权限 |
  | 任意 + 远端 OCR/embedding 已配 | 沿用远端 | 沿用远端 | v0.2.0/v0.1.1 已有 |

**第二层：依赖安装入口（`/api/ai/deps`）**
- **不自己下载/安装驱动**（飞牛红线：不写系统目录、非 root），而是：①检测已装 → ②未装时给出**应用中心深链** `trim://appcenter/driver/<pkg>` 与「复制包名」按钮；②对**纯用户态**依赖（PaddleOCR-json 发行包 = onnxruntime + 模型，解压即用，无需 root）提供「一键安装到 `$TRIM_PKGVAR/ai/`」：后端 `POST /api/ai/deps/install {name}` 从 GitHub Releases 下载校验 sha256 → 解压到应用数据目录 → 落盘 `installed.json`。③运行中检测：`POST /api/ai/deps/{name}/test` 返回延迟/识别样例。

**第三层：运行时抽象（`fpk/app/ocr_runtime.py`，接口化）**
- 统一 `OCRProvider` 接口：`available() / ocr_image(bytes, lang) -> text`。实现：`RemoteOCR`（v0.2.0 已有，PaddleX 兼容）、`LocalPaddleJson`（子进程调 `$TRIM_PKGVAR/ai/paddleocr-json/`，stdout JSON）、`LocalTesseract`（若系统有，`pytesseract` 不引入，直接子进程）。
- 嵌入向量同样抽象 `EmbedProvider`：`RemoteEmbed`（OpenAI 兼容，已有）、`LocalGGUF`（预留）。
- 设置页「AI 能力中心」：设备卡（CPU/内存/GPU/AI 引擎/OpenCV）+ 推荐路线卡 + 各能力当前状态（远端/本地/未配置）+ 安装入口与测试按钮。

#### 为何不直接调 ai_manager
- socket root-only（0660 root:root 实测），第三方包无权；即便同机也是跨应用边界，飞牛官方未开放。提供「安装入口 + 推荐」而非「替代」，与平台职责对齐。

#### 里程碑
- v0.6.0：sysinfo.py + 设备感知 + 依赖检测/安装入口（用户态包）+ OCRProvider 抽象 + 本地 PaddleOCR-json CPU provider + 设置页 AI 能力中心 + E2E（检测准确性 / SSRF 防护下载 / 推荐矩阵逻辑单测）。