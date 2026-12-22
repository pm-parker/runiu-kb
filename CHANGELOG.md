# 儒牛知识库（runiu-kb）变更日志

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
