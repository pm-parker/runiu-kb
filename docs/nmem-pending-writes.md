# nmem 待写队列（服务端 local_graph_identity_recovery_required 恢复后执行）

> 现象：nmem 读路径正常（search/doctor ok），写路径 503 `local_graph_identity_recovery_required, retryable=false`。
> CLI 0.10.117 无 offline repair backend；本容器无 app.log（remote 模式，服务在 host.lzcapp:14242）。
> 恢复手段（按序尝试）：①升级完整 Nowledge Mem 包 + CLI（server 已 v0.10.145，cli 0.10.117→0.10.139 可升）后 `nmem repair --api-url http://host.lzcapp:14242`；②服务端（懒猫应用）内执行修复；③`nmem reconcile-roots`（需停服，慎重）。
> 最后确认：2026-12-30 仍 503。

## 1. update 权威条（按 mem-search-before-save 规则，扩写不新建）

```bash
nmem memories update 27dfa811-4665-4aba-8e9e-c588807b707c --content '儒牛知识库 runiu-kb 当前交付状态（2026-12-30）

【版本】v0.12.2 已交付。GitHub https://github.com/pm-parker/runiu-kb（origin，main=3456ee5，tags v0.2.0~v0.12.2，各 release 挂 dist/*.fpk）。Gitea 192.168.11.180 仍 No route to host（恢复后 git push gitea main --tags 补镜像）。

【版本线】v0.2.0 reparse+远端OCR → v0.3.0 授权目录抓取+memories/threads → v0.4.0 团队多用户四级权限 → v0.4.1 render()误删修复+check_ui门禁 → v0.5.0 网站BFS抓取+PPT/Excel/EPUB → v0.5.1 UI v4重设计（记忆d455d585：否决渐变/emoji图标/蓝紫）→ v0.6.0 AI能力中心（设备感知+驱动安装入口+本地CPU OCR PaddleOCR-json）→ v0.7.0 全设备兼容（资产矩阵arch×glibc×mem；ARM无PaddleOCR官方包→tesseract；部署远端md5硬校验）→ v0.8.0 检索对齐Qsirch（运算符+facets+历史+排除glob）→ v0.9.0 知识提炼+知识图谱+批量范围建源 → v0.9.1 图片PDF流守卫480×+Rust化评估（不重写）→ v0.10.0 工作事件层（自动埋点+记忆反馈+±记忆对照实验）→ v0.11.0 总览工作动态 → v0.12.0 LLM真摘要蒸馏（OpenAI兼容端点可选，未配置回落启发式）→ v0.12.1 真实语料质量四修（繁→简归一t2s.py/Gutenberg头尾+arXiv参考文献样板过滤/术语连接字防护/引用过滤）→ v0.12.2 UI/UE全链路走查（hash路由/滚动恢复/空库守卫/防重复点击/队列自动刷新/搜索统计/图谱平移缩放）+E2E队列治理（历史fixture轮询清理+等待420s）。

【架构】纯标准库Python（无pip）、unix socket+飞牛网关、零端口零特权、包用户身份；SQLite FTS5 trigram。模块：server/database/extractor/ingest/ocr/ai_deps/sysinfo/webfetch/crawler/distill/event_distill/llm/embedder/t2s/query_parser/mcp/cli；前端单文件ui/index.html无框架无构建。

【部署】测试机fnos-testbox=192.168.11.127（VM 2核3.9GB tier=cpu）、正式机fnos-heiyu=192.168.11.147（8845HS 16线程 92GB，780M可见，有tesseract）。均running v0.12.2。凭据~/.config/fnos/{testbox,admin}.passwd（600）。deploy.sh只认FNOS_TARGET env（位置参数被忽略，曾误把正式机包部署到测试机）；scp -O；fpk落~。`bash scripts/run_e2e.sh [target]`一键真机E2E；verify_prod.sh需scp到heiyu以root跑（本机直跑socket路径不存在）。

【验证】v0.12.2：测试机E2E 168/168；正式机verify 5/5；check_ui 232标识符/114调用点；ui_shots 9视图0错误。门禁三件套：check_ui（静态）/ui_shots（Playwright真实渲染）/deploy远端md5。todo 63项全部completed。

【设计契约】架构/流程/踩坑全量在repo docs/dev-playbook.md（新会话先读）；UI问题清单docs/ui-ux-review.md；Rust决策docs/rust-evaluation.md；平台愿景docs/memory-platform-vision.md。

【平台实证】飞牛授权目录=ACL+包用户POSIX直读；ai_manager仅root socket第三方不可调；/dev/dri常空+VM无kfd→CPU默认；PaddleOCR-json无ARM预编译→ARM走tesseract；应用中心升级API返新版本号≠真装上（verification=invalid仍返成功）必须md5校验；本地LLM推荐heiyu跑qwen2.5:7b+bge-m3（用户暂不装）。' --labels tier-l1 --labels decision-tag:project-state --labels conflict-state:clean
```

## 2. add 新增沉淀条（3 条，均先 search 去重）

### 2a. E2E 队列污染教训（新）
```bash
nmem memories add --title "E2E 队列污染：并发=1 的解析队列被历史积压挤爆断言" --contribute "runiu-kb E2E 从 163/167 反复失败全是「解析超时」：测试机积压历次手动/E2E 的 50 张 scan.png + 真实扫描版 PDF，并发=1 队列消化 3-5 分钟，180s 等待窗口不够，队尾文档 timeout。排查链：health.queue.queued=78 → 按 collection/文件名 Counter 定位来源 → 确认是测试库(1)积压而非功能 bug。治本：①E2E 开头按「测试文件名指纹」轮询删净历史 queued/failed fixture（上限 6 轮，绝不碰用户真实文档）；②关键 wait_ready 180→420s；③固定 sleep 3 改轮询。教训：单消费者队列 + 真实 OCR 耗时的系统，E2E 必须先清场再计时，且断言要区分「功能坏」vs「排队慢」。" --unit-type learning -i 0.7 --labels tier-l1 --labels decision-tag:testing --labels conflict-state:clean
```

### 2b. UI/UE 走查方法论与问题模式（新）
```bash
nmem memories add --title "runiu-kb UI/UE 整体走查：16 问题的四类模式与修复清单" --contribute "用户要求「整体走查交互和UI UE，链路动线体验」时的方法：通读单文件前端逐视图审计 + 产出 docs/ui-ux-review.md 分级清单（P0/P1/P2），再按 Playwright 截图逐视图复核。发现的问题归四类：①动线（无 hash 路由刷新丢状态、重渲染跳顶、空库时上传/建源/抓取 select 静默为空→创建必败却无提示）；②反馈（安装依赖/扫描源可重复点击、队列有排队文档页面不自动刷新要手点）；③信息密度（搜索结果无 total/用时/截断提示、文档列表>50 条无提示、分块弹窗只 20 块无法全看）；④图谱可用性（节点堆叠、标签覆盖、不可缩放）。修复原则：守卫前置（引导到正确页而非报错）、状态可见（loading/disabled/自动刷新）、截断必提示。门禁：check_ui 只能挡引用未定义，挡不了运行时异常，必须配 ui_shots 真实渲染 0 错误。" --unit-type procedure -i 0.7 --labels tier-l1 --labels decision-tag:ui-ux --labels conflict-state:clean
```

### 2c. 单文件前端 edit 锚点事故模式（新）
```bash
nmem memories add --title "大文件 edit 用短锚点误删邻块：render() 与 showModal 引号两起事故" --contribute "index.html 单文件 1400+ 行用 edit 工具连续多处改时的两起真实事故：①v0.3.0 用 const views = {}; 作 oldText 锚点，连带把紧随其后的整个 async function render() 定义删掉→全站菜单点击无反应（v0.3.0/v0.4.0 两版 E2E 均未拦住，因为 E2E 只 grep 字符串存在未真执行 UI）；②v0.12.2 用 showModal(..., \` 作锚点插入守卫行时把模板字符串引号闭合弄坏（\"新建目录抓取源\`, \`）。预防：a) 锚点必须含完整语法单元且 newText 逐字复制 oldText 未变部分；b) 每次 edit 后 node --check 提取的 <script>（python 正则抽 script→/tmp/_ui.js）；c) 门禁三件套 check_ui+ui_shots 真实渲染+真机 HTML 喂入；d) 对同一文件多处改动优先用 python 脚本 assert count==1 再 replace。" --unit-type learning -i 0.7 --labels tier-l1 --labels decision-tag:editing-safety --labels conflict-state:clean
```

## 3. 写后收尾
- 对 6006079c（v0.5.0 事件条）与 ff19489a（v0.5.0 能力条）：已被权威条覆盖，`nmem memories deprecate <id> --reason "已并入 27dfa811 权威状态条" --replacement 27dfa811-4665-4aba-8e9e-c588807b707c`
- 执行顺序：先 §1 update（权威条），再 §2 三条 add，最后 §3 deprecate
