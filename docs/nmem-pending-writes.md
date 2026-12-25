# nmem 待写队列（服务端 local_graph_identity_recovery_required 恢复后执行）

> 现象：nmem 读路径正常（search/doctor ok），写路径 503 `local_graph_identity_recovery_required, retryable=false`。
> CLI 0.10.117 无 offline repair backend；本容器无 app.log（remote 模式，服务在 host.lzcapp:14242）。
> 恢复手段（按序尝试）：①升级完整 Nowledge Mem 包 + CLI 后 `nmem repair --api-url http://host.lzcapp:14242`；②服务端（懒猫应用）内执行修复；③`nmem reconcile-roots`（需停服，慎重）。

## 1. update 权威条（按 mem-search-before-save 规则，扩写不新建）

```bash
nmem memories update 27dfa811-4665-4aba-8e9e-c588807b707c --content '儒牛知识库 runiu-kb 当前交付状态（2026-12-24）

【版本】v0.9.1 已交付。GitHub https://github.com/pm-parker/runiu-kb（origin，main + tags v0.2.0~v0.9.1，9 个 release 各挂 dist/*.fpk）。Gitea 192.168.11.180 仍不可达。

【版本线】v0.2.0 reparse+远端OCR → v0.3.0 授权目录抓取+memories/threads → v0.4.0 团队多用户四级权限 → v0.4.1 render()误删修复+check_ui门禁 → v0.5.0 网站BFS抓取+PPT/Excel/EPUB → v0.5.1 UI v4重设计（记忆d455d585：否决渐变/emoji图标/蓝紫）→ v0.6.0 AI能力中心（设备感知+驱动安装入口+本地CPU OCR PaddleOCR-json）→ v0.7.0 全设备兼容（资产矩阵arch×glibc×mem；tesseract系统包路线；部署远端md5硬校验防假成功）→ v0.8.0 检索对齐Qsirch（FTS5运算符AND/OR/NOT/引号/括号+facets+搜索历史+抓取排除glob；excludeGlob三端贯通）→ v0.9.0 知识提炼+知识图谱（extract_terms中文n-gram+共现KG；kg_entity/kg_edge表+FTS5回溯；/api/kg与redistill；力导向SVG图谱视图；多目录/整池批量建源batch_entries）→ v0.9.1 图片PDF流守卫480×（1.2s→2.5ms）+Rust化评估docs/rust-evaluation.md（结论：不整体重写，search()/distill()保持单函数签名预留sidecar）。

【部署】测试机fnos-testbox=192.168.11.127（VM 3.9GB tier=cpu）、生产机fnos-heiyu=192.168.11.147（94GB 3GPU节点 有tesseract）。均running v0.9.x。凭据~/.config/fnos/{testbox,admin}.passwd（600）。deploy.sh不接位置参数只认FNOS_TARGET env（曾因位置参数把正式机包部署到测试机）；scp -O兼容+sftp坏的生产机；fpk落~不落/tmp。

【验证】真机E2E递增：109→121→128→146→148/148；红线15/15每版必跑；E2E必须含真实链路（真下载124MB+sha256+真OCR入库检索），门禁三件套check_ui+ui_shots(Playwright真实渲染)+deploy远端md5。

【设计契约】纯标准库Python、unix socket+飞牛网关、零端口零特权、包用户身份；SQLite FTS5；架构/流程/踩坑全量沉淀在repo docs/dev-playbook.md（下一个会话先读它）。

【平台实证】飞牛授权目录=ACL+包用户POSIX直读（trim.file.*不存在）；AI引擎ai_manager仅root socket第三方不可调（OCR/txt2vec在里头）；/dev/dri常空+VM无kfd→CPU默认路线；PaddleOCR-json无ARM预编译（issue #689）→ARM走tesseract；应用中心升级API返新版本号≠真装上（verification=invalid拒签仍返成功）必须md5校验。' --labels tier-l1 --labels decision-tag:project-state --labels conflict-state:clean
```

## 2. add 流程沉淀条（若 update 失败则独立成条）

```bash
nmem memories add --title "runiu-kb 交付流程沉淀 dev-playbook" --contribute "儒牛知识库（runiu-kb）v0.9.1 已交付。开发/部署/发版全流程与踩坑沉淀在 repo docs/dev-playbook.md（设计红线/工具链/门禁链/E2E规范/纯标准库代码约定/飞牛平台实证），下一个会话接手先读它。Rust 决策在 docs/rust-evaluation.md。" --labels tier-l1 --labels decision-tag:engineering-procedure --labels conflict-state:clean
```

## 3. 写后收尾
- 对 6006079c（v0.5.0 事件条）与 ff19489a（v0.5.0 能力条）：已被权威条覆盖，`nmem memories deprecate <id> --reason "已并入 27dfa811 权威状态条" --replacement 27dfa811-4665-4aba-8e9e-c588807b707c`
