# Rust 化调研与性能优化决策（2026-12-23）

> 起因：用户问「GitHub/推特上有没有更先进的方案？低配机器上能不能用 Rust 写，替代现在的 Python？」
> 方法：两轮 web_search（案例/检索引擎/嵌入方案）+ 本机 profile 实测 + 真机 E2E 回归。

## 一、调研结论（外部证据）

### 1. Rust 重写 Python 的成功案例都是「CPU 密集单点」，不是「整个服务」
| 案例 | 内容 | 收益 |
|------|------|------|
| chiraghasija.cc | 3000 行 Python webhook → 300 行 Rust | P99 340→18ms |
| czeresniowski.dev | Django 队列任务 → Rust | p99.9 4s→40ms（100×） |
| fly.io | 全量 Python→Rust 后 memory leakage 未解决 → 换回 Python + Rust **单热点** | — |
| Prisma | Rust 重写（Tree-sitter fixture 解析慢 25s） | 25s→2ms（12500×） |

**模式**：没有一家整服务重写；都是把一个明确的 CPU 热点做成 Rust sidecar / PyO3 扩展。
风险面：IBM mcp-context-forge #4291 记录了嵌入式 Python-in-Rust 的复杂度陷阱（GIL、生命周期、cachegrand 前车之鉴）；AWA ADR-004 评估后**明确否决** PyO3 选子进程——嵌入式桥的维护成本高于收益。

### 2. 检索引擎候选均不支持本项目的资源约束
| 引擎 | 最低资源 | 结论 |
|------|----------|------|
| Meilisearch | 官方建议 1GB（30 万文档内）；1GB VPS 实测驻留 243MiB/峰值 395MiB | 3.9GB 测试机上占比过高 |
| Tantivy（Rust） | 索引内存 2/3 可控，但整库引入=整服务重写 | 违反「不重写」结论 |
| QuickWit | 面向 TB 级日志搜索 | 场景不符 |
| SQLite FTS5 | 已内置，查询 <10ms | **保留** |

### 3. 可借鉴的「先进方案」是算法，不是语言
- **memchr/ripgrep**：SIMD + 罕见字节预筛（Generic SIMD + Boyer-Moore 思想）+「先找必现 literal 再确认」——两阶段搜索。
- 这些思想在 Python 里可用 `bytes.find`（C 实现，SIMD 级速度）复刻：先找廉价锚点，再跑昂贵逻辑。

## 二、本机实测：语言不是瓶颈，算法是

对当前代码 profile + 假设检验（i5-13500H 容器；测试机 AMD 8845HS 同架构）：

| 操作 | 耗时 | 结论 |
|------|------|------|
| FTS5 查询（23 文档） | <10ms | SQLite 已是 C，Rust 重写无收益 |
| extractor.parse（纯文本 PDF 24KB） | 2.1ms | 纯 Python 已够 |
| **图片 PDF（3.5MB JPEG 流）** | **1.2s+** | **热点：`(\\.|[^\\()])*` 回溯正则跑在二进制熵上** |
| 图片流加 `/Image`/`/DCTDecode` 字典守卫后 | **2.5ms（480×）** | 一行流类型判断，一行 Rust 都不用写 |

> 关键洞察：大图片流的二进制熵数据里碰巧含 `Tj`/`TJ` 字节序列，触发内容流回溯正则。这是算法问题——先判断「这是不是文本流」，再跑文本正则。

### 语义检索慢的真实原因
- **网络 I/O**（远端 embedding HTTP RTT），Python/LLM 解析阶段——Rust 无收益。
- 真正可做的：批量 embedding、连接复用、缓存——都是应用层改造。

## 三、决策

1. **不整体 Rust 化**。理由：
   - 当前性能画像里没有语言瓶颈（全部 <10ms 或 I/O 等待）
   - 3.9GB 低配机上塞 Meilisearch/Tantivy 反而更耗资源
   - 飞牛红线要求纯标准库零 pip 依赖，Rust 交叉编译目标矩阵（x86_64/aarch64 × glibc 版本）大幅提高发版复杂度
   - 外部证据：所有成功案例都是「单点 sidecar」，没有整服务重写

2. **采用侧车模式预留**：`server.py` 的 `search()` / `distill()` 保持单文件、单函数入口，未来若某热点（如 KG 大规模图布局、PDF 深度解析）成为真瓶颈，可以：
   - 同签名 Rust `.so` + ctypes 调用，或
   - Rust sidecar 进程（unix socket，与飞牛网关同模式）
   —— Python 层接口不变，前端/MCP/CLI 零改动。

3. **已落地的当期收益（真机回归通过）**：
   - extractor 图片流守卫：图片 PDF 1.2s → 2.5ms（480×）
   - `bytes.find` 预筛替代盲目正则（memchr 思想的标准库版）

## 四、参考
- memchr memmem: users.rust-lang.org/t/59173 · ripgrep internals: burntsushi.net/ripgrep
- Rust sidecar 模式: oleg.is/blog/rust-sidecars-hot-paths
- PyO3 评估否决: hardbyte.github.io/awa/adr/004-pyo3-async-bridge
- IBM mcp-context-forge #4291（嵌入式 Python 复杂度）
- Meilisearch 资源: meilisearch.com/docs/resources/self_hosting/overview + stackfreeks.com 1GB VPS 实测
