"""平台存储层：SQLite（多用户策略平台的持久化底座）。

设计约束（见 docs/architecture/platform-blueprint.md）：

* 单文件 SQLite，零运维；后续整体迁移 PostgreSQL 只需换掉本模块实现。
* 每次调用独立连接 + WAL，避免 FastAPI 线程池下的跨线程连接问题。
* 不引入 ORM，保持零第三方依赖。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

__all__ = [
    "db_path",
    "connect",
    "init_schema",
    "now_iso",
    "row_to_dict",
    "rows_to_dicts",
    # users
    "create_user",
    "get_user",
    "get_user_by_username",
    "list_users",
    "touch_login",
    "bump_token_version",
    "set_user_role",
    "delete_user",
    # strategies
    "create_strategy",
    "get_strategy",
    "list_strategies",
    "update_strategy",
    "delete_strategy",
    "list_strategy_versions",
    "create_strategy_version",
    # runs
    "create_run",
    "update_run",
    "get_run",
    "list_runs",
]

_INIT_LOCK = threading.Lock()
_INITIALISED: set[str] = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    email         TEXT,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user',
    nickname      TEXT,
    token_version INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS strategies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    slug        TEXT NOT NULL,
    description TEXT,
    code        TEXT NOT NULL,
    manifest    TEXT,
    visibility  TEXT NOT NULL DEFAULT 'private',
    builtin     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (owner_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_strategies_owner ON strategies(owner_id);
CREATE INDEX IF NOT EXISTS idx_strategies_slug ON strategies(slug);

CREATE TABLE IF NOT EXISTS strategy_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    version_no  INTEGER NOT NULL,
    code        TEXT NOT NULL,
    manifest    TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE (strategy_id, version_no)
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    strategy_id INTEGER REFERENCES strategies(id) ON DELETE SET NULL,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    params      TEXT,
    result      TEXT,
    error       TEXT,
    created_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_owner ON runs(owner_id, kind, id DESC);
"""


def now_iso() -> str:
    """统一时间戳格式（UTC，秒级 ISO8601）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def db_path() -> Path:
    """数据库文件路径。

    优先 ``QUANT_PLATFORM_DB``；否则落在 ``QUANT_CACHE_DIR``（默认 ``D:\\ai\\cache``）下。
    """
    explicit = os.environ.get("QUANT_PLATFORM_DB", "").strip()
    if explicit:
        return Path(explicit)
    cache_dir = os.environ.get("QUANT_CACHE_DIR", "").strip() or r"D:\ai\cache"
    return Path(cache_dir) / "platform.db"


@contextmanager
def connect():
    """打开一个连接（独立连接 + WAL）。"""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        yield conn
    finally:
        conn.close()


def init_schema() -> Path:
    """建表（幂等）。"""
    path = db_path()
    key = str(path)
    with _INIT_LOCK:
        if key in _INITIALISED and path.exists():
            return path
        with connect() as conn:
            conn.executescript(SCHEMA)
        _INITIALISED.add(key)
    return path


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [{key: row[key] for key in row.keys()} for row in rows]


# ==========================================
# users
# ==========================================
def create_user(
    username: str,
    password_hash: str,
    email: Optional[str] = None,
    role: str = "user",
    nickname: Optional[str] = None,
) -> int:
    init_schema()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, email, password_hash, role, nickname, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (username, email, password_hash, role, nickname, now_iso()),
        )
        return int(cur.lastrowid)


def get_user(user_id: int) -> Optional[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        return row_to_dict(
            conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        )


def list_users() -> List[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        return rows_to_dicts(conn.execute("SELECT * FROM users ORDER BY id").fetchall())


def touch_login(user_id: int) -> None:
    init_schema()
    with connect() as conn:
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (now_iso(), user_id))


def bump_token_version(user_id: int) -> int:
    """改密 / 强制下线：令牌版本 +1，所有旧 JWT 立即失效。"""
    init_schema()
    with connect() as conn:
        conn.execute(
            "UPDATE users SET token_version = token_version + 1 WHERE id=?", (user_id,)
        )
        row = conn.execute("SELECT token_version FROM users WHERE id=?", (user_id,)).fetchone()
        return int(row["token_version"]) if row else 1


def set_user_role(user_id: int, role: str) -> None:
    init_schema()
    with connect() as conn:
        conn.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))


def delete_user(user_id: int) -> None:
    init_schema()
    with connect() as conn:
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))


# ==========================================
# strategies
# ==========================================
def _slugify(name: str) -> str:
    keep = [c if (c.isalnum() or c in "-_") else "-" for c in (name or "").strip().lower()]
    slug = "".join(keep).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "strategy"


def create_strategy(
    owner_id: int,
    name: str,
    code: str,
    description: Optional[str] = None,
    visibility: str = "private",
    manifest: Optional[Dict[str, Any]] = None,
    builtin: bool = False,
    slug: Optional[str] = None,
) -> int:
    init_schema()
    base = slug or _slugify(name)
    with connect() as conn:
        candidate = base
        suffix = 2
        while conn.execute(
            "SELECT 1 FROM strategies WHERE owner_id=? AND slug=?", (owner_id, candidate)
        ).fetchone():
            candidate = f"{base}-{suffix}"
            suffix += 1
        stamp = now_iso()
        cur = conn.execute(
            "INSERT INTO strategies"
            " (owner_id, name, slug, description, code, manifest, visibility, builtin, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                owner_id,
                name,
                candidate,
                description,
                code,
                json.dumps(manifest, ensure_ascii=False) if manifest is not None else None,
                visibility,
                1 if builtin else 0,
                stamp,
                stamp,
            ),
        )
        strategy_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO strategy_versions (strategy_id, version_no, code, manifest, note, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                strategy_id,
                1,
                code,
                json.dumps(manifest, ensure_ascii=False) if manifest is not None else None,
                "初始版本",
                stamp,
            ),
        )
        return strategy_id


def get_strategy(strategy_id: int) -> Optional[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        row = row_to_dict(
            conn.execute("SELECT * FROM strategies WHERE id=?", (strategy_id,)).fetchone()
        )
    if row and row.get("manifest"):
        try:
            row["manifest"] = json.loads(row["manifest"])
        except (TypeError, ValueError):
            row["manifest"] = None
    return row


def list_strategies(
    owner_id: Optional[int] = None, include_public: bool = True
) -> List[Dict[str, Any]]:
    """列出策略：自己的 + （可选）公开的。"""
    init_schema()
    sql = "SELECT * FROM strategies"
    params: List[Any] = []
    clauses: List[str] = []
    if owner_id is not None:
        if include_public:
            clauses.append("(owner_id=? OR visibility='public')")
        else:
            clauses.append("owner_id=?")
        params.append(owner_id)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY builtin DESC, updated_at DESC, id DESC"
    with connect() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    for row in rows:
        if row.get("manifest"):
            try:
                row["manifest"] = json.loads(row["manifest"])
            except (TypeError, ValueError):
                row["manifest"] = None
    return rows


def update_strategy(
    strategy_id: int,
    owner_id: int,
    code: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    visibility: Optional[str] = None,
    manifest: Optional[Dict[str, Any]] = None,
    note: str = "",
) -> Optional[Dict[str, Any]]:
    """更新策略（保存新代码时自动产生一个版本）。"""
    init_schema()
    with connect() as conn:
        current = conn.execute(
            "SELECT * FROM strategies WHERE id=? AND owner_id=?", (strategy_id, owner_id)
        ).fetchone()
        if current is None:
            return None
        sets: List[str] = []
        params: List[Any] = []
        if code is not None:
            sets.append("code=?")
            params.append(code)
        if name is not None:
            sets.append("name=?")
            params.append(name)
        if description is not None:
            sets.append("description=?")
            params.append(description)
        if visibility is not None:
            sets.append("visibility=?")
            params.append(visibility)
        if manifest is not None:
            sets.append("manifest=?")
            params.append(json.dumps(manifest, ensure_ascii=False))
        sets.append("updated_at=?")
        params.append(now_iso())
        params.extend([strategy_id, owner_id])
        conn.execute(f"UPDATE strategies SET {', '.join(sets)} WHERE id=? AND owner_id=?", params)
        if code is not None:
            row = conn.execute(
                "SELECT COALESCE(MAX(version_no),0) AS v FROM strategy_versions WHERE strategy_id=?",
                (strategy_id,),
            ).fetchone()
            next_no = int(row["v"]) + 1
            conn.execute(
                "INSERT INTO strategy_versions (strategy_id, version_no, code, manifest, note, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (
                    strategy_id,
                    next_no,
                    code,
                    json.dumps(manifest, ensure_ascii=False) if manifest is not None else None,
                    note or f"第 {next_no} 版",
                    now_iso(),
                ),
            )
    return get_strategy(strategy_id)


def delete_strategy(strategy_id: int, owner_id: int) -> bool:
    init_schema()
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM strategies WHERE id=? AND owner_id=?", (strategy_id, owner_id)
        )
        return cur.rowcount > 0


def create_strategy_version(
    strategy_id: int, code: str, manifest: Optional[Dict[str, Any]] = None, note: str = ""
) -> int:
    init_schema()
    with connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no),0) AS v FROM strategy_versions WHERE strategy_id=?",
            (strategy_id,),
        ).fetchone()
        next_no = int(row["v"]) + 1
        cur = conn.execute(
            "INSERT INTO strategy_versions (strategy_id, version_no, code, manifest, note, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                strategy_id,
                next_no,
                code,
                json.dumps(manifest, ensure_ascii=False) if manifest is not None else None,
                note,
                now_iso(),
            ),
        )
        return int(cur.lastrowid)


def list_strategy_versions(strategy_id: int) -> List[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                "SELECT id, strategy_id, version_no, note, created_at, manifest"
                " FROM strategy_versions WHERE strategy_id=? ORDER BY version_no DESC",
                (strategy_id,),
            ).fetchall()
        )
    for row in rows:
        if row.get("manifest"):
            try:
                row["manifest"] = json.loads(row["manifest"])
            except (TypeError, ValueError):
                row["manifest"] = None
    return rows


# ==========================================
# runs
# ==========================================
def create_run(
    kind: str,
    owner_id: Optional[int] = None,
    strategy_id: Optional[int] = None,
    params: Optional[Dict[str, Any]] = None,
) -> int:
    init_schema()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (owner_id, strategy_id, kind, status, params, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                owner_id,
                strategy_id,
                kind,
                "queued",
                json.dumps(params, ensure_ascii=False) if params is not None else None,
                now_iso(),
            ),
        )
        return int(cur.lastrowid)


def update_run(
    run_id: int,
    status: Optional[str] = None,
    result: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
) -> None:
    init_schema()
    sets: List[str] = []
    params: List[Any] = []
    if status is not None:
        sets.append("status=?")
        params.append(status)
    if result is not None:
        sets.append("result=?")
        params.append(json.dumps(result, ensure_ascii=False))
    if error is not None:
        sets.append("error=?")
        params.append(error)
    if status in ("done", "error", "cancelled"):
        sets.append("finished_at=?")
        params.append(now_iso())
    if not sets:
        return
    params.append(run_id)
    with connect() as conn:
        conn.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", params)


def get_run(run_id: int) -> Optional[Dict[str, Any]]:
    init_schema()
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
    if row:
        for key in ("params", "result"):
            if row.get(key):
                try:
                    row[key] = json.loads(row[key])
                except (TypeError, ValueError):
                    row[key] = None
    return row


def list_runs(
    owner_id: Optional[int] = None, kind: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    init_schema()
    sql = "SELECT * FROM runs"
    clauses: List[str] = []
    params: List[Any] = []
    if owner_id is not None:
        clauses.append("owner_id=?")
        params.append(owner_id)
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with connect() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    for row in rows:
        for key in ("params", "result"):
            if row.get(key):
                try:
                    row[key] = json.loads(row[key])
                except (TypeError, ValueError):
                    row[key] = None
    return rows
