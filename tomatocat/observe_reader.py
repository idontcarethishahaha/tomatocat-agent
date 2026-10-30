"""observe.db 只读访问器（快照副本模式）

应用运行期间 sqlite 可能持有写锁，Windows 下直接打开只读连接会报
disk I/O error。这里把 db + wal + shm 复制到临时目录后读取，读完全部
删除，不干扰运行中的 agent。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def _loads_safe(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


@contextmanager
def snapshot(db_path: Path) -> Iterator[sqlite3.Connection | None]:
    db_path = Path(db_path)
    if not db_path.exists():
        yield None
        return

    tmp_dir = Path(tempfile.mkdtemp(prefix="tc_observe_"))
    try:
        dst = tmp_dir / "observe.db"
        for ext in ("", "-wal", "-shm"):
            src = Path(str(db_path) + ext)
            if src.exists():
                shutil.copy2(src, Path(str(dst) + ext))
        conn = sqlite3.connect(str(dst))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


def _truncate(text: str | None, limit: int = 200) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[:limit] + "…"


def _page_clause(page: int, page_size: int) -> tuple[int, int]:
    page = max(1, page)
    page_size = min(max(1, page_size), 200)
    return (page - 1) * page_size, page_size


def fetch_summary(conn: sqlite3.Connection | None) -> dict:
    if conn is None:
        return {
            "turns": 0, "rag_queries": 0, "memory_writes": 0,
            "global_errors": 0, "sessions": 0, "turns_24h": 0,
            "last_turn_ts": "", "total_tokens": 0,
        }
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    last = conn.execute("SELECT ts FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "turns": one("SELECT COUNT(*) FROM turns"),
        "rag_queries": one("SELECT COUNT(*) FROM rag_queries"),
        "memory_writes": one("SELECT COUNT(*) FROM memory_writes"),
        "global_errors": one("SELECT COUNT(*) FROM global_errors"),
        "sessions": one("SELECT COUNT(DISTINCT session_key) FROM turns"),
        "turns_24h": one(
            "SELECT COUNT(*) FROM turns WHERE ts >= datetime('now', 'localtime', '-1 day')"
        ),
        "last_turn_ts": last[0] if last else "",
        "total_tokens": one(
            "SELECT COALESCE(SUM(react_input_sum_tokens), 0) FROM turns"
        ),
    }


def fetch_turns(
    conn: sqlite3.Connection | None,
    q: str = "",
    session: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    if conn is None:
        return [], 0
    where, params = [], []
    if q:
        where.append("(user_msg LIKE ? OR llm_output LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if session:
        where.append("session_key = ?")
        params.append(session)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM turns {clause}", params).fetchone()[0]
    offset, limit = _page_clause(page, page_size)
    rows = conn.execute(
        f"""SELECT id, ts, session_key, user_msg, llm_output, tool_calls,
                   history_messages, prompt_tokens,
                   react_iteration_count, react_input_sum_tokens,
                   react_input_peak_tokens, react_final_input_tokens,
                   react_cache_prompt_tokens, react_cache_hit_tokens,
                   error, turn_id
            FROM turns {clause}
            ORDER BY id DESC LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()
    items = []
    for row in rows:
        d = _row_to_dict(row)
        tool_calls = _loads_safe(d.pop("tool_calls"), []) or []
        d["tool_call_count"] = len(tool_calls)
        d["user_msg_preview"] = _truncate(d.get("user_msg"), 120)
        d["llm_output_preview"] = _truncate(d.get("llm_output"), 160)
        cache_prompt = d.get("react_cache_prompt_tokens") or 0
        cache_hit = d.get("react_cache_hit_tokens") or 0
        d["cache_hit_rate"] = round(cache_hit / cache_prompt * 100, 1) if cache_prompt else None
        items.append(d)
    return items, total


def fetch_turn_detail(conn: sqlite3.Connection | None, turn_id: str) -> dict | None:
    if conn is None:
        return None
    row = conn.execute(
        "SELECT * FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM turns WHERE id = ?", (turn_id,)
        ).fetchone()
    if row is None:
        return None
    d = _row_to_dict(row)
    d["tool_calls"] = _loads_safe(d.get("tool_calls"), []) or []
    for call in d["tool_calls"]:
        if isinstance(call, dict) and not isinstance(call.get("args"), str):
            call["args"] = json.dumps(call.get("args"), ensure_ascii=False, indent=2)
    return d


def fetch_rag_queries(
    conn: sqlite3.Connection | None,
    q: str = "",
    session: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    if conn is None:
        return [], 0
    where, params = [], []
    if q:
        where.append("(query LIKE ? OR orig_query LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if session:
        where.append("session_key = ?")
        params.append(session)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM rag_queries {clause}", params).fetchone()[0]
    offset, limit = _page_clause(page, page_size)
    rows = conn.execute(
        f"""SELECT id, ts, caller, session_key, query, aux_queries,
                   hits_json, injected_count, route_decision, error, turn_id
            FROM rag_queries {clause}
            ORDER BY id DESC LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()
    items = []
    for row in rows:
        d = _row_to_dict(row)
        hits = _loads_safe(d.pop("hits_json"), []) or []
        d["hit_count"] = len(hits)
        d["aux_queries"] = _loads_safe(d.get("aux_queries"), []) or []
        d["hits"] = hits
        items.append(d)
    return items, total


def fetch_memory_writes(
    conn: sqlite3.Connection | None,
    q: str = "",
    session: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    if conn is None:
        return [], 0
    where, params = [], []
    if q:
        where.append("summary LIKE ?")
        params.append(f"%{q}%")
    if session:
        where.append("session_key = ?")
        params.append(session)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM memory_writes {clause}", params).fetchone()[0]
    offset, limit = _page_clause(page, page_size)
    rows = conn.execute(
        f"""SELECT id, ts, session_key, source_ref, action, memory_type,
                   item_id, summary, superseded_ids, error, turn_id
            FROM memory_writes {clause}
            ORDER BY id DESC LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()
    items = []
    for row in rows:
        d = _row_to_dict(row)
        d["superseded_ids"] = _loads_safe(d.get("superseded_ids"), []) or []
        d["summary_preview"] = _truncate(d.get("summary"), 160)
        items.append(d)
    return items, total


def fetch_global_errors(
    conn: sqlite3.Connection | None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    if conn is None:
        return [], 0
    total = conn.execute("SELECT COUNT(*) FROM global_errors").fetchone()[0]
    offset, limit = _page_clause(page, page_size)
    rows = conn.execute(
        """SELECT id, fingerprint, bucket, source, logger_name, error_type,
                  message, traceback_text, level, first_ts, last_ts, count,
                  session_keys, status
           FROM global_errors
           ORDER BY last_ts DESC LIMIT ? OFFSET ?""",
        (limit, offset),
    ).fetchall()
    return [_row_to_dict(row) for row in rows], total
