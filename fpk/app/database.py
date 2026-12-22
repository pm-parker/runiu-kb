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

SCHEMA_VERSION = 2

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
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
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
  embedding TEXT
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
"""


class Database:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, "runiu-kb.db")
        self._local = threading.local()
        self._write_lock = threading.RLock()
        try:
            os.makedirs(data_dir, exist_ok=True)
        except OSError as e:
            raise RuntimeError("无法创建数据目录 %s: %r" % (data_dir, e)) from e
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._local.conn = conn
        return conn

    def _init_schema(self):
        conn = self._conn()
        with self._write_lock:
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
            conn.commit()

    def _migrate(self, conn):
        """增量迁移（已安装库无该列时补列）。幂等。"""
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "note" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN note TEXT NOT NULL DEFAULT ''")

    # ---------------- collections ----------------
    def list_collections(self):
        conn = self._conn()
        rows = conn.execute(
            "SELECT c.*, "
            "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id) AS doc_count, "
            "(SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id AND d.status = 'ready') AS ready_count "
            "FROM collections c ORDER BY c.updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_collection(self, cid: int):
        conn = self._conn()
        r = conn.execute("SELECT * FROM collections WHERE id = ?", (cid,)).fetchone()
        return dict(r) if r else None

    def create_collection(self, name: str, description: str = ""):
        conn = self._conn()
        with self._write_lock:
            cur = conn.execute(
                "INSERT INTO collections(name, description) VALUES (?, ?)",
                (name.strip(), description.strip()),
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
        conn = self._conn()
        with self._write_lock:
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
        """chunks: list[str]。替换文档分块并同步 FTS5（触发器自动）。"""
        conn = self._conn()
        with self._write_lock:
            conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
            conn.executemany(
                "INSERT INTO document_chunks(document_id, seq, text) VALUES (?, ?, ?)",
                [(doc_id, i, t) for i, t in enumerate(chunks)],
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
            "SELECT id, seq, text, embedding FROM document_chunks WHERE document_id = ? ORDER BY seq LIMIT ?",
            (doc_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def chunks_without_embedding(self, limit: int = 500):
        conn = self._conn()
        rows = conn.execute(
            "SELECT id, text FROM document_chunks WHERE embedding IS NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- search ----------------
    def fts_search(self, query: str, collection_id: int | None = None, limit: int = 20):
        """检索，返回 [{chunk_id, document_id, seq, text, score}]。

        中文分词策略（实测 sqlite 3.40.1）：
        - unicode61 对连续汉字失效（整段汉字 = 1 token），故用 trigram
        - trigram 只命中 ≥3 字符的词；中文 2 字词（知识/软件）是盲区
        - 兜底：trigram 无命中或词 <3 字符时，应用层 LIKE 补检
        """
        conn = self._conn()
        query = (query or "").strip()
        if not query:
            return []
        terms = [t for t in query.split() if t]
        if not terms:
            return []

        # ---- trigram 路 ----
        fts_q = " OR ".join('"%s"' % t.replace('"', '""') for t in terms)
        rows = []
        try:
            if collection_id is not None:
                sql = (
                    "SELECT f.rowid AS chunk_id, c.document_id, c.seq, c.text, "
                    "bm25(document_chunks_fts) AS score "
                    "FROM document_chunks_fts f JOIN document_chunks c ON c.id = f.rowid "
                    "WHERE document_chunks_fts MATCH ? "
                    "AND c.document_id IN (SELECT id FROM documents WHERE collection_id = ?) "
                    "ORDER BY score LIMIT ?"
                )
                vals = [fts_q, collection_id, limit]
            else:
                sql = (
                    "SELECT f.rowid AS chunk_id, c.document_id, c.seq, c.text, "
                    "bm25(document_chunks_fts) AS score "
                    "FROM document_chunks_fts f JOIN document_chunks c ON c.id = f.rowid "
                    "WHERE document_chunks_fts MATCH ? "
                    "ORDER BY score LIMIT ?"
                )
                vals = [fts_q, limit]
            rows = [dict(r) for r in conn.execute(sql, vals).fetchall()]  # pi-lens-ignore: python-sql-injection
        except Exception:  # noqa: BLE001 - trigram 查询异常（如特殊字符）降级 LIKE
            rows = []

        # ---- LIKE 兜底：trigram 无命中或存在 <3 字符的词 ----
        short = any(len(t) < 3 for t in terms)
        if not rows or short:
            seen = {r["chunk_id"] for r in rows}
            like_q = "%" + query + "%"
            if collection_id is not None:
                sql = (
                    "SELECT c.id AS chunk_id, c.document_id, c.seq, c.text, 0.0 AS score "
                    "FROM document_chunks c JOIN documents d ON d.id = c.document_id "
                    "WHERE c.text LIKE ? AND d.collection_id = ? "
                    "ORDER BY c.document_id, c.seq LIMIT ?"
                )
                vals = [like_q, collection_id, limit]
            else:
                sql = (
                    "SELECT c.id AS chunk_id, c.document_id, c.seq, c.text, 0.0 AS score "
                    "FROM document_chunks c "
                    "WHERE c.text LIKE ? "
                    "ORDER BY c.document_id, c.seq LIMIT ?"
                )
                vals = [like_q, limit]
            for r in conn.execute(sql, vals).fetchall():  # pi-lens-ignore: python-sql-injection
                if r["chunk_id"] not in seen:
                    rows.append(dict(r))
        return rows[:limit]

    def log_search(self, query: str, collection_id, results: int):
        conn = self._conn()
        with self._write_lock:
            conn.execute(
                "INSERT INTO search_log(query, collection_id, results) VALUES (?, ?, ?)",
                (query, collection_id, results),
            )
            conn.commit()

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

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None