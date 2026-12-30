# UI/UE 走查清单（v0.12.1，2026-12-25）

走查范围：fpk/app/ui/index.html 全部 1355 行 + server.py 对应路由。按严重级排序。

## P0 — 坏掉的功能（必须修）

### B1 api() 不序列化对象 body → 三个按钮全是坏的
`api()` 直接把 `opts.body` 传给 fetch。以下调用传的是对象而非字符串：
- `installDep`：`body: {action: "install"}` → 发出 `[object Object]` → 服务端 JSON 解析失败
- `uninstallDep`：同上
- `testOcr`：`body: engine ? {engine} : {}`（带 engine 时坏）
E2E 全用 curl 直测 API，从未从前端点过这些按钮，所以一直没暴露。
**修**：api() 内统一 `typeof body === "object" → JSON.stringify`。

### B2 文件名含单引号 `'` 时 onclick JS 断裂
模板里大量 `onclick="delDoc(${id},'${esc(name)}')"`。esc 把 `'` 变 `&#39;`，
浏览器解码 HTML 属性后还原为 `'`，拼进 JS 即字符串提前终结 → SyntaxError，按钮失效。
涉及：delDoc / delSource / reparseDoc / delCollection / editSource / pickSuggest。
**修**：新增 `jsq(s)`（先 JS 转义 `\` 和 `'`，再过 esc），所有 `'${esc(name)}'` 换成 `'${jsq(name)}'`。

## P1 — 动线/链路

- L1 队列无自动刷新：上传/扫描后停在 queued，用户需手动刷新才知道解析完成。→ 文档页存在 queued 文档时 3s 轮询，全部就绪自动停。
- L2 无 URL 路由：刷新回总览、无法回退/分享。→ go() 写 location.hash，启动时读取恢复。
- L3 搜索建议每敲一键打一次 /search/history。→ 250ms debounce + 空词时显示最近历史。
- L4 搜索结果截断不可见：limit=20 硬顶，无提示无翻页。→ 显示「前 20 · 共 N」+「加载更多」。
- L5 文档列表 200 条硬顶无提示。→ 尾部提示。
- L6 分块弹窗硬编码前 20。→ 加「显示全部」。
- L7 render() 丢失滚动位置。→ 保存/恢复 main.scrollTop。
- L8 installDep 124MB 下载无 loading 态可重复点击。→ 按钮禁用 + 文案「安装中…」。
- L9 scanSource 大目录扫描可重复点击。→ 同上。
- L10 openMembers 刷新后标题变「成员 · 」。→ 传回名字。
- L11 newSource 无知识库时静默空 select。→ 提示并返回。
- L12 fetch 预览失败后 inline color 红色残留到下次成功。→ 用 class 不用 style。

## P2 — 打磨

- P-1 highlight() 会把运算符词（size/name/extension）也高亮。→ 只高亮纯词项。
- P-2 窄屏（<720px）侧栏 200px 太占。→ 收缩为 56px 图标模式。
- P-3 Escape 只关 modal 不关搜索建议。→ 一并关闭。

## 验证
- check_ui.py 门禁 + Playwright ui_shots 截图 + 真机 E2E（双机）。
