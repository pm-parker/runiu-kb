#!/usr/bin/env python3
"""儒牛知识库 · 入库处理队列（纯标准库）。

对齐喵喵知识库 queue 语义（concurrency=1）：单后台线程消费 documents 表 status='queued'，
流程：读文件 → extractor 提取文本 → chunker 分块 → 入库 document_chunks → （可选）embedder 嵌入。
失败置 status='failed' + error 文案；成功置 'ready' + chunk_count。
"""
import os
import threading
import time
import traceback

import ai_deps
import chunker
import distill
import extractor
import embedder
import ocr

POLL_INTERVAL = 2.0  # 空闲轮询间隔（秒）
MAX_FILE_BYTES = 64 * 1024 * 1024
OCR_TIMEOUT_PER_DOC = 1800.0  # 单文档 OCR 总时限（秒）：超时置 failed 可重试


class IngestQueue:
    def __init__(self, db, data_dir: str):
        self.db = db
        self.data_dir = data_dir
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._busy = threading.Lock()  # 单消费者闸
        self.last_error = ""
        self._current = None  # 正在处理的 doc_id（processing 状态对外暴露）
        self._current_since = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ingest", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5.0)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._drain_once()
            except Exception:  # noqa: BLE001 - 队列线程不能因单批异常死掉
                self.last_error = traceback.format_exc()[-500:]
            # 空闲等待：kick() 唤醒后立即消费（reparse / 新上传无需等满 POLL_INTERVAL）
            self._wake.wait(POLL_INTERVAL)
            self._wake.clear()

    def kick(self):
        """唤醒队列立即消费（有新 queued 文档时调用）。"""
        self._wake.set()

    def _drain_once(self):
        """消费一批 queued 文档。"""
        docs = self.db.queued_documents(limit=10)
        for d in docs:
            if self._stop.is_set():
                return
            self._process(d)

    def _process(self, doc: dict):
        doc_id = doc["id"]
        self._current, self._current_since = doc_id, time.time()
        try:
            self._process_inner(doc, doc_id)
        finally:
            self._current, self._current_since = None, 0.0

    def _process_inner(self, doc: dict, doc_id: int):
        try:
            # 文件路径：上传的 → uploads/<sha前12>_<filename>；目录抓取/网页抓取的 → 直接读 source_path（不复制）
            if doc.get("source") in ("folder", "web"):
                path = doc.get("source_path") or ""
                if not path or not os.path.isfile(path):
                    self.db.set_document_status(doc_id, "failed", error="源文件不存在（可能已被移动/删除，或应用授权已回收）")
                    return
            else:
                sha = doc.get("sha256") or ""
                prefix = sha[:12] if sha else "doc%d" % doc_id
                path = os.path.join(self.data_dir, "uploads", "%s_%s" % (prefix, doc["filename"]))
                if not os.path.exists(path):
                    # 兼容旧命名
                    path = os.path.join(self.data_dir, "uploads", doc["filename"])
                if not os.path.exists(path):
                    self.db.set_document_status(doc_id, "failed", error="上传文件不存在")
                    return
            size = os.path.getsize(path)
            if size > MAX_FILE_BYTES:
                self.db.set_document_status(doc_id, "failed", error="文件超过 64 MiB 上限")
                return
            with open(path, "rb") as f:
                data = f.read()
            ctype = doc.get("content_type") or ""
            ocr_note = ""
            sg = self.db.get_setting
            ocr_ok = ai_deps.configured_any(sg, self.data_dir)
            eng = (ai_deps.active_provider(sg, self.data_dir) or None)
            eng_name = eng.name if eng else ""
            is_img = ocr.is_image(doc["filename"], ctype)
            if is_img and not ocr_ok:
                self.db.set_document_status(doc_id, "failed", error="图片文件需要 OCR：请在「设置 → AI 能力中心」配置远端 OCR 或安装本地引擎")
                return
            if is_img:
                # 图片文件：原样送 OCR（不走文本提取，避免二进制噪声入库）
                mime = ocr.IMAGE_MIME.get(os.path.splitext(doc["filename"].lower())[1], ctype or "image/png")
                text, needs_ocr = ai_deps.ocr_image_any(data, mime, sg, self.data_dir), False
                ocr_note = "图片 OCR（%s）" % eng_name
            else:
                text, needs_ocr = extractor.extract(data, doc["filename"], ctype)
            if not text.strip() and needs_ocr and ocr_ok:
                # 扫描版 PDF：提取内嵌图片逐页 OCR
                text, done, total = ai_deps.ocr_pdf_any(data, sg, self.data_dir)
                ocr_note = "扫描版 OCR %d/%d 页（%s）" % (done, total, eng_name)
                if not text.strip():
                    self.db.set_document_status(doc_id, "failed", error="扫描版 PDF OCR 未识别到文字（%d 页）" % total)
                    return
            if not text.strip():
                if needs_ocr:
                    self.db.set_document_status(doc_id, "failed", error="扫描版 PDF（图片型）：未配置 OCR，请在「设置 → AI 能力中心」配置远端服务或安装本地引擎")
                else:
                    self.db.set_document_status(doc_id, "failed", error="未提取到文本")
                return
            # v0.14 带锚分块：非图片路按锚段（PDF 页 / MD 标题）切；OCR 路文本行无锚
            if is_img or ocr_note:
                chunks = chunker.chunk_text(text)
            else:
                # v0.14 带锚分块：PDF 按页 / markdown 按标题；无锚格式退化为普通分块
                segs = None
                try:
                    raw_segs = extractor.extract_pages(data, doc["filename"], ctype)
                    segs = [({k: s[k] for k in ("page", "heading") if k in s}, s["text"]) for s in raw_segs]
                except Exception:
                    segs = None
                if segs and any(a for a, _ in segs):
                    chunks = chunker.chunk_segments(segs)
                else:
                    chunks = chunker.chunk_text(text)
            if not chunks:
                self.db.set_document_status(doc_id, "failed", error="分块为空")
                return
            self.db.replace_chunks(doc_id, chunks)
            # 嵌入（配置了才做；失败不阻塞入库，embedding 留空后续补）
            if embedder.configured(self.db.get_setting):
                try:
                    vecs = embedder.embed_texts(chunks, self.db.get_setting)
                    for chunk_id, vec in zip(self._chunk_ids(doc_id), vecs):
                        self.db.set_chunk_embedding(chunk_id, vec)
                except embedder.EmbedError:
                    pass  # 嵌入失败不影响关键词检索
            self.db.set_document_status(doc_id, "ready", error="", chunk_count=len(chunks), note=ocr_note)
            # v0.9.0 知识提炼：入库成功后自动提炼（失败不影响文档状态）
            self._distill(doc_id)
        except extractor.ExtractError as e:
            self.db.set_document_status(doc_id, "failed", error=str(e))
        except ocr.OcrError as e:
            self.db.set_document_status(doc_id, "failed", error="OCR 失败：%s" % e)
        except OSError as e:
            self.db.set_document_status(doc_id, "failed", error="读取文件失败：%r" % e)
        except Exception as e:  # noqa: BLE001
            self.db.set_document_status(doc_id, "failed", error="入库失败：%r" % e)

    def _chunk_ids(self, doc_id: int) -> list:
        rows = self.db.list_chunks(doc_id, limit=100000)
        return [r["id"] for r in rows]

    def _distill(self, doc_id: int):
        """文档就绪后自动提炼知识 + 更新图谱（engine 自动选 LLM/启发式；任何失败静默）。"""
        try:
            if not self.db.get_document(doc_id):
                return  # 文档已被删除（如 E2E 清理与队列并发），跳过避免 FK 失败
            distill.distill_document_db(self.db, doc_id, self.db.get_setting)
        except Exception:  # noqa: BLE001 - 提炼失败不影响入库
            self.last_error = (self.last_error + "\n" + traceback.format_exc()[-300:])[-800:]

    def status(self) -> dict:
        """队列状态：queued/processing/ready/failed 计数 + 当前处理中 + 最近错误。"""
        cur = None
        if self._current is not None:
            d = self.db.get_document(self._current) or {}
            cur = {"documentId": self._current, "filename": d.get("filename", ""),
                   "since": int(self._current_since), "elapsedSec": int(time.time() - self._current_since)}
        return {
            "queued": self.db.count_documents("queued"),
            "processing": cur,
            "ready": self.db.count_documents("ready"),
            "failed": self.db.count_documents("failed"),
            "total": self.db.count_documents(),
            "concurrency": 1,
            "lastError": self.last_error,
        }