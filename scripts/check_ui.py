#!/usr/bin/env python3
"""静态检查 fpk/app/ui/index.html：onclick/内联调用引用的函数是否都已定义。

背景：v0.3.0 写 views.sources 时用 `const views = {};` 作锚点做替换，误删了
整个 `async function render()`，UI 自 v0.3.0 起全黑（点菜单无反应），而 E2E 只
grep 了 `views.sources` / `sendMsg` 字符串存在，没在浏览器里跑过 → 漏检。
本脚本把「引用未定义标识符」这类 bug 挡在打包前。

用法: python3 scripts/check_ui.py [path/to/index.html]
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "fpk/app/ui/index.html"
html = target.read_text(encoding="utf-8")

m = re.search(r"<script[^>]*>(.*?)</script>", html, re.S)
if not m:
    sys.exit("FAIL: 找不到 <script> 块")
js = m.group(1)
# 剔除 CSS var(--x) 与字符串字面量里的干扰：只扫 <script> 内容，已天然排除 <style>；
# 但 onclick 属性里可能含 .click() 这类方法调用，在下方用 (?<![\w.$]) 排除。
CSS_FN = {"var", "click", "focus", "blur", "submit", "reset", "select", "scrollIntoView",
          "rgba", "rgb", "hsl", "hsla", "calc", "url"}

# ---- 1. 收集已定义的标识符 ----
defined = set()
defined |= set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", js))
defined |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=", js))
defined |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*async", js))
# 解构声明 const {a, b} = ...
for grp in re.findall(r"\b(?:const|let|var)\s*\{([^}]*)\}\s*=", js):
    for name in grp.split(","):
        name = name.split(":")[-1].split("=")[0].strip()
        if name:
            defined.add(name)
# views.xxx = ...
defined |= set(re.findall(r"\bviews\.([A-Za-z_$][\w$]*)\s*=", js))
defined |= set(re.findall(r"\bstate\.([A-Za-z_$][\w$]*)\s*=", js))

# ---- 2. 收集被调用的函数名（onclick / onchange / onkeydown + 裸调用）----
called = {}  # name -> 首次出现位置（用于报错定位）
for attr, val in re.findall(r'\b(on\w+)\s*=\s*"([^"]*)"', html):
    for name in re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", val):
        called.setdefault(name, f'{attr}="{val[:60]}"')
# 脚本内裸调用：排除 .method( 形式（前面有 .）
for name in re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", js):
    called.setdefault(name, "脚本内调用")

# ---- 3. 白名单：浏览器/JS 内置 + 本文件已知对象方法 ----
BUILTIN = {
    # JS 内置
    "if", "for", "while", "switch", "catch", "return", "typeof", "function", "await", "new",
    "String", "Number", "Boolean", "Array", "Object", "JSON", "Math", "Date", "Promise",
    "Error", "RegExp", "Map", "Set", "parseInt", "parseFloat", "isNaN", "encodeURIComponent",
    "decodeURIComponent", "setTimeout", "setInterval", "clearTimeout", "console", "alert",
    "confirm", "prompt", "btoa", "atob", "fetch", "localStorage", "document", "window",
    "location", "event", "this", "super", "of", "in", "do", "else", "try", "throw", "delete",
    "void", "instanceof", "yield", "async", "class", "extends", "import", "export", "default",
    # 本文件里作为对象属性出现的方法（.method( 形式已被 (?<![\w.$]) 排除，这里兜底）
    "getElementById", "querySelector", "querySelectorAll", "addEventListener", "createElement",
    "appendChild", "remove", "classList", "toggle", "getItem", "setItem", "stringify", "parse",
    "toLocaleString", "toFixed", "toLowerCase", "toUpperCase", "trim", "split", "join", "map",
    "filter", "find", "forEach", "reduce", "slice", "splice", "push", "pop", "shift", "concat",
    "includes", "indexOf", "replace", "match", "test", "subarray", "fromCharCode", "apply",
    "keys", "values", "entries", "assign", "from", "now", "getTime", "toString", "valueOf",
    "arrayBuffer", "charCodeAt", "codePointAt", "padStart", "padEnd", "startsWith", "endsWith",
    "repeat", "flat", "flatMap", "some", "every", "sort", "reverse", "fill", "at",
    # SVG transform 属性函数（非 JS 调用，属性字符串里的 fn(...)）
    "translate", "scale", "rotate", "matrix", "skewX", "skewY",
}

problems = []
for name, where in sorted(called.items()):
    if name in defined or name in BUILTIN or name in CSS_FN:
        continue
    # 只报「看起来像我们自己的处理函数」的：on* 属性里出现的、或全小写驼峰的
    if where.startswith("on") or re.match(r"^[a-z][A-Za-z0-9]*$", name):
        problems.append((name, where))

# ---- 4. 关键函数必须存在（防再次误删）----
REQUIRED = ["render", "go", "api", "toast", "esc", "showModal", "hideModal", "setupUpload", "loadMe"]
missing = [f for f in REQUIRED if f not in defined]
views_defined = set(re.findall(r"\bviews\.([A-Za-z_$][\w$]*)\s*=", js))
nav_views = set(re.findall(r'data-view="([^"]+)"', html))
views_missing = sorted(nav_views - views_defined)

print(f"检查 {target}")
print(f"  已定义标识符 {len(defined)}，调用点 {len(called)}，导航视图 {sorted(nav_views)}")

if missing:
    print(f"FAIL: 关键函数缺失: {missing}")
if views_missing:
    print(f"FAIL: 导航里有 data-view 但未定义 views.xxx: {views_missing}")
if problems:
    print("FAIL: 调用了未定义的函数:")
    for name, where in problems:
        print(f"  - {name}()  ← {where}")

if missing or views_missing or problems:
    sys.exit(1)
print("PASS: 所有 on* 处理函数与导航视图均已定义")
