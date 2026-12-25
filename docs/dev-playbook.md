# 儒牛知识库 开发手册（Playbook）

> 面向下一个接手的人（或下一个会话的 agent）。记录"怎么做"和"为什么这样做"——不记录"做了什么"（那在 CHANGELOG）。
> 每版交付流程固定为：**改代码 → 本地门禁 → 打包部署测试机 → 真机 E2E → 红线回归 → 正式机 → 文档 → tag/release**。任何一环不过不进下一环。

## 一、设计红线（来自飞牛官方规范 + 真机踩坑，违反即拒装/拒签）

| 红线 | 来源 | 后果 |
|------|------|------|
| 不用 `run-as=root` 长期运行；安装期特权用 `runuser -u $TRIM_USERNAME` 降权 | 官方文档 | 应用中心拒装 |
| 不 `chmod 777`、不用特权容器 | 官方文档 | 拒装 |
| 文件路径用 `$TRIM_PKGVAR`/`$TRIM_APPHOME`，不硬编码 `/var/apps/...` | 官方文档；旧路径 `/var/apps/.../target` 已废 | 升级后路径失效 |
| 不监听 TCP 端口：unix socket + 飞牛网关 | 红线回归 | 安全审计不过 |
| **纯标准库 Python**，零 pip | 决策（飞牛系统 python3.11 可用，自带依赖 = 多架构 × glibc 矩阵） | 破坏全设备兼容 |
| 以包用户身份运行（非 root） | 红线回归 | verify_install 失败 |

**验证命令**：`scripts/verify_install.py`（15 项红线）+ `scripts/e2e_testbox.sh`。

## 二、工具链（scripts/）

| 脚本 | 作用 | 什么时候用 |
|------|------|-----------|
| `pack-fpk.py` | 打 `.fpk` | 单独打包调试 |
| `deploy.sh` | **一键**：版本一致性检查 → check_ui 门禁 → 打包 → scp → 应用中心升级链路 → 远端 md5 硬校验 → 等待 running | 每次部署 |
| `run_e2e.sh [target]` | **一键真机 E2E**：scp 脚本 → sudo 执行 → 回收结果 | 部署后立即 |
| `e2e_testbox.sh` | 真机 E2E 主脚本（§1–§14，148 用例） | 在目标机 root 执行；由 run_e2e.sh 调 |
| `smoke_local.sh` | 本地冒烟（起 server → 跑 API → 杀） | 改后端后、打包前 |
| `check_ui.py` | **UI 静态门禁**：解析 `<script>`，所有 `onclick`/`data-view` 引用的函数必须定义 | 改 index.html 后 |
| `ui_shots.py` | **真实渲染门禁**：Playwright 逐视图截图 + 抓 console 错误 | 改 UI 后、部署前 |
| `make_fixtures.py` | 生成测试样本（pptx/xlsx/epub/扫描 PDF/靶站） | E2E 前（已内嵌到 e2e） |
| `verify_install.py` | 红线 15 项 | 每次部署后 |
| `verify_prod.sh` | 正式机只读验证 | 正式机部署后 |
| `as_appuser.py` | 以包用户身份跑命令（preexec_fn 降权） | 本地模拟包用户 |
| `fnos_rpc.py` / `install-fpk.py` / `upgrade-fpk.py` / `uninstall-fpk.py` | 飞牛应用中心 RPC 封装 | deploy.sh 底层 |

### 部署目标
```bash
bash scripts/deploy.sh                      # 默认 fnos-testbox
FNOS_TARGET=fnos-heiyu bash scripts/deploy.sh   # 正式机
bash scripts/run_e2e.sh fnos-testbox        # 真机 E2E
```
- ssh 别名在 `~/.ssh/config`；凭据 `~/.config/fnos/{testbox,admin}.passwd`（600，.gitignore 排除）
- `deploy.sh` **不接位置参数**，只认 `FNOS_TARGET` 环境变量（曾因 `deploy.sh fnos-heiyu` 把正式机包部署到测试机）

## 三、版本节奏与门禁

```bash
改代码
  ├─ 后端：python3 scripts/smoke_local.sh        → PASS + 0 traceback
  ├─ 前端：python3 scripts/check_ui.py           → 0 缺失
  │        python3 scripts/ui_shots.py --out /tmp/s   → errors: 0, missing views: none
  └─ 版本号三处对齐：fpk/manifest (L2,L15) + fpk/app/mcp.py (SERVER_INFO) + CHANGELOG
       ↓
bash scripts/deploy.sh                          → 远端 md5 对齐 + status=running
       ↓
bash scripts/run_e2e.sh fnos-testbox            → N/N PASS（新功能必须加用例）
       ↓
verify_install.py 15/15 红线
       ↓
FNOS_TARGET=fnos-heiyu bash scripts/deploy.sh + verify_prod.sh
       ↓
CHANGELOG.md + docs/gap-analysis.md + README 版本节
       ↓
git commit → git tag vX.Y.Z → git push origin main --tags → gh release create vX.Y.Z dist/*.fpk
```

**门禁为什么这么设计**（每条都有事故）：
- `check_ui.py`：v0.3.0 用 `const views = {};` 作 edit 锚点误删了 `render()`，E2E 只 grep 字符串全绿，用户打开全黑。
- `ui_shots.py`：check_ui 只挡"引用未定义"，挡不了运行时异常（API 返 null → `.map` 崩）。
- `deploy.sh` 远端 md5：飞牛应用中心**拒签时 API 仍返回新版本号**（`verification=invalid`），脚本只看 `installed` 字段 → 假成功，正式机磁盘还是旧包。
- E2E 必须含**真实链路**：§13 真下载 124MB + sha256 + 真识别，不是 mock。

## 四、E2E 用例规范（e2e_testbox.sh）

- 全脚本 **硬编码路径**（如 `/tmp/kbfix`），不引用 `$VAR`——曾因 `$FX` 未定义 + `set -u` 整段崩
- 每个新功能：**正向 + 反向（403/422/幂等）+ UI 字符串 + MCP 工具名** 四件套
- 多用户段用 `X-Trim-Userid` 头模拟（1001/1002/1003），集合 id **动态锚定**不硬编码
- 授权目录：遍历 `TRIM_DATA_ACCESSIBLE_PATHS` + `kbtest` 候选，包用户可 listdir 的才用（正式安装包带 ACL deny）
- 脚本设计为**在目标机 root 执行**（socket 0660），本机用 `run_e2e.sh` 推送
- `j()` 辅助函数在 `[http_code]` 后缀时 JSON 解析失败——这是已知误报，403 用 `[403]` 字符串匹配验证

## 五、代码约定（纯标准库下踩出来的）

| 场景 | 做法 | 原因 |
|------|------|------|
| PDF 图片流 | 对象字典含 `/Image`/`/DCTDecode` 直接跳过 | 二进制熵含 `Tj` 字节触发回溯正则，1.2s→2.5ms |
| 大数据搜索 | 先 `bytes.find` 廉价锚点再跑正则 | memchr 思想的标准库版 |
| SQL | 完整字面量，不拼接 | 拼接触发 lens SQL 注入误报 |
| SQL `''` 转义 | `DEFAULT ''` 数清引号 | 多一个引号 → `near "reader"` 语法错误 |
| 状态文件 | 写前用 `spec.get("url")`，asset 重构后 key 会变 | v0.7.0 KeyError 500 |
| FTS5 探针 | 独立 `:memory:` 连接 | 业务连接上 CREATE/DROP 与 ingest 抢锁 → 误报 false |
| SQLite 连接 | 单连接 + RLock + `check_same_thread=False` | threading.local 缓存导致 fd 泄漏 |
| OCR 子进程 | `cwd=<pkg>` + `LD_LIBRARY_PATH=<pkg>/lib` + gflags `-port -1` | 用户态加载 so，零端口 |
| 进程杀 | pidfile 精确 kill | `pkill -f "python3 server.py"` 匹配自身 shell → exit 143 |

### 前端（index.html，单文件）
- 设计契约（记忆 `d455d585`）：**否决**大圆角 14px+、彩色渐变、发光阴影、玻璃拟态、emoji 图标、蓝紫默认配色；**用** 扁平 SVG 图标、细线边框、单色主色、tabular-nums
- `views.*` 全 async；`render()` 是唯一入口，按 `data-view` 分发
- API 调用统一 `api(method, path, body)`，错误走 toast
- 改完必跑 `check_ui.py` + `ui_shots.py`

### 架构分层（fpk/app/）
```text
server.py        路由分发 _api → _route_{collections,documents,sources,search,ai,users,...}
database.py      SCHEMA_VERSION 递增 + migrate；FTS5 虚表；每方法完整字面量 SQL
extractor.py     pdf/docx/pptx/xlsx/epub/html/txt 纯标准库解析；needs_ocr 标记
ocr.py           is_image / ocr_pdf / configured；调 ai_deps provider 链
ai_deps.py       设备画像 → 路线推荐 → 资产矩阵(arch×glibc×mem) → 下载安装 → Provider
sysinfo.py       CPU/AVX/内存/GPU可达性/AI引擎/驱动清单 → tier
webfetch.py      URL 抓取 + extract_article + SSRF 守卫
crawler.py       目录 BFS + fnmatch 排除 glob
distill.py       知识提炼：extract_terms 中文 n-gram + 共现 → kg_entity/kg_edge
query_parser.py  FTS5 运算符 AND/OR/NOT/"精确"/()
search.py        FTS5 + facets + 可选远端 embedding 余弦融合
ingest.py        队列 worker（并发 1）：extract → OCR → chunk → FTS5 入库
mcp.py / cli.py  MCP server（stdio）+ CLI；与 HTTP API 同一 socket
```

## 六、飞牛平台实证知识（不在官方文档里）

- **授权目录** = ACL 授权 + 包用户 POSIX 直读，不是 API 代理读；`trim.file.list/read` 不存在
- **AI 引擎 `ai_manager`** 只开放 root-only unix socket，第三方应用调不到 OCR/向量模型 → 只能做"安装入口 + 引导"，不能替代
- `/dev/dri` render 组常为空、VM 无 `/dev/kfd` → **CPU 是默认路线**，GPU 是可选加速
- PaddleOCR-json **无 ARM 预编译**（官方 issue #689/#958）→ ARM 走 tesseract 系统包或远端
- `trimacl -x2` 删 deny 失败；E2E 不改 ACL，只选可用授权根
- 应用中心升级 API 返新版本号 ≠ 真装上，**必须远端 md5 校验**
- 生产机 sftp 子系统坏，`scp -O` 走旧协议；fpk 落 `~/` 不落 `/tmp/`

## 七、Rust 化边界（docs/rust-evaluation.md）

不整体重写。`search()` / `distill()` 保持单文件单函数签名——若某天真成瓶颈（大规模图布局、深度 PDF），用同签名 Rust `.so` + ctypes 或 unix socket sidecar 替换，Python 层 / 前端 / MCP / CLI 零改动。

## 八、参考项目（本机）
- `~/projects/runiu-security`：飞牛安全中心，unix socket + 网关范式源头
- `~/projects/photocraft-fnos`：docker-compose 路线（本项目**未采用**），`docs/fnos-app-spec.md` 踩坑记录
- 喵喵知识库（懒猫 `cloud.lazycat.app.meowkb`）：对标产品，FastAPI+FTS5，源码不可达，仅指纹级参考
