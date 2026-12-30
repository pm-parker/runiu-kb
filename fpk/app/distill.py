"""v0.9.0 知识提炼管线（纯标准库，零依赖）。

职责：把已入库文档（document_chunks）提炼成
  1) knowledge 条目：每篇文档选 top 句作为摘要级知识（title/doc_id/source_ref 关联原文）
  2) kg_nodes 实体：高频术语（中文 2-8 字词组 + 英文单词，停用词过滤）
  3) kg_edges 共现边：同一 chunk 内共现的术语对（weight 累计，doc_id 关联原始文档）

engine='heuristic' 为本地启发式；若 server 配置了 LLM 端点（settings: llmBaseUrl/llmModel/llmApiKey），
可调 llm_distill() 走 OpenAI 兼容 /chat/completions JSON 抽取，失败自动降级启发式（永不阻塞入库队列）。

中文分词不用 jieba（避免依赖）：术语抽取用「高频长词优先」的朴素 n-gram 频次统计，
对知识库场景（术语重复度高）足够可用，且完全离线。
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from collections import Counter
from urllib.parse import urlparse

# ---------- 文本切分 ----------

_SENT_SPLIT = re.compile(r"[。！？；;\n.!?]+")
_ZH_TERM = re.compile(r"[\u4e00-\u9fff]{2,8}")
_EN_TERM = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,24}")

# 停用词（中英）；提炼/实体场景常见虚词与通用动词，宁缺勿滥
_STOP = set(
    """的 了 是 在 我 你 他 她 它 我们 你们 他们 这 那 这个 那个 一个 一些 没有 就是 还是 而且 但是 所以 因为 如果 虽然 然后
    可以 使用 进行 通过 对于 并且 或者 以及 关于 因此 因此 例如 其他 以上 以下 相关 下列 下列 可能 需要 应该 不会 不能 已经
    and the for with this that from into onto not but and or if then else when what which who whom whose will shall can
    may might must have has had do does did be been being are was were is am our your their its his her them they we you
    pdf docx xlsx pptx html http https www com cn net
    支持 来源 相关 时候 部分 内容 方式 情况 问题 结果 过程 上述 如下 同时 另外 此外 当前
    条目 摘要 文本 页面 文件 """.split()
)


def split_sentences(text: str) -> list[str]:
    """切句；过滤过短/过长/高乱码率的句。"""
    out = []
    for raw in _SENT_SPLIT.split(text or ""):
        s = raw.strip()
        if len(s) < 8 or len(s) > 400:
            continue
        if _garbage_ratio(s) > 0.3:
            continue
        out.append(s)
    return out


def _garbage_ratio(s: str) -> float:
    """不可读字符（控制符/替换符）占比。"""
    if not s:
        return 1.0
    bad = sum(1 for ch in s if ord(ch) < 32 or ch == "\ufffd")
    return bad / len(s)


# ---------- 样板文本过滤（#60） ----------

# 含任一模式即判定为样板/许可头，不参与摘要与术语
_BOILER_PAT = re.compile(
    r"project gutenberg|gutenberg\.org|license|licence|copyright|creative commons"
    r"|terms of use|privacy policy|all rights reserved|public domain"
    r"|donation|donate|footer|newsletter|subscribe|advertisement"
    r"|unsubscribed|unsubscribe|mailing list|mailing-list|mail archive"
    r"|wrote:\s*$|^>\s|previous message|sent from my"
    r"|参考文献|references\s*$|bibliography|acknowledg"
    r"|arxiv:\d{4}\.\d{4,5}|doi\s*:\s*10\.|issn|isbn"
    r"|et al\.?,? \d{4}|vol\.\s*\d+|pp\.?\s*\d+–\d+",
    re.I,
)
# 样板密集句的其它特征：过短且以数字/标点开头（参考文献条目）
_CITE_START = re.compile(r"^\s*(\[?\d{1,3}\]?\s+[A-Z]\w*\s+(et al|de|von|van|of)|\(\d{1,4}\)\s+[A-Z]|\[\d{1,3}\]\s+[A-Z])")


def is_boiler(sentence: str) -> bool:
    """样板/许可头/参考文献条目判定。"""
    s = sentence.strip()
    if not s or len(s) < 12:
        return True
    if re.fullmatch(r"[-=_*#~·—\\s]{6,}", s):  # 分隔线/装饰行
        return True
    if _BOILER_PAT.search(s):
        return True
    if _CITE_START.match(s):
        return True
    return False


def strip_boiler(text: str) -> str:
    """去掉样板行/许可头块，返回干净正文。"""
    out = []
    for line in (text or "").splitlines():
        ls = line.strip()
        if not ls:
            out.append("")
            continue
        if is_boiler(ls) and len(ls) < 200:
            continue
        out.append(line)
    return "\n".join(out)


# ---------- 术语抽取 ----------

def extract_terms(text: str, top: int = 12) -> list[tuple[str, float]]:
    """高频术语抽取。

    中文：把全文按标点/空白切短语后，对每个短语段内 2~4 字滑窗用字典计数（O(len)），
    只有独立复现的片段才可能拿高计数（如「知识库」出现多次），
    而「知识库应」这种跨词窗口只在长句里出现一次，自然被 ≥2 门槛过滤。
    英文：单词（含 PaddleOCR-json / FTS5 这类带连字符/数字的）。
    返回 [(term, weight)]，weight 归一化（0-1]。
    """
    full = text or ""
    en = [t.lower() for t in _EN_TERM.findall(full) if t.lower() not in _STOP]
    cand: Counter[str] = Counter(en)
    zh_count: Counter[str] = Counter()
    for seg in _ZH_TERM.findall(full):
        L = len(seg)
        for n in (2, 3, 4):
            if L < n:
                continue
            for i in range(L - n + 1):
                sub = seg[i:i + n]
                if sub not in _STOP:
                    zh_count[sub] += 1
    for sub, c in zh_count.items():
        if c >= 2:
            cand[sub] += c
    if not cand:
        return []
    keep = dict(cand.most_common(top * 6))
    # 短语边界启发：中文真词极少跨越「的/与/和/可/把/到/先/再/会/能」这类连接字，
    # 含这些连接字的候选（如「的文」「到原」「擎负」）几乎必是跨词碎片 → 丢弃
    glue = set("的了与和或及可把到先再会能是在于从被向往按照经已就才只都还也很更最又另每各某的的确");
    drop = {t for t in keep if any(ch in glue for ch in t[:1] + t[-1:])}
    items = sorted(((t, c) for t, c in keep.items() if t not in drop), key=lambda x: -x[1])[:top]
    if not items:
        return []
    maxc = items[0][1] or 1
    return [(t, round(c / maxc, 3)) for t, c in items]


# ---------- 摘要句选择（启发式 TF 版打分） ----------

def summarize(text: str, max_sentences: int = 3, terms: list[tuple[str, float]] | None = None) -> list[tuple[str, float]]:
    """选最能代表全文的句子：句分 = 词频覆盖度 × 位置先验（首段加权）× 长度适中。
    样板句（许可头/参考文献/页脚）先剔除，不参与打分也不可入选。
    terms 可传入 extract_terms 结果复用（distill_document 路径免二次计算）。"""
    sents = [s for s in split_sentences(text) if not is_boiler(s)]
    if not sents:
        return []
    freq: dict[str, float] = {}
    for t, w in (terms if terms is not None else extract_terms(text, top=40)):
        freq[t] = w
    if not freq:
        return []
    scored: list[tuple[float, int, str]] = []
    total = len(sents)
    for i, s in enumerate(sents):
        present = [t for t in freq if t in s]
        if not present:
            continue
        cover = sum(freq[t] for t in present) / len(present)
        pos_prior = 1.25 if i < total * 0.3 else 1.0
        len_fit = math.exp(-abs(len(s) - 60) / 120.0)
        scored.append((cover * pos_prior * len_fit, i, s))
    scored.sort(reverse=True)
    seen: set[str] = set()
    uniq = []
    for sc, i, s in scored:  # 高分优先去重，避免两句一模一样
        if s in seen:
            continue
        seen.add(s)
        uniq.append((sc, i, s))
        if len(uniq) >= max_sentences:
            break
    picked = sorted(uniq, key=lambda x: x[1])  # 按原文顺序
    return [(s, round(sc, 4)) for sc, _i, s in picked]


# ---------- 单文档提炼 ----------

def distill_document(text: str, max_sentences: int = 3, max_terms: int = 8) -> dict:
    """返回 {summary:[{sentence,score}], terms:[(term,weight)], engine:'heuristic'}。"""
    terms = extract_terms(text, top=max(40, max_terms))
    summary = summarize(text, max_sentences=max_sentences, terms=terms[:max_terms] if max_terms < 40 else terms)
    return {"summary": summary, "terms": [(t, w) for t, w in terms[:max_terms]], "engine": "heuristic"}


# ---------- 共现边 ----------

def cooccurrence_edges(terms: list[str]) -> list[tuple[str, str]]:
    """同文档术语两两共现对（无向）。"""
    ts = list(dict.fromkeys(terms))
    return [(ts[i], ts[j]) for i in range(len(ts)) for j in range(i + 1, len(ts))]


# ---------- 远端 LLM 抽取（可选，OpenAI 兼容） ----------

_LLM_PROMPT = (
    "从以下文本提取知识条目与实体关系，严格输出 JSON（不要 markdown 代码块）：\n"
    '{"knowledge":[{"title":"短标题","content":"一句知识","source_ref":"章节/页码或空"}],'
    '"entities":[{"name":"实体名","kind":"term|person|org|product|concept"}],'
    '"edges":[["实体A","实体B","关系短语"]]}\n文本：\n'
)


def llm_distill(text: str, base_url: str, model: str, api_key: str = "", timeout: int = 30) -> dict | None:
    """OpenAI 兼容 /chat/completions 抽取；任何失败返回 None（调用方降级启发式）。"""
    if not base_url or not model:
        return None
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是知识提炼助手，只输出 JSON。"},
            {"role": "user", "content": _LLM_PROMPT + text[:6000]},
        ],
        "temperature": 0.1,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + api_key} if api_key else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 用户显式配置的端点
            body = json.loads(resp.read().decode("utf-8", "replace"))
        content = body["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            return None
        data = json.loads(m.group())
        if not isinstance(data, dict):
            return None
        return {
            "knowledge": [k for k in data.get("knowledge", []) if isinstance(k, dict) and k.get("content")],
            "entities": [e for e in data.get("entities", []) if isinstance(e, dict) and e.get("name")],
            "edges": [e for e in data.get("edges", []) if isinstance(e, list) and len(e) >= 2],
            "engine": "llm:" + model,
        }
    except Exception:  # noqa: BLE001 - 网络/解析失败一律降级，不阻塞提炼
        return None


def llm_configured(settings: dict) -> bool:
    return bool(settings.get("llmBaseUrl") and settings.get("llmModel"))


# ---------- DB 层封装（供 ingest 队列与 API 调用） ----------

def distill_document_db(db, doc_id: int, get_setting=None) -> dict:
    """对单个已就绪文档提炼并落库：knowledge 条目 + kg_nodes/kg_edges。

    LLM 优先（配置了 llmBaseUrl/llmModel），失败/未配置降级启发式。
    重复调用幂等：先清该文档旧提炼（reparse 场景）。
    """
    chunks = db.list_chunks(doc_id, limit=1000)
    text = "\n".join(c["text"] for c in chunks).strip()
    doc = db.get_document(doc_id)
    if not doc or not text:
        return {"knowledge": 0, "entities": 0, "edges": 0, "engine": "skip"}
    cid = doc["collection_id"]
    settings = {k: get_setting(k) for k in ("llmBaseUrl", "llmModel", "llmApiKey")} if get_setting else {}
    result = None
    if llm_configured(settings):
        result = llm_distill(text, settings["llmBaseUrl"], settings["llmModel"], settings.get("llmApiKey") or "")
    if result is None:
        result = distill_document(text, max_sentences=3, max_terms=8)
        result["knowledge"] = [{"title": "", "content": s, "source_ref": "chunk", } for s, _sc in result.pop("summary")]
        result["entities"] = [{"name": t, "kind": "term"} for t, _w in result["terms"]]
        result["edges"] = [[a, b] for a, b in cooccurrence_edges([t for t, _w in result["terms"]])]
    db.knowledge_delete_for_doc(doc_id)
    title = doc["filename"]
    kn = 0
    for k in result.get("knowledge", [])[:10]:
        db.knowledge_add(cid, str(k.get("content") or "")[:2000], title=str(k.get("title") or title)[:200],
                         kind="summary", doc_id=doc_id, source_ref=str(k.get("source_ref") or "")[:200],
                         score=0.5, engine=result["engine"])
        kn += 1
    name2id: dict[str, int] = {}
    en = 0
    for e in result.get("entities", [])[:16]:
        nid = db.kg_upsert_node(cid, str(e["name"])[:60], kind=str(e.get("kind") or "term")[:20], weight=1.0)
        name2id[e["name"]] = nid
        en += 1
    edges = 0
    for pair in result.get("edges", [])[:40]:
        a, b = str(pair[0])[:60], str(pair[1])[:60]
        ia, ib = name2id.get(a), name2id.get(b)
        if ia and ib:
            db.kg_upsert_edge(cid, ia, ib, weight=1.0, doc_id=doc_id)
            edges += 1
    return {"knowledge": kn, "entities": en, "edges": edges, "engine": result["engine"]}
