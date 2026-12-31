#!/usr/bin/env python3
"""儒牛知识库 · 数据库层（纯标准库 sqlite3）。

- WAL 模式（读写并发）
- schema：collections / documents / document_chunks(+fts5) / search_log / api_tokens / settings
- FTS5 虚拟表用触发器与 document_chunks 同步
- 连接管理：每线程独立连接（sqlite3 默认 check_same_thread），写操作加锁
"""
import json
import os
import sqlite3
import threading
import time

SCHEMA_VERSION = 8

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  description TEXT NOT NULL DEFAULT '',
  owner_uid INTEGER NOT NULL DEFAULT 0,
  visibility TEXT NOT NULL DEFAULT 'shared',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- v0.4.0 多用户：飞牛 uid 由网关注入不可伪造，首次见到自动建档。role: owner/admin/member
CREATE TABLE IF NOT EXISTS users (
  uid INTEGER PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'member',
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  last_seen_at TEXT NOT NULL DEFAULT ''
);

-- v0.4.0 空间成员（团队版：一个知识库可邀请多个 uid）
CREATE TABLE IF NOT EXISTS collection_members (
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  uid INTEGER NOT NULL,
  role TEXT NOT NULL DEFAULT 'reader',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (collection_id, uid)
);

CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  content_type TEXT NOT NULL DEFAULT '',
  size_bytes INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',
  error TEXT NOT NULL DEFAULT '',
  chunk_count INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_documents_collection ON documents(collection_id);
CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);

CREATE TABLE IF NOT EXISTS document_chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  text TEXT NOT NULL,
  embedding TEXT,
  page INTEGER,
  t_start REAL,
  heading TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON document_chunks(document_id);

CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_fts USING fts5(
  text, content='document_chunks', content_rowid='id', tokenize='trigram'
);

-- FTS5 同步触发器
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON document_chunks BEGIN
  INSERT INTO document_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON document_chunks BEGIN
  INSERT INTO document_chunks_fts(document_chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE OF text ON document_chunks BEGIN
  INSERT INTO document_chunks_fts(document_chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO document_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE IF NOT EXISTS search_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT NOT NULL,
  collection_id INTEGER,
  results INTEGER NOT NULL DEFAULT 0,
  ts TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS api_tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- v0.3.0 授权目录抓取源：一个授权目录绑定到一个知识库
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  recursive INTEGER NOT NULL DEFAULT 1,
  interval_sec INTEGER NOT NULL DEFAULT 0,
  last_scan_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  file_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_path ON sources(collection_id, path);

-- v0.3.0 记忆：从对话/问答中沉淀的可复用事实（用户手动或 MCP 写入）
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'fact',
  collection_id INTEGER REFERENCES collections(id) ON DELETE SET NULL,
  source TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_memories_collection ON memories(collection_id);

-- v0.10.0 统一工作事件层（愿景文档第十节）：Agent 工作事件的追加型流水。
-- 隐私边界：只存元数据级摘要（操作类型/对象引用/结果状态），不存 prompt/正文原文。
CREATE TABLE IF NOT EXISTS work_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER NOT NULL DEFAULT 0,
  session_id TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT 'mcp',
  action TEXT NOT NULL,
  object_type TEXT NOT NULL DEFAULT '',
  object_ref TEXT NOT NULL DEFAULT '',
  collection_id INTEGER REFERENCES collections(id) ON DELETE SET NULL,
  result TEXT NOT NULL DEFAULT 'ok',
  detail TEXT NOT NULL DEFAULT '',
  ts TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_uid_ts ON work_events(uid, ts);
CREATE INDEX IF NOT EXISTS idx_events_session ON work_events(session_id);
CREATE INDEX IF NOT EXISTS idx_events_object ON work_events(object_type, object_ref);

-- v0.10.0 记忆使用反馈（评价指标埋点：愿景文档第十一节）：一次召回是否被采用/有效。
-- 对照实验：experiment='on'/'off'（同批任务 ±记忆），实验 ID 存 detail JSON。
CREATE TABLE IF NOT EXISTS memory_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER NOT NULL DEFAULT 0,
  memory_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
  event_id INTEGER REFERENCES work_events(id) ON DELETE SET NULL,
  used INTEGER NOT NULL DEFAULT 0,
  helpful INTEGER NOT NULL DEFAULT 0,
  experiment TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  ts TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_feedback_memory ON memory_feedback(memory_id);

-- v0.3.0 对话线程：AI 助手会话（供 MCP/CLI 查询历史；单用户版不鉴权细分）
CREATE TABLE IF NOT EXISTS threads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL DEFAULT '',
  collection_id INTEGER REFERENCES collections(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS thread_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id INTEGER NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  meta TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_thread_messages_thread ON thread_messages(thread_id);
CREATE TABLE IF NOT EXISTS knowledge (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
  kind TEXT NOT NULL DEFAULT 'summary',
  title TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  source_ref TEXT NOT NULL DEFAULT '',
  score REAL NOT NULL DEFAULT 0,
  engine TEXT NOT NULL DEFAULT 'heuristic',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_knowledge_collection ON knowledge(collection_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_doc ON knowledge(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
  title, content, content='knowledge', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS knowledge_ai AFTER INSERT ON knowledge BEGIN
  INSERT INTO knowledge_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_ad AFTER DELETE ON knowledge BEGIN
  INSERT INTO knowledge_fts(knowledge_fts, rowid, title, content) VALUES ('delete', old.id, old.title, old.content);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_au AFTER UPDATE ON knowledge BEGIN
  INSERT INTO knowledge_fts(knowledge_fts, rowid, title, content) VALUES ('delete', old.id, old.title, old.content);
  INSERT INTO knowledge_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
END;
CREATE TABLE IF NOT EXISTS kg_nodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'term',
  weight REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(collection_id, name)
);
CREATE INDEX IF NOT EXISTS idx_kg_nodes_collection ON kg_nodes(collection_id);
CREATE TABLE IF NOT EXISTS kg_edges (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  src_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
  dst_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
  weight REAL NOT NULL DEFAULT 0,
  doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
  UNIQUE(collection_id, src_id, dst_id)
);
CREATE INDEX IF NOT EXISTS idx_kg_edges_collection ON kg_edges(collection_id);
CREATE INDEX IF NOT EXISTS idx_kg_edges_src ON kg_edges(src_id);
CREATE INDEX IF NOT EXISTS idx_kg_edges_dst ON kg_edges(dst_id);
"""


class Database:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, "runiu-kb.db")
        self._write_lock = threading.RLock()
        try:
            os.makedirs(data_dir, exist_ok=True)
        except OSError as e:
            raise RuntimeError("无法创建数据目录 %s: %r" % (data_dir, e)) from e
        # 单连接 + RLock：HTTP handler 每请求一个线程，若按线程缓存连接会无限泄 fd（实测 5 分钟 90+ fd），
        # 且各连接 WAL snapshot 不互通。知识库写入量小，单连接串行完全够用。
        self._conn_singleton = sqlite3.connect(self.path, timeout=10.0, check_same_thread=False)
        self._conn_singleton.row_factory = sqlite3.Row
        self._conn_singleton.execute("PRAGMA journal_mode = WAL")
        self._conn_singleton.execute("PRAGMA foreign_keys = ON")
        self._conn_singleton.execute("PRAGMA busy_timeout = 5000")
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        return self._conn_singleton

    def close(self) -> None:
        with self._write_lock:
            try:
                self._conn_singleton.close()
            except sqlite3.Error:
                pass

    def _init_schema(self):
        conn = self._conn()
        with self._write_lock:
            # busy_timeout 已在 __init__ 设 5s；executescript 含多条写语句，队列繁忙时可能仍超时 → 指数退避重试
            for attempt in range(4):
                try:
                    conn.executescript(_SCHEMA)
                    self._migrate(conn)
                    conn.execute(
                        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                        (str(SCHEMA_VERSION),),
                    )
                    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
                    conn.commit()
                    return
                except sqlite3.OperationalError:
                    if attempt == 3:
                        raise
                    import time as _t
                    _t.sleep(1.5 * (attempt + 1))

    @staticmethod
    def _lastrowid(cur) -> int:
        rid = cur.lastrowid
        if rid is None:
            raise RuntimeError("insert: lastrowid is None")
        return int(rid)

    def _migrate(self, conn):
        """增量迁移（已安装库无该列时补列）。幂等。"""
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "note" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        # v0.3.0：文档来源（upload / folder），目录抓取的文档不复制到 uploads/，直接从 source_path 读
        if "source" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source TEXT NOT NULL DEFAULT 'upload'")
        if "source_path" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source_path TEXT NOT NULL DEFAULT ''")
        if "source_mtime" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source_mtime INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_source_path ON documents(source_path)")
        # v0.4.0 多用户：owner_uid=0 表示全局共享（老数据零迁移）
        ccols = {r["name"] for r in conn.execute("PRAGMA table_info(collections)").fetchall()}
        if "owner_uid" not in ccols:
            conn.execute("ALTER TABLE collections ADD COLUMN owner_uid INTEGER NOT NULL DEFAULT 0")
        if "visibility" not in ccols:
            conn.execute("ALTER TABLE collections ADD COLUMN visibility TEXT NOT NULL DEFAULT 'shared'")
        # v0.5.0 多源抓取：sources 支持 kind='folder'|'web' 及网页抓取参数
        scols = {r["name"] for r in conn.execute("PRAGMA table_info(sources)").fetchall()}
        if "kind" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN kind TEXT NOT NULL DEFAULT 'folder'")
        if "depth" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN depth INTEGER NOT NULL DEFAULT 1")
        if "max_pages" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN max_pages INTEGER NOT NULL DEFAULT 30")
        if "allow_private" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN allow_private INTEGER NOT NULL DEFAULT 0")
        # v0.5.0：网页文档的原始 URL（source_path 存副本文件路径，两者分离以消除队列竞态）
        if "source_url" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source_url TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_source_url ON documents(source_url)")
        # v0.8.0 搜索历史按用户隔离：search_log 加 uid（老数据归 uid=0）
        lcols = {r["name"] for r in conn.execute("PRAGMA table_info(search_log)").fetchall()}
        if "uid" not in lcols:
            conn.execute("ALTER TABLE search_log ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")
        # v0.8.0 抓取/目录源排除模式
        if "exclude_glob" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN exclude_glob TEXT NOT NULL DEFAULT ''")
        # v0.9.0 知识图谱：老库 _SCHEMA 里 CREATE TABLE IF NOT EXISTS 已覆盖新表，此处只需索引幂等重建
        conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_collection ON knowledge(collection_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_doc ON knowledge(doc_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_collection ON kg_nodes(collection_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_collection ON kg_edges(collection_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_src ON kg_edges(src_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_dst ON kg_edges(dst_id)")
        # v0.11 蒸馏层：会话事件蒸馏标记（增量蒸馏只处理未蒸馏会话）
        ecols = {r["name"] for r in conn.execute("PRAGMA table_info(work_events)").fetchall()}
        if "distilled" not in ecols:
            conn.execute("ALTER TABLE work_events ADD COLUMN distilled INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_distilled ON work_events(distilled, session_id)")
        # v0.13 问答日志（ask_logs 在 _SCHEMA 的 CREATE TABLE IF NOT EXISTS 已覆盖新库；老库幂等建表）
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ask_logs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "uid INTEGER NOT NULL DEFAULT 0,"
            "question TEXT NOT NULL,"
            "answer TEXT NOT NULL DEFAULT '',"
            "citations TEXT NOT NULL DEFAULT '[]',"
            "collection_ids TEXT NOT NULL DEFAULT '[]',"
            "degraded INTEGER NOT NULL DEFAULT 0,"
            "model TEXT NOT NULL DEFAULT '',"
            "took_ms REAL NOT NULL DEFAULT 0,"
            "created_at TEXT NOT NULL DEFAULT (datetime('now'))"
            ")"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ask_logs_uid ON ask_logs(uid, created_at)")
        # v0.14 原件双视图：chunk 页码/时间/标题锚（老数据 NULL，角标跳转优雅降级）
        ccols = {r["name"] for r in conn.execute("PRAGMA table_info(document_chunks)").fetchall()}
        if "page" not in ccols:
            conn.execute("ALTER TABLE document_chunks ADD COLUMN page INTEGER")
        if "t_start" not in ccols:
            conn.execute("ALTER TABLE document_chunks ADD COLUMN t_start REAL")
        if "heading" not in ccols:
            conn.execute("ALTER TABLE document_chunks ADD COLUMN heading TEXT")

    # ---------------- collections ----------------
    def list_collections(self, uid: int = 0):
        """uid 可见的知识库：全局共享(owner_uid=0) + 自己拥有 + 被邀请为成员。uid=0（Bearer token/CLI）看全部。"""
        conn = self._conn()
        if uid:
            rows = conn.execute(
                "SELECT c.*, "
                "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id) AS doc_count, "
                "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id AND d.status = 'ready') AS ready_count, "
                "COALESCE((SELECT role FROM collection_members m WHERE m.collection_id = c.id AND m.uid = ?), '') AS member_role "
                "FROM collections c "
                "WHERE c.owner_uid = 0 OR c.owner_uid = ? "
                "OR EXISTS(SELECT 1 FROM collection_members m WHERE m.collection_id = c.id AND m.uid = ?) "
                "ORDER BY c.updated_at DESC",
                (uid, uid, uid),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT c.*, "
                "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id) AS doc_count, "
                "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id AND d.status = 'ready') AS ready_count, "
                "'' AS member_role "
                "FROM collections c ORDER BY c.updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def collection_role(self, cid: int, uid: int) -> str:
        """返回 uid 对知识库的角色：owner / admin / editor / reader / ''（无权）。uid=0 为超级权限 owner。"""
        c = self.get_collection(cid)
        if not c:
            return ""
        if not uid or c["owner_uid"] == uid:
            return "owner"
        conn = self._conn()
        m = conn.execute("SELECT role FROM collection_members WHERE collection_id = ? AND uid = ?", (cid, uid)).fetchone()
        if m:
            return m["role"]
        return "editor" if c["owner_uid"] == 0 else ""

    def get_collection(self, cid: int):
        conn = self._conn()
        r = conn.execute("SELECT * FROM collections WHERE id = ?", (cid,)).fetchone()
        return dict(r) if r else None

    def create_collection(self, name: str, description: str = "", owner_uid: int = 0, visibility: str = "shared"):
        conn = self._conn()
        with self._write_lock:
            # 重名时复用已有库（幂等；否则 UNIQUE 约束抛 500）
            row = conn.execute("SELECT id FROM collections WHERE name = ?", (name.strip(),)).fetchone()
            if row:
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO collections(name, description, owner_uid, visibility) VALUES (?, ?, ?, ?)",
                (name.strip(), description.strip(), int(owner_uid), visibility),
            )
            conn.commit()
            rid = cur.lastrowid
            if rid is None:
                raise RuntimeError("create_collection: lastrowid is None")
            return rid

    def update_collection(self, cid: int, name: str | None = None, description: str | None = None):
        conn = self._conn()
        vals: list = []
        # 显式分支构造完整 SQL（无运行时拼接，防注入检查器友好）
        if name is not None and description is not None:
            sql = "UPDATE collections SET name = ?, description = ?, updated_at = datetime('now') WHERE id = ?"
            vals = [name.strip(), description.strip(), cid]
        elif name is not None:
            sql = "UPDATE collections SET name = ?, updated_at = datetime('now') WHERE id = ?"
            vals = [name.strip(), cid]
        elif description is not None:
            sql = "UPDATE collections SET description = ?, updated_at = datetime('now') WHERE id = ?"
            vals = [description.strip(), cid]
        else:
            return False
        with self._write_lock:
            conn.execute(sql, vals)  # pi-lens-ignore: python-sql-injection
            conn.commit()
        return True

    def delete_collection(self, cid: int):
        # 显式级联（不依赖 FK CASCADE：老库建表时无外键约束，且 id 复用会把残留挂到新库）
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM kg_edges WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM kg_nodes WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM knowledge WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM document_chunks WHERE document_id IN (SELECT id FROM documents WHERE collection_id = ?)", (cid,))
            conn.execute("DELETE FROM documents WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM memories WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM threads WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM sources WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM search_log WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM collection_members WHERE collection_id = ?", (cid,))
            conn.execute("DELETE FROM collections WHERE id = ?", (cid,))
            conn.commit()

    # ---------------- documents ----------------
    def list_documents(self, collection_id: int | None = None, status: str | None = None, limit: int = 200, offset: int = 0):
        conn = self._conn()
        vals: list = []
        # 显式分支构造完整 SQL（无运行时拼接，防注入检查器友好）
        if collection_id is not None and status:
            sql = "SELECT * FROM documents WHERE collection_id = ? AND status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?"
            vals = [collection_id, status, limit, offset]
        elif collection_id is not None:
            sql = "SELECT * FROM documents WHERE collection_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?"
            vals = [collection_id, limit, offset]
        elif status:
            sql = "SELECT * FROM documents WHERE status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?"
            vals = [status, limit, offset]
        else:
            sql = "SELECT * FROM documents ORDER BY created_at DESC LIMIT ? OFFSET ?"
            vals = [limit, offset]
        rows = conn.execute(sql, vals).fetchall()  # pi-lens-ignore: python-sql-injection
        return [dict(r) for r in rows]

    def get_document(self, doc_id: int):
        conn = self._conn()
        r = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(r) if r else None

    def create_document(self, collection_id: int, filename: str, content_type: str,
                        size_bytes: int, sha256: str) -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO documents(collection_id, filename, content_type, size_bytes, sha256, status) "
                "VALUES (?, ?, ?, ?, ?, 'queued')",
                (collection_id, filename, content_type, size_bytes, sha256),
            )
            conn.commit()
            rid = cur.lastrowid
            if rid is None:
                raise RuntimeError("create_document: lastrowid is None")
            return rid

    def set_document_status(self, doc_id: int, status: str, error: str = "", chunk_count: int | None = None,
                            note: str | None = None):
        conn = self._conn()
        # 显式分支构造完整 SQL（无运行时拼接，防注入检查器友好）
        if chunk_count is not None and note is not None:
            sql = ("UPDATE documents SET status = ?, updated_at = datetime('now'), error = ?, chunk_count = ?, note = ? "
                   "WHERE id = ?")
            vals = [status, error, chunk_count, note, doc_id]
        elif chunk_count is not None:
            sql = "UPDATE documents SET status = ?, updated_at = datetime('now'), error = ?, chunk_count = ? WHERE id = ?"
            vals = [status, error, chunk_count, doc_id]
        elif note is not None:
            sql = "UPDATE documents SET status = ?, updated_at = datetime('now'), error = ?, note = ? WHERE id = ?"
            vals = [status, error, note, doc_id]
        else:
            sql = "UPDATE documents SET status = ?, updated_at = datetime('now'), error = ? WHERE id = ?"
            vals = [status, error, doc_id]
        with self._write_lock:
            conn.execute(sql, vals)  # pi-lens-ignore: python-sql-injection
            conn.commit()

    def requeue_document(self, doc_id: int):
        """重新解析：status→queued，清 error/chunk_count/note，由队列重跑。"""
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "UPDATE documents SET status = 'queued', error = '', note = '', chunk_count = 0, "
                "updated_at = datetime('now') WHERE id = ? AND status != 'queued'", (doc_id,))
            conn.commit()
            return cur.rowcount > 0

    def delete_document(self, doc_id: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.commit()

    def queued_documents(self, limit: int = 50):
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM documents WHERE status = 'queued' ORDER BY created_at ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_documents(self, status: str | None = None) -> int:
        conn = self._conn()
        if status:
            return conn.execute("SELECT COUNT(*) FROM documents WHERE status = ?", (status,)).fetchone()[0]
        return conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    def count_collections(self) -> int:
        conn = self._conn()
        return conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0]

    # ---------------- chunks ----------------
    def replace_chunks(self, doc_id: int, chunks: list):
        """替换文档分块并同步 FTS5（触发器自动）。

        chunks 元素两种形态（v0.14）：
        - str：旧行为，锚列留 NULL
        - dict：{text, page?, t_start?, heading?}，带锚（PDF/OCR/音视频/MD）
        """
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
            rows = []
            for i, c in enumerate(chunks):
                if isinstance(c, str):
                    rows.append((doc_id, i, c, None, None, None))
                else:
                    rows.append((doc_id, i, str(c.get("text") or ""),
                                 c.get("page"), c.get("t_start"), c.get("heading")))
            conn.executemany(
                "INSERT INTO document_chunks(document_id, seq, text, page, t_start, heading) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

    def set_chunk_embedding(self, chunk_id: int, embedding: list):
        conn = self._conn()
        with self._write_lock:
            conn.execute("UPDATE document_chunks SET embedding = ? WHERE id = ?",
                         (json.dumps(embedding), chunk_id))
            conn.commit()

    def list_chunks(self, doc_id: int, limit: int = 100):
        conn = self._conn()
        rows = conn.execute(
            "SELECT id, seq, text, embedding, page, t_start, heading FROM document_chunks WHERE document_id = ? ORDER BY seq LIMIT ?",
            (doc_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def document_toc(self, doc_id: int):
        """可检索目录：聚合 chunk 锚（页码/时间/标题），无锚时退化为 seq 分段。"""
        conn = self._conn()
        rows = conn.execute(
            "SELECT seq, page, t_start, heading, text FROM document_chunks "
            "WHERE document_id = ? ORDER BY seq LIMIT 500",
            (doc_id,),
        ).fetchall()
        items = []
        last_heading = None
        for r in rows:
            h = (r["heading"] or "").strip() or None
            if h and h != last_heading:
                items.append({"seq": r["seq"], "label": h, "page": r["page"], "tStart": r["t_start"]})
                last_heading = h
            elif r["page"] and (not items or items[-1].get("page") != r["page"]):
                items.append({"seq": r["seq"], "label": "第 %d 页" % r["page"], "page": r["page"], "tStart": r["t_start"]})
        if not items and rows:
            # 无任何锚：按 20 块一段生成粗目录
            items = [{"seq": r["seq"], "label": "分段 %d" % (r["seq"] // 20 + 1),
                      "page": None, "tStart": None}
                     for r in rows if r["seq"] % 20 == 0]
        return items

    def chunks_without_embedding(self, limit: int = 500):
        conn = self._conn()
        rows = conn.execute(
            "SELECT id, text FROM document_chunks WHERE embedding IS NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- search ----------------
    def fts_search(self, query: str, collection_id: int | None = None, limit: int = 20, parsed: "dict | None" = None):
        """检索，返回 [{chunk_id, document_id, seq, text, score}]。

        parsed: query_parser.parse() 结果（None 时内部解析裸词）。
        运算符：-排除 / OR / "短语" / name: extension: category: path:
        collection: size: modified: created:（全部参数化绑定）。

        中文分词策略（实测 sqlite 3.40.1）：
        - unicode61 对连续汉字失效（整段汉字 = 1 token），故用 trigram
        - trigram 只命中 ≥3 字符的词；中文 2 字词（知识/软件）是盲区
        - 兜底：trigram 无命中或词 <3 字符时，应用层 LIKE 补检
        """
        import query_parser as _qp
        conn = self._conn()
        p = parsed if parsed is not None else _qp.parse(query)
        query = p["raw"].strip()
        has_op = bool(p["fts"] or p["filters"] or p["excluded"])
        if not has_op and not query:
            return []
        terms = p["words"] if has_op else [t for t in query.split() if t]
        if not terms and not has_op:
            return []

        # ---- 过滤条件（来自运算符解析，全部参数化） ----
        doc_where: list = []
        doc_vals: list = []
        if collection_id is not None:
            doc_where.append("d.collection_id = ?")
            doc_vals.append(collection_id)
        if p["filters"].get("name"):
            doc_where.append("(" + " OR ".join("d.filename LIKE ?" for _ in p["filters"]["name"]) + ")")
            doc_vals += ["%%%s%%" % v for v in p["filters"]["name"]]
        if p["filters"].get("path"):
            doc_where.append("(" + " OR ".join("d.source_path LIKE ?" for _ in p["filters"]["path"]) + ")")
            doc_vals += ["%%%s%%" % v for v in p["filters"]["path"]]
        if p["filters"].get("extension"):
            doc_where.append("(" + " OR ".join("LOWER(d.filename) LIKE ?" for _ in p["filters"]["extension"]) + ")")
            doc_vals += ["%%.%s" % v.lower().lstrip(".") for v in p["filters"]["extension"]]
        if p["filters"].get("category"):
            cat_ors = []
            for c in p["filters"]["category"]:
                prefixes = _qp.CATEGORY_TYPES.get(c.lower().strip('"'))
                if prefixes:
                    cat_ors.append("(" + " OR ".join("LOWER(d.content_type) LIKE ?" for _ in prefixes) + ")")
                    doc_vals += ["%" + pfx + "%" for pfx in prefixes]
                else:  # 当作扩展名兜底
                    cat_ors.append("LOWER(d.filename) LIKE ?")
                    doc_vals.append("%%.%s" % c.lower().strip('"'))
            doc_where.append("(" + " OR ".join(cat_ors) + ")")
        if p["filters"].get("size"):
            sz_ors = []
            for s in p["filters"]["size"]:
                sb = _qp.size_bounds(s)
                if not sb:
                    continue
                op, nbytes = sb
                sz_ors.append("d.size_bytes %s ?" % op)
                doc_vals.append(nbytes)
            if sz_ors:
                doc_where.append("(" + " AND ".join(sz_ors) + ")")
        for fld, col in (("modified", "d.updated_at"), ("created", "d.created_at")):
            dt_ors = []
            for dv in p["filters"].get(fld, []):
                db2 = _qp.date_bounds(dv)
                if db2:
                    dt_ors.append("(%s >= ? AND %s <= ?)" % (col, col))
                    doc_vals += [db2[0], db2[1]]
            if dt_ors:
                doc_where.append("(" + " OR ".join(dt_ors) + ")")
        if p["filters"].get("collection"):
            try:
                doc_where.append("d.collection_id = ?")
                doc_vals.append(int(p["filters"]["collection"][0]))
            except (ValueError, TypeError):
                pass
        # 排除词（文档级：任一 chunk 命中即整篇排除）；绑定参数由 _doc_filter_vals 统一产出
        excl_vals: list = []

        def _doc_filter_sql(alias_d="d") -> str:
            """documents 级过滤片段（含排除词 + 否定字段过滤），参数与 _doc_filter_vals 对应。"""
            parts = list(doc_where)
            parts += ["%s.id NOT IN (SELECT document_id FROM document_chunks WHERE text LIKE ?)" % alias_d
                      for _ in p["excluded"]]
            negs = p.get("excl_filters") or {}
            if negs.get("name"):
                for v in negs["name"]:
                    parts.append("%s.filename NOT LIKE ?" % alias_d)
            if negs.get("extension"):
                for v in negs["extension"]:
                    parts.append("LOWER(%s.filename) NOT LIKE ?" % alias_d)
            if negs.get("path"):
                for v in negs["path"]:
                    parts.append("(%s.source_path IS NULL OR %s.source_path NOT LIKE ?)" % (alias_d, alias_d))
            if negs.get("category"):
                for c in negs["category"]:
                    prefixes = _qp.CATEGORY_TYPES.get(c.lower())
                    if prefixes:
                        conds = " OR ".join("LOWER(%s.content_type) LIKE ?" % alias_d for _ in prefixes)
                        parts.append("NOT (" + conds + ")")
                    else:  # 未知分类当扩展名兜底（与正路径一致）
                        parts.append("LOWER(%s.filename) NOT LIKE ?" % alias_d)
            return (" AND ".join(parts)) if parts else ""

        def _doc_filter_vals() -> list:
            vals = list(doc_vals)
            vals += ["%%%s%%" % w for w in p["excluded"]]
            negs = p.get("excl_filters") or {}
            for v in negs.get("name", []):
                vals.append("%%%s%%" % v)
            for v in negs.get("extension", []):
                vals.append("%%.%s" % v.lower().lstrip("."))
            for v in negs.get("path", []):
                vals.append("%%%s%%" % v)
            for c in negs.get("category", []):
                prefixes = _qp.CATEGORY_TYPES.get(c.lower())
                if prefixes:
                    vals += ["%" + pfx + "%" for pfx in prefixes]
                else:
                    vals.append("%%.%s" % c.lower().strip('"'))
            return vals

        # ---- trigram 路 ----
        fts_q = p["fts"] or " OR ".join('"%s"' % t.replace('"', '""') for t in terms)
        rows = []
        try:
            dfilter = _doc_filter_sql()
            dvals = _doc_filter_vals()
            if fts_q:
                sql = (
                    "SELECT f.rowid AS chunk_id, c.document_id, c.seq, c.text, "
                    "bm25(document_chunks_fts) AS score "
                    "FROM document_chunks_fts f JOIN document_chunks c ON c.id = f.rowid "
                    "JOIN documents d ON d.id = c.document_id "
                    "WHERE document_chunks_fts MATCH ? "
                    + ("AND " + dfilter + " " if dfilter else "")
                    + "ORDER BY score LIMIT ?"
                )
                vals = [fts_q] + dvals + [limit]
            else:  # 纯过滤（无检索词）：按过滤条件列出文档的 chunks
                sql = (
                    "SELECT c.id AS chunk_id, c.document_id, c.seq, c.text, 0.0 AS score "
                    "FROM document_chunks c JOIN documents d ON d.id = c.document_id "
                    + ("WHERE " + dfilter + " " if dfilter else "")
                    + "ORDER BY c.document_id, c.seq LIMIT ?"
                )
                vals = dvals + [limit]
            rows = [dict(r) for r in conn.execute(sql, vals).fetchall()]  # pi-lens-ignore: python-sql-injection
        except Exception:  # noqa: BLE001 - trigram 查询异常（如特殊字符）降级 LIKE
            rows = []

        # ---- LIKE 兜底：trigram 无命中或存在 <3 字符的词 ----
        short = any(len(t) < 3 for t in terms)
        if (not rows or short) and terms:
            seen = {r["chunk_id"] for r in rows}
            like_ors = " OR ".join("c.text LIKE ?" for _ in terms)
            like_vals = ["%%%s%%" % t for t in terms]
            dfilter = _doc_filter_sql()
            dvals = _doc_filter_vals()
            if dfilter:
                sql = (
                    "SELECT c.id AS chunk_id, c.document_id, c.seq, c.text, 0.0 AS score "
                    "FROM document_chunks c JOIN documents d ON d.id = c.document_id "
                    "WHERE (" + like_ors + ") AND " + dfilter + " "
                    "ORDER BY c.document_id, c.seq LIMIT ?"
                )
                vals = like_vals + dvals + [limit]
            else:
                sql = (
                    "SELECT c.id AS chunk_id, c.document_id, c.seq, c.text, 0.0 AS score "
                    "FROM document_chunks c "
                    "WHERE " + like_ors + " "
                    "ORDER BY c.document_id, c.seq LIMIT ?"
                )
                vals = like_vals + [limit]
            for r in conn.execute(sql, vals).fetchall():  # pi-lens-ignore: python-sql-injection
                if r["chunk_id"] not in seen:
                    rows.append(dict(r))
        return rows[:limit]

    def log_search(self, query: str, collection_id, results: int, uid: int = 0):
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO search_log(query, collection_id, results, uid) VALUES (?, ?, ?, ?)",
                (query, collection_id, results, uid),
            )
            conn.commit()

    def search_history(self, uid: int = 0, limit: int = 15):
        """当前用户的最近搜索（去重、非空、按最近时间），前端下拉建议。"""
        conn = self._conn()
        rows = conn.execute(
            "SELECT query, MAX(ts) AS ts, COUNT(*) AS times FROM search_log "
            "WHERE TRIM(query) != '' AND uid = ? "
            "GROUP BY query ORDER BY ts DESC LIMIT ?",
            (uid, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_history_clear(self, uid: int = 0):
        """只清当前用户的历史（不能全表删，否则成员可清掉所有人的记录）。"""
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM search_log WHERE uid = ?", (uid,))
            conn.commit()

    # ---------------- ask logs（v0.13） ----------------
    def add_ask_log(self, uid: int, question: str, answer: str, citations: list,
                    collection_ids: list, degraded: bool, model: str, took_ms: float) -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO ask_logs(uid, question, answer, citations, collection_ids, degraded, model, took_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, question[:500], answer, json.dumps(citations, ensure_ascii=False),
                 json.dumps(collection_ids or []), 1 if degraded else 0, model, took_ms),
            )
            conn.commit()
            return self._lastrowid(cur)

    def list_ask_logs(self, uid: int = 0, limit: int = 20):
        """uid≠0 只看自己的；uid=0（Bearer/CLI）看全部。"""
        conn = self._conn()
        if uid:
            rows = conn.execute(
                "SELECT id, question, answer, citations, collection_ids, degraded, model, took_ms, created_at "
                "FROM ask_logs WHERE uid = ? ORDER BY id DESC LIMIT ?", (uid, limit)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, question, answer, citations, collection_ids, degraded, model, took_ms, created_at "
                "FROM ask_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["citations"] = json.loads(d["citations"])
            except (ValueError, TypeError):
                d["citations"] = []
            try:
                d["collection_ids"] = json.loads(d["collection_ids"])
            except (ValueError, TypeError):
                d["collection_ids"] = []
            out.append(d)
        return out

    def search_facets(self, parsed: "dict | None" = None, collection_id: "int | None" = None,
                      uid_scope: "list | None" = None):
        """按当前查询的过滤面聚合计数（Qsirch 式侧栏过滤器）。

        parsed: 解析结果（不含本次新选 facet）；uid_scope: 可见知识库 id 列表（None=不过滤）。
        返回 {extensions:[{value,count}], categories:[...], collections:[...]}
        """
        import query_parser as _qp
        conn = self._conn()
        p = parsed or {"fts": "", "excluded": [], "filters": {}, "excl_filters": {}, "words": [], "raw": ""}
        # 复用 fts_search 的过滤构建：临时构造一个只含过滤条件的子查询
        sub = _qp.parse("")
        sub["filters"] = p.get("filters", {})
        sub["excl_filters"] = p.get("excl_filters", {})
        sub["excluded"] = p.get("excluded", [])
        sub["fts"] = p.get("fts", "")
        sub["words"] = p.get("words", [])
        rows = self.fts_search(sub["raw"], collection_id=collection_id, limit=5000, parsed=sub)
        doc_ids = sorted({r["document_id"] for r in rows})
        out = {"extensions": [], "categories": [], "collections": []}
        if not doc_ids:
            return out
        # 文档级聚合
        placeholders = ",".join("?" for _ in doc_ids)
        sql = "SELECT id, filename, content_type, collection_id FROM documents WHERE id IN (%s)" % placeholders
        if uid_scope is not None:
            sql += " AND collection_id IN (%s)" % ",".join("?" for _ in uid_scope)
            docs = conn.execute(sql, doc_ids + list(uid_scope)).fetchall()
        else:
            docs = conn.execute(sql, doc_ids).fetchall()  # pi-lens-ignore: python-sql-injection
        from collections import Counter
        ext_c: Counter = Counter()
        cat_c: Counter = Counter()
        col_c: Counter = Counter()
        for d in docs:
            fn = d["filename"] or ""
            ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else "(none)"
            ext_c[ext] += 1
            ct = (d["content_type"] or "").lower()
            cat = "other"
            for name, prefixes in _qp.CATEGORY_TYPES.items():
                if any(pfx in ct for pfx in prefixes):
                    cat = name
                    break
            cat_c[cat] += 1
            col_c[d["collection_id"]] += 1
        out["extensions"] = [{"value": k, "count": v} for k, v in ext_c.most_common(12)]
        out["categories"] = [{"value": k, "count": v} for k, v in cat_c.most_common(10)]
        if col_c:
            cols = conn.execute("SELECT id, name FROM collections").fetchall()
            names = {c["id"]: c["name"] for c in cols}
            out["collections"] = [{"value": str(k), "label": names.get(k, "#%s" % k), "count": v}
                                  for k, v in col_c.most_common(10)]
        return out

    # ---------------- tokens ----------------
    def list_tokens(self):
        conn = self._conn()
        rows = conn.execute("SELECT * FROM api_tokens ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def create_token(self, token: str, label: str = "") -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO api_tokens(token, label) VALUES (?, ?)", (token, label)
            )
            conn.commit()
            rid = cur.lastrowid
            if rid is None:
                raise RuntimeError("create_token: lastrowid is None")
            return rid

    def delete_token(self, tid: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM api_tokens WHERE id = ?", (tid,))
            conn.commit()

    def token_valid(self, token: str) -> bool:
        conn = self._conn()
        r = conn.execute("SELECT 1 FROM api_tokens WHERE token = ?", (token,)).fetchone()
        return r is not None

    # ---------------- settings ----------------
    def get_setting(self, key: str, default=None):
        conn = self._conn()
        r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key: str, value: str):
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()

    def all_settings(self) -> dict:
        conn = self._conn()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}

    # ---------------- v0.3.0 sources（授权目录抓取源） ----------------
    def list_sources(self, collection_id: int | None = None) -> list:
        conn = self._conn()
        if collection_id is None:
            rows = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
        else:
            rows = conn.execute("SELECT * FROM sources WHERE collection_id = ? ORDER BY id", (collection_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_source(self, sid: int):
        conn = self._conn()
        r = conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()
        return dict(r) if r else None

    def create_source(self, collection_id: int, path: str, label: str = "", recursive: int = 1,
                      interval_sec: int = 0, kind: str = "folder", depth: int = 1,
                      max_pages: int = 30, allow_private: int = 0, exclude_glob: str = "") -> int:
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO sources(collection_id, path, label, recursive, interval_sec, kind, depth, max_pages, allow_private, exclude_glob) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(collection_id, path) DO UPDATE SET enabled = 1, label = excluded.label, "
                "kind = excluded.kind, depth = excluded.depth, max_pages = excluded.max_pages, "
                "allow_private = excluded.allow_private, interval_sec = excluded.interval_sec, "
                "exclude_glob = excluded.exclude_glob",
                (collection_id, path, label, int(bool(recursive)), int(interval_sec or 0),
                 kind or "folder", int(depth if depth is not None else 1),
                 int(max_pages or 30), int(bool(allow_private)), str(exclude_glob or "")),
            )
            conn.commit()
            rid = conn.execute("SELECT id FROM sources WHERE collection_id = ? AND path = ?",
                               (collection_id, path)).fetchone()["id"]
            return int(rid)

    def update_source(self, sid: int, **fields):
        allowed = ("label", "enabled", "recursive", "interval_sec", "depth", "max_pages", "allow_private", "exclude_glob")
        sets, vals = [], []
        for k in allowed:
            if k in fields:
                sets.append("%s = ?" % k)
                vals.append(str(fields[k]) if k in ("label", "exclude_glob") else int(fields[k]))
        if not sets:
            return self.get_source(sid)
        conn = self._conn()
        with self._write_lock:
            conn.execute("UPDATE sources SET %s WHERE id = ?" % ", ".join(sets), vals + [sid])
            conn.commit()
        return self.get_source(sid)

    def set_source_scan(self, sid: int, file_count: int, error: str = ""):
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "UPDATE sources SET last_scan_at = datetime('now'), last_error = ?, file_count = ? WHERE id = ?",
                (error or "", int(file_count), sid))
            conn.commit()

    def delete_source(self, sid: int, keep_docs: bool = True):
        """删除抓取源。keep_docs=False 时连带删除由它入库的文档（仅 status 非 queued 且 source=folder）。"""
        conn = self._conn()
        with self._write_lock:
            if not keep_docs:
                src = conn.execute("SELECT path FROM sources WHERE id = ?", (sid,)).fetchone()
                if src:
                    prefix = src["path"].rstrip("/") + "/"
                    rows = conn.execute(
                        "SELECT id FROM documents WHERE source = 'folder' AND (source_path = ? OR source_path LIKE ?)",
                        (src["path"], prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", "\\")
                    ).fetchall() if False else conn.execute(
                        "SELECT id FROM documents WHERE source = 'folder' AND substr(source_path, 1, length(?)) = ?",
                        (prefix, prefix)).fetchall()
                    for r in rows:
                        conn.execute("DELETE FROM documents WHERE id = ?", (r["id"],))
            conn.execute("DELETE FROM sources WHERE id = ?", (sid,))
            conn.commit()

    def find_document_by_source(self, source_path: str):
        conn = self._conn()
        r = conn.execute("SELECT * FROM documents WHERE source_path = ? ORDER BY id DESC LIMIT 1",
                         (source_path,)).fetchone()
        return dict(r) if r else None

    def create_folder_document(self, collection_id: int, filename: str, content_type: str, size_bytes: int,
                               sha256: str, source_path: str, mtime: int) -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO documents(collection_id, filename, content_type, size_bytes, sha256, status, "
                "source, source_path, source_mtime) VALUES (?, ?, ?, ?, ?, 'queued', 'folder', ?, ?)",
                (collection_id, filename, content_type, int(size_bytes), sha256, source_path, int(mtime)))
            conn.commit()
            return self._lastrowid(cur)

    def set_document_sha(self, doc_id: int, sha256: str, mtime: int, size_bytes: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "UPDATE documents SET sha256 = ?, source_mtime = ?, size_bytes = ?, updated_at = datetime('now') WHERE id = ?",
                (sha256, int(mtime), int(size_bytes), doc_id))
            conn.commit()

    def set_document_source_path(self, doc_id: int, path: str):
        conn = self._conn()
        with self._write_lock:
            conn.execute("UPDATE documents SET source_path = ? WHERE id = ?", (path, doc_id))
            conn.commit()

    def create_web_document(self, collection_id: int, filename: str, size_bytes: int,
                            sha256: str, url: str, source_path: str = "") -> int:
        """网页抓取文档：source='web'，source_path 存副本文件路径（URL 存 source_url）。
        调用方必须**先落盘副本**再调本方法，source_path 填已存在的文件路径（避免队列竞态）。"""
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO documents(collection_id, filename, content_type, size_bytes, sha256, status, "
                "source, source_path, source_mtime, source_url) VALUES (?, ?, 'text/markdown', ?, ?, 'queued', 'web', ?, ?, ?)",
                (collection_id, filename, int(size_bytes), sha256, source_path, int(time.time()), url))
            conn.commit()
            return self._lastrowid(cur)

    def web_documents(self, collection_id: int | None = None) -> list:
        conn = self._conn()
        if collection_id is None:
            rows = conn.execute("SELECT * FROM documents WHERE source = 'web'").fetchall()
        else:
            rows = conn.execute("SELECT * FROM documents WHERE source = 'web' AND collection_id = ?",
                                (collection_id,)).fetchall()
        return [dict(r) for r in rows]

    def folder_documents(self, collection_id: int | None = None) -> list:
        conn = self._conn()
        if collection_id is None:
            rows = conn.execute("SELECT * FROM documents WHERE source = 'folder'").fetchall()
        else:
            rows = conn.execute("SELECT * FROM documents WHERE source = 'folder' AND collection_id = ?",
                                (collection_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---------------- v0.3.0 memories ----------------
    def list_memories(self, collection_id: int | None = None, kind: str | None = None, limit: int = 200) -> list:
        conn = self._conn()
        sql, vals = "SELECT * FROM memories WHERE 1=1", []
        if collection_id is not None:
            sql += " AND collection_id = ?"
            vals.append(collection_id)
        if kind:
            sql += " AND kind = ?"
            vals.append(kind)
        sql += " ORDER BY pinned DESC, updated_at DESC LIMIT ?"
        vals.append(int(limit))
        return [dict(r) for r in conn.execute(sql, vals).fetchall()]

    def get_memory(self, mid: int):
        r = self._conn().execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone()
        return dict(r) if r else None

    def create_memory(self, content: str, kind: str = "fact", collection_id: int | None = None,
                      source: str = "", pinned: int = 0) -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO memories(content, kind, collection_id, source, pinned) VALUES (?, ?, ?, ?, ?)",
                (content, kind, collection_id, source, int(bool(pinned))))
            conn.commit()
            return self._lastrowid(cur)

    def update_memory(self, mid: int, content: str | None = None, kind: str | None = None,
                      pinned: int | None = None):
        sets, vals = [], []
        if content is not None:
            sets.append("content = ?")
            vals.append(content)
        if kind is not None:
            sets.append("kind = ?")
            vals.append(kind)
        if pinned is not None:
            sets.append("pinned = ?")
            vals.append(int(bool(pinned)))
        if not sets:
            return self.get_memory(mid)
        conn = self._conn()
        with self._write_lock:
            conn.execute("UPDATE memories SET %s, updated_at = datetime('now') WHERE id = ?" % ", ".join(sets),
                         vals + [mid])
            conn.commit()
        return self.get_memory(mid)

    def delete_memory(self, mid: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
            conn.commit()

    def search_memories(self, query: str, limit: int = 20) -> list:
        """记忆检索：FTS5 临时匹配（memories 表小，用 LIKE + 关键词评分即可）。"""
        conn = self._conn()
        rows = conn.execute("SELECT * FROM memories ORDER BY pinned DESC, updated_at DESC").fetchall()
        q = (query or "").strip().lower()
        out = []
        for r in rows:
            d = dict(r)
            c = d["content"].lower()
            score = (3 if q and q in c else 0) + sum(1 for w in q.split() if w and w in c)
            if score > 0 or not q:
                d["score"] = score
                out.append(d)
        out.sort(key=lambda x: -x["score"])
        return out[:limit]

    def count_memories(self) -> int:
        return int(self._conn().execute("SELECT COUNT(*) FROM memories").fetchone()[0])

    # ---------------- v0.10.0 工作事件层（追加型流水，愿景文档第十节） ----------------

    _EVENT_ACTIONS = (
        "search", "read", "write", "upload", "delete", "collect", "distill",
        "source_scan", "ocr", "recall", "feedback",
    )

    def add_event(self, uid: int, session_id: str, channel: str, action: str,
                  object_type: str = "", object_ref: str = "", collection_id: int | None = None,
                  result: str = "ok", detail: str = "") -> int:
        """追加一条工作事件。隐私边界：detail 只存元数据摘要（查询词/文件名/工具名），禁止存 prompt/正文原文。"""
        if action not in self._EVENT_ACTIONS:
            raise ValueError(f"unknown action: {action}")
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO work_events(uid, session_id, channel, action, object_type, object_ref,"
                " collection_id, result, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(uid), session_id[:128], channel[:32], action, object_type[:64], object_ref[:256],
                 collection_id, result[:16], detail[:512]))
            conn.commit()
            return self._lastrowid(cur)

    def list_events(self, uid: int | None = None, session_id: str = "", action: str = "",
                    collection_id: int | None = None, limit: int = 100) -> list:
        conn = self._conn()
        sql, vals = "SELECT * FROM work_events WHERE 1=1", []
        if uid is not None:
            sql += " AND uid = ?"
            vals.append(int(uid))
        if session_id:
            sql += " AND session_id = ?"
            vals.append(session_id)
        if action:
            sql += " AND action = ?"
            vals.append(action)
        if collection_id is not None:
            sql += " AND collection_id = ?"
            vals.append(int(collection_id))
        sql += " ORDER BY id DESC LIMIT ?"
        vals.append(max(1, min(500, int(limit))))
        return [dict(r) for r in conn.execute(sql, vals).fetchall()]

    def event_stats(self, days: int = 30) -> dict:
        """按 action/uid 聚合，供工作关系识别层后续消费。"""
        conn = self._conn()
        cutoff = f"datetime('now', '-{max(1, min(365, int(days)))} days')"
        by_action = conn.execute(
            f"SELECT action, COUNT(*) AS n FROM work_events WHERE ts >= {cutoff} GROUP BY action ORDER BY n DESC"
        ).fetchall()
        by_uid = conn.execute(
            f"SELECT uid, COUNT(*) AS n FROM work_events WHERE ts >= {cutoff} GROUP BY uid ORDER BY n DESC"
        ).fetchall()
        sessions = conn.execute(
            f"SELECT COUNT(DISTINCT session_id) AS n FROM work_events WHERE ts >= {cutoff}"
        ).fetchone()
        by_day = conn.execute(
            f"SELECT date(ts) AS day, COUNT(*) AS n FROM work_events WHERE ts >= {cutoff} GROUP BY date(ts) ORDER BY day"
        ).fetchall()
        return {"days": int(days), "by_action": [dict(r) for r in by_action],
                "by_uid": [dict(r) for r in by_uid], "sessions": int(sessions["n"]),
                "by_day": [dict(r) for r in by_day]}

    # ---------------- v0.11 会话蒸馏（event_distill.py 消费） ----------------
    def undistilled_sessions(self, limit: int = 20) -> list[str]:
        """有 ≥3 条未蒸馏事件的会话 ID，按最早事件时间升序（老的先蒸）。"""
        conn = self._conn()
        rows = conn.execute(
            "SELECT session_id FROM work_events WHERE distilled = 0 AND session_id != '' "
            "GROUP BY session_id HAVING COUNT(*) >= 3 "
            "ORDER BY MIN(ts) LIMIT ?",
            (max(1, min(100, int(limit))),),
        ).fetchall()
        return [r["session_id"] for r in rows]

    def events_for_session(self, session_id: str, limit: int = 200) -> list:
        """单会话全部事件，按时间升序（蒸馏聚合用）。"""
        conn = self._conn()
        rows = conn.execute(
            "SELECT uid, session_id, channel, action, object_type, object_ref, result, ts "
            "FROM work_events WHERE session_id = ? ORDER BY ts ASC, id ASC LIMIT ?",
            (str(session_id), max(1, min(1000, int(limit)))),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_session_distilled(self, session_id: str, made: bool = True) -> int:
        """标记会话事件已蒸馏（made=False 表示噪声会话直接跳过）。返回受影响行数。"""
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "UPDATE work_events SET distilled = ? WHERE session_id = ? AND distilled = 0",
                (1 if made else 2, str(session_id)),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def knowledge_delete_by_source(self, source_ref: str) -> int:
        """按 source_ref 删 knowledge 条目（会话重蒸馏幂等用）。同步清 FTS。"""
        if not source_ref:
            return 0
        conn = self._conn()
        with self._write_lock:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge WHERE source_ref = ?", (source_ref,)
            ).fetchall()]
            if not ids:
                return 0
            marks = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM knowledge_fts WHERE rowid IN ({marks})", ids)
            cur = conn.execute(f"DELETE FROM knowledge WHERE id IN ({marks})", ids)
            conn.commit()
            return int(cur.rowcount or 0)

    def prune_events(self, keep_days: int = 180) -> int:
        """保留策略：默认 180 天，防止流水无限膨胀。返回删除行数。"""
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "DELETE FROM work_events WHERE ts < datetime('now', ?)",
                (f"-{max(7, int(keep_days))} days",))
            conn.commit()
            return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    # ---------------- v0.10.0 记忆使用反馈（评价指标埋点） ----------------

    def add_feedback(self, uid: int, memory_id: int | None, event_id: int | None,
                     used: bool, helpful: bool, experiment: str = "", note: str = "") -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO memory_feedback(uid, memory_id, event_id, used, helpful, experiment, note)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (int(uid), memory_id, event_id, int(bool(used)), int(bool(helpful)),
                 experiment[:64], note[:256]))
            conn.commit()
            return self._lastrowid(cur)

    def feedback_stats(self, experiment: str = "") -> dict:
        """记忆有效复用率/正负增益率的原始聚合。对照实验按 experiment 字段拆分。"""
        conn = self._conn()
        if experiment:
            rows = conn.execute(
                "SELECT COUNT(*) AS total, SUM(used) AS used, SUM(helpful) AS helpful"
                " FROM memory_feedback WHERE experiment = ?", (experiment,)).fetchone()
        else:
            rows = conn.execute(
                "SELECT COUNT(*) AS total, SUM(used) AS used, SUM(helpful) AS helpful"
                " FROM memory_feedback").fetchone()
        total = int(rows["total"] or 0)
        used = int(rows["used"] or 0)
        helpful = int(rows["helpful"] or 0)
        return {"total": total, "used": used, "helpful": helpful,
                "adopt_rate": round(used / total, 3) if total else 0.0,
                "helpful_rate": round(helpful / total, 3) if total else 0.0}

    # ---------------- v0.3.0 threads ----------------
    def list_threads(self, collection_id: int | None = None, limit: int = 50) -> list:
        conn = self._conn()
        sql = ("SELECT t.*, (SELECT COUNT(*) FROM thread_messages m WHERE m.thread_id = t.id) AS message_count "
               "FROM threads t")
        if collection_id is None:
            rows = conn.execute(sql + " ORDER BY t.updated_at DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute(sql + " WHERE t.collection_id = ? ORDER BY t.updated_at DESC LIMIT ?",
                                (collection_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def get_thread(self, tid: int):
        r = self._conn().execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
        return dict(r) if r else None

    def create_thread(self, title: str = "", collection_id: int | None = None) -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute("INSERT INTO threads(title, collection_id) VALUES (?, ?)", (title, collection_id))
            conn.commit()
            return self._lastrowid(cur)

    def touch_thread(self, tid: int, title: str | None = None):
        conn = self._conn()
        with self._write_lock:
            if title:
                conn.execute("UPDATE threads SET updated_at = datetime('now'), title = ? WHERE id = ?", (title, tid))
            else:
                conn.execute("UPDATE threads SET updated_at = datetime('now') WHERE id = ?", (tid,))
            conn.commit()

    def delete_thread(self, tid: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM threads WHERE id = ?", (tid,))
            conn.commit()

    def add_message(self, tid: int, role: str, content: str, meta: str = "") -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO thread_messages(thread_id, role, content, meta) VALUES (?, ?, ?, ?)",
                (tid, role, content, meta))
            conn.execute("UPDATE threads SET updated_at = datetime('now') WHERE id = ?", (tid,))
            conn.commit()
            return self._lastrowid(cur)

    def list_messages(self, tid: int, limit: int = 200) -> list:
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM thread_messages WHERE thread_id = ? ORDER BY id ASC LIMIT ?", (tid, limit)).fetchall()
        return [dict(r) for r in rows]

    def count_threads(self) -> int:
        return int(self._conn().execute("SELECT COUNT(*) FROM threads").fetchone()[0])

    # ---------------- v0.4.0 users / members（团队版） ----------------
    def upsert_user(self, uid: int, username: str = "") -> dict:
        """飞牛网关注入的 uid 首次见到自动建档；已存在则更新 last_seen_at。"""
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO users(uid, username) VALUES (?, ?) "
                "ON CONFLICT(uid) DO UPDATE SET last_seen_at = datetime('now')"
                ", username = CASE WHEN excluded.username != '' THEN excluded.username ELSE users.username END",
                (int(uid), username or ""),
            )
            conn.commit()
        r = conn.execute("SELECT * FROM users WHERE uid = ?", (int(uid),)).fetchone()
        return dict(r) if r else {}

    def get_user(self, uid: int):
        r = self._conn().execute("SELECT * FROM users WHERE uid = ?", (int(uid),)).fetchone()
        return dict(r) if r else None

    def list_users(self) -> list:
        rows = self._conn().execute("SELECT * FROM users ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def set_user_role(self, uid: int, role: str, disabled: int | None = None) -> bool:
        if role not in ("owner", "admin", "member"):
            raise ValueError("role 非法: %r" % role)
        conn = self._conn()
        with self._write_lock:
            # 未建档的 uid（从未登录过的飞牛用户）允许预置角色：先建档再改
            conn.execute("INSERT OR IGNORE INTO users(uid, username, role) VALUES (?, '', 'member')", (int(uid),))
            if disabled is None:
                conn.execute("UPDATE users SET role = ? WHERE uid = ?", (role, int(uid)))
            else:
                conn.execute("UPDATE users SET role = ?, disabled = ? WHERE uid = ?", (role, int(bool(disabled)), int(uid)))
            conn.commit()
            return True

    def list_members(self, cid: int) -> list:
        rows = self._conn().execute(
            "SELECT m.*, COALESCE(u.username, '') AS username FROM collection_members m "
            "LEFT JOIN users u ON u.uid = m.uid WHERE m.collection_id = ? ORDER BY m.created_at",
            (cid,),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_member(self, cid: int, uid: int, role: str = "reader") -> bool:
        if role not in ("admin", "editor", "reader"):
            raise ValueError("member role 非法: %r" % role)
        c = self.get_collection(cid)
        if not c:
            return False
        if c["owner_uid"] == uid:
            raise ValueError("不能把 owner 加为成员")
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO collection_members(collection_id, uid, role) VALUES (?, ?, ?) "
                "ON CONFLICT(collection_id, uid) DO UPDATE SET role = excluded.role",
                (cid, int(uid), role),
            )
            conn.commit()
        return True

    def remove_member(self, cid: int, uid: int) -> bool:
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM collection_members WHERE collection_id = ? AND uid = ?", (cid, int(uid)))
            conn.commit()
            return conn.total_changes > 0

    def set_collection_owner(self, cid: int, uid: int) -> bool:
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM collection_members WHERE collection_id = ? AND uid = ?", (cid, int(uid)))
            conn.execute("UPDATE collections SET owner_uid = ? WHERE id = ?", (int(uid), cid))
            conn.commit()
            return conn.total_changes > 0

    # ---------- v0.9.0 知识提炼与知识图谱 ----------

    def knowledge_add(self, collection_id: int, content: str, title: str = "", kind: str = "summary",
                      doc_id: "int | None" = None, source_ref: str = "", score: float = 0.0,
                      engine: str = "heuristic") -> int:
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO knowledge(collection_id, doc_id, kind, title, content, source_ref, score, engine) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (int(collection_id), doc_id, kind, title, content, source_ref, float(score), engine),
            )
            conn.commit()
            return int(cur.lastrowid or 0)

    def knowledge_delete_for_doc(self, doc_id: int) -> int:
        """reparse/删除文档时清掉旧提炼，避免陈旧知识残留。"""
        conn = self._conn()
        with self._write_lock:
            n = conn.execute("DELETE FROM knowledge WHERE doc_id = ?", (int(doc_id),)).rowcount
            conn.commit()
            return int(n or 0)

    def knowledge_list(self, collection_id: "int | None" = None, kind: "str | None" = None,
                       limit: int = 50, offset: int = 0, uid_scope: "list | None" = None):
        conn = self._conn()
        sql = ("SELECT k.*, d.filename AS doc_filename, c.name AS collection_name "
               "FROM knowledge k LEFT JOIN documents d ON d.id = k.doc_id "
               "LEFT JOIN collections c ON c.id = k.collection_id WHERE 1=1")
        args: list = []
        if uid_scope is not None:
            if not uid_scope:
                return []
            sql += " AND k.collection_id IN (%s)" % ",".join("?" for _ in uid_scope)
            args.extend(uid_scope)
        if collection_id is not None:
            sql += " AND k.collection_id = ?"
            args.append(int(collection_id))
        if kind:
            sql += " AND k.kind = ?"
            args.append(kind)
        sql += " ORDER BY k.score DESC, k.id DESC LIMIT ? OFFSET ?"
        args.extend([int(limit), int(offset)])
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def knowledge_search(self, query: str, uid_scope: "list | None" = None, limit: int = 8):
        """knowledge 检索：trigram FTS + 2 字词 LIKE 兼容（同 fts_search 策略）。"""
        conn = self._conn()
        if not query.strip():
            return []
        term = query.strip()
        use_fts = len(term) >= 3
        rows: list = []
        if use_fts:
            sql = ("SELECT k.id, k.collection_id, k.doc_id, k.kind, k.title, k.content, k.source_ref, k.score, "
                   "d.filename AS doc_filename, c.name AS collection_name, "
                   "snippet(knowledge_fts, 1, '『', '』', '…', 12) AS snip "
                   "FROM knowledge_fts f JOIN knowledge k ON k.id = f.rowid "
                   "LEFT JOIN documents d ON d.id = k.doc_id "
                   "LEFT JOIN collections c ON c.id = k.collection_id "
                   "WHERE knowledge_fts MATCH ?")
            args: list = ['"%s"' % term.replace('"', '""')]
            if uid_scope is not None:
                if not uid_scope:
                    return []
                sql += " AND k.collection_id IN (%s)" % ",".join("?" for _ in uid_scope)
                args.extend(uid_scope)
            sql += " ORDER BY rank LIMIT ?"
            args.append(int(limit))
            try:
                rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
            except Exception:  # noqa: BLE001 - 特殊字符降级 LIKE
                rows = []
        if not rows:
            like = "%" + term.replace("%", "").replace("_", "") + "%"
            sql = ("SELECT k.id, k.collection_id, k.doc_id, k.kind, k.title, k.content, k.source_ref, k.score, "
                   "d.filename AS doc_filename, c.name AS collection_name, "
                   "substr(k.content, max(1, instr(k.content, ?) - 10), 60) AS snip "
                   "FROM knowledge k LEFT JOIN documents d ON d.id = k.doc_id "
                   "LEFT JOIN collections c ON c.id = k.collection_id "
                   "WHERE (k.content LIKE ? OR k.title LIKE ?)")
            args = [term.replace("%", "").replace("_", ""), like, like]
            if uid_scope is not None:
                if not uid_scope:
                    return []
                sql += " AND k.collection_id IN (%s)" % ",".join("?" for _ in uid_scope)
                args.extend(uid_scope)
            sql += " ORDER BY k.score DESC, k.id DESC LIMIT ?"
            args.append(int(limit))
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        return rows

    def kg_upsert_node(self, collection_id: int, name: str, kind: str = "term", weight: float = 0.0) -> int:
        conn = self._conn()
        with self._write_lock:
            try:
                conn.execute(
                    "INSERT INTO kg_nodes(collection_id, name, kind, weight) VALUES (?,?,?,?) "
                    "ON CONFLICT(collection_id, name) DO UPDATE SET "
                    "weight = weight + excluded.weight, kind = excluded.kind",
                    (int(collection_id), name, kind, float(weight)),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                # collection 已被并发删除：拒绝重建孤儿节点
                conn.rollback()
                return 0
            row = conn.execute(
                "SELECT id FROM kg_nodes WHERE collection_id = ? AND name = ?", (int(collection_id), name)
            ).fetchone()
            return int(row["id"] if row else 0)

    def kg_upsert_edge(self, collection_id: int, src_id: int, dst_id: int, weight: float = 1.0,
                       doc_id: "int | None" = None) -> None:
        if int(src_id) == int(dst_id):
            return
        conn = self._conn()
        with self._write_lock:
            try:
                conn.execute(
                    "INSERT INTO kg_edges(collection_id, src_id, dst_id, weight, doc_id) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(collection_id, src_id, dst_id) DO UPDATE SET "
                    "weight = weight + excluded.weight",
                    (int(collection_id), int(src_id), int(dst_id), float(weight), doc_id),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                # FK 失败 = 边指向的节点/文档已被并发删除（清理与队列竞争），丢弃该边
                conn.rollback()

    def kg_graph(self, collection_id: "int | None" = None, uid_scope: "list | None" = None,
                 top: int = 60) -> dict:
        """图谱视图：top 节点 + 它们之间的边（前端 SVG 渲染）。"""
        conn = self._conn()
        nsql = "SELECT id, collection_id, name, kind, weight FROM kg_nodes WHERE 1=1"
        args: list = []
        if uid_scope is not None:
            if not uid_scope:
                return {"nodes": [], "edges": []}
            nsql += " AND collection_id IN (%s)" % ",".join("?" for _ in uid_scope)
            args.extend(uid_scope)
        if collection_id is not None:
            nsql += " AND collection_id = ?"
            args.append(int(collection_id))
        nsql += " ORDER BY weight DESC LIMIT ?"
        args.append(int(top))
        nodes = [dict(r) for r in conn.execute(nsql, args).fetchall()]
        if not nodes:
            return {"nodes": [], "edges": []}
        ids = [n["id"] for n in nodes]
        idset = set(ids)
        ph = ",".join("?" for _ in ids)
        esql = f"SELECT id, collection_id, src_id, dst_id, weight, doc_id FROM kg_edges WHERE src_id IN ({ph}) AND dst_id IN ({ph}) ORDER BY weight DESC LIMIT 400"
        edges = []
        for r in conn.execute(esql, ids + ids).fetchall():
            d = dict(r)
            if d["src_id"] in idset and d["dst_id"] in idset:
                edges.append(d)
        return {"nodes": nodes, "edges": edges}

    def kg_entity(self, node_id: int, uid_scope: "list | None" = None) -> "dict | None":
        """实体详情：节点属性 + 邻居 + 关联 knowledge 与原始文档。
        documents 取双路：边上的 doc_id（共现证据）∪ 该库内内容含实体名的文档（全文回溯，保证新建文档立即可见）。"""
        conn = self._conn()
        row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (int(node_id),)).fetchone()
        if not row:
            return None
        node = dict(row)
        if uid_scope is not None and node["collection_id"] not in set(uid_scope):
            return None
        cid = node["collection_id"]
        neighbors = conn.execute(
            "SELECT n.id, n.name, n.kind, e.weight, e.doc_id FROM kg_edges e "
            "JOIN kg_nodes n ON n.id = CASE WHEN e.src_id = ? THEN e.dst_id ELSE e.src_id END "
            "WHERE (e.src_id = ? OR e.dst_id = ?) ORDER BY e.weight DESC LIMIT 24",
            (node_id, node_id, node_id),
        ).fetchall()
        docs: dict[int, dict] = {}
        for nb in neighbors:
            did = nb["doc_id"]
            if did and did not in docs:
                drow = conn.execute(
                    "SELECT id, filename, collection_id FROM documents WHERE id = ?", (did,)
                ).fetchone()
                if drow:
                    docs[did] = dict(drow)
        # 全文回溯路：库内内容含实体名的文档（限已就绪），与边采样取并集
        for drow in conn.execute(
            "SELECT d.id, d.filename, d.collection_id FROM documents d "
            "JOIN document_chunks c ON c.document_id = d.id "
            "WHERE d.collection_id = ? AND d.status = 'ready' AND c.text LIKE ? "
            "ORDER BY d.id DESC LIMIT 12",
            (cid, "%" + node["name"] + "%"),
        ).fetchall():
            did = drow["id"]
            if did not in docs:
                docs[did] = dict(drow)
        krows = conn.execute(
            "SELECT id, doc_id, kind, title, content, source_ref FROM knowledge "
            "WHERE collection_id = ? AND (content LIKE ? OR title LIKE ?) ORDER BY score DESC LIMIT 10",
            (cid, "%" + node["name"] + "%", "%" + node["name"] + "%"),
        ).fetchall()
        node["neighbors"] = [dict(n) for n in neighbors]
        node["documents"] = list(docs.values())
        node["knowledge"] = [dict(k) for k in krows]
        return node
