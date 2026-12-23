#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency SQLite persistence for per-article AI companion conversations.

Bound primarily by `normalizedUrl` (same canonical key as bookmarks.py) so chat history
survives archive deletion, un-bookmarking, and article re-translation.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

import config

_INIT_LOCK = threading.Lock()
_DB_INITIALIZED = False


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _db_path() -> pathlib.Path:
    return config.CHAT_DB_PATH


@contextlib.contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    init_db()
    conn = sqlite3.connect(str(_db_path()), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    global _DB_INITIALIZED
    if _DB_INITIALIZED and _db_path().exists():
        return
    with _INIT_LOCK:
        if _DB_INITIALIZED and _db_path().exists():
            return
        config.ensure_runtime_dirs()
        db_file = _db_path()
        conn = sqlite3.connect(str(db_file), timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    article_key TEXT NOT NULL UNIQUE,
                    source_url TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    last_job_dir TEXT NOT NULL DEFAULT '',
                    last_engine TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    engine TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'full',
                    answer_style TEXT NOT NULL DEFAULT 'brief',
                    anchor_json TEXT NOT NULL DEFAULT '{}',
                    article_hash TEXT NOT NULL DEFAULT '',
                    coverage TEXT NOT NULL DEFAULT '',
                    coverage_label TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    error_code TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv_created
                    ON messages(conversation_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_messages_turn
                    ON messages(conversation_id, turn_id);

                CREATE TABLE IF NOT EXISTS chat_runs (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    request_id TEXT NOT NULL UNIQUE,
                    turn_id TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    status TEXT NOT NULL,
                    partial_text TEXT NOT NULL DEFAULT '',
                    assistant_message_id TEXT NOT NULL DEFAULT '',
                    coverage TEXT NOT NULL DEFAULT '',
                    coverage_label TEXT NOT NULL DEFAULT '',
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chat_runs_conv_status
                    ON chat_runs(conversation_id, status, created_at);
                """
            )
            conn.commit()
        finally:
            conn.close()
        try:
            os.chmod(db_file, 0o600)
        except Exception:
            pass
        _DB_INITIALIZED = True


def mark_interrupted_runs() -> int:
    """On backend startup, mark leftover queued/running chat runs as interrupted."""
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE chat_runs
               SET status = 'failed',
                   error_code = 'interrupted',
                   error_message = '服务已重启，上次回答中断，请重试',
                   updated_at = ?
             WHERE status IN ('queued', 'running')
            """,
            (now,),
        )
        conn.execute("COMMIT")
        return cur.rowcount or 0


def _row_to_conversation(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "articleKey": row["article_key"],
        "sourceUrl": row["source_url"],
        "title": row["title"],
        "lastJobDir": row["last_job_dir"],
        "lastEngine": row["last_engine"],
        "revision": int(row["revision"] or 1),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _row_to_message(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        anchor = json.loads(row["anchor_json"] or "{}")
        if not isinstance(anchor, dict):
            anchor = {}
    except Exception:
        anchor = {}
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "turnId": row["turn_id"],
        "role": row["role"],
        "content": row["content"],
        "engine": row["engine"],
        "scope": row["scope"],
        "answerStyle": row["answer_style"],
        "anchor": anchor if anchor else None,
        "articleHash": row["article_hash"],
        "coverage": row["coverage"],
        "coverageLabel": row["coverage_label"],
        "status": row["status"],
        "errorCode": row["error_code"],
        "createdAt": row["created_at"],
    }


def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "requestId": row["request_id"],
        "turnId": row["turn_id"],
        "engine": row["engine"],
        "status": row["status"],
        "partialText": row["partial_text"],
        "assistantMessageId": row["assistant_message_id"],
        "coverage": row["coverage"],
        "coverageLabel": row["coverage_label"],
        "errorCode": row["error_code"],
        "errorMessage": row["error_message"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def get_or_create_conversation(
    article_key: str,
    source_url: str = "",
    title: str = "",
    job_dir: str = "",
) -> Dict[str, Any]:
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM conversations WHERE article_key = ?",
            (article_key,),
        ).fetchone()
        if row:
            next_url = source_url or row["source_url"]
            next_title = title or row["title"]
            next_dir = job_dir or row["last_job_dir"]
            if (
                next_url != row["source_url"]
                or next_title != row["title"]
                or next_dir != row["last_job_dir"]
            ):
                conn.execute(
                    """
                    UPDATE conversations
                       SET source_url = ?, title = ?, last_job_dir = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (next_url, next_title, next_dir, now, row["id"]),
                )
                row = conn.execute(
                    "SELECT * FROM conversations WHERE id = ?", (row["id"],)
                ).fetchone()
            conn.execute("COMMIT")
            return _row_to_conversation(row)

        conv_id = _new_id("conv")
        conn.execute(
            """
            INSERT INTO conversations
                (id, article_key, source_url, title, last_job_dir, last_engine, revision, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, '', 1, ?, ?)
            """,
            (conv_id, article_key, source_url, title, job_dir, now, now),
        )
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        conn.execute("COMMIT")
        return _row_to_conversation(row)


def get_conversation(conv_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        return _row_to_conversation(row) if row else None


def list_messages(
    conv_id: str,
    limit: int = 30,
    before_id: Optional[str] = None,
) -> Dict[str, Any]:
    lim = max(1, min(100, int(limit or 30)))
    with _connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM messages WHERE conversation_id = ?",
            (conv_id,),
        ).fetchone()["c"]

        if before_id:
            ref = conn.execute(
                "SELECT rowid FROM messages WHERE conversation_id = ? AND id = ?",
                (conv_id, before_id),
            ).fetchone()
            if ref:
                rows = conn.execute(
                    """
                    SELECT * FROM messages
                     WHERE conversation_id = ? AND rowid < ?
                     ORDER BY rowid DESC
                     LIMIT ?
                    """,
                    (conv_id, ref["rowid"], lim + 1),
                ).fetchall()
            else:
                rows = []
        else:
            rows = conn.execute(
                """
                SELECT * FROM messages
                 WHERE conversation_id = ?
                 ORDER BY rowid DESC
                 LIMIT ?
                """,
                (conv_id, lim + 1),
            ).fetchall()

        has_more = len(rows) > lim
        rows = rows[:lim]
        rows.reverse()
        return {
            "messages": [_row_to_message(r) for r in rows],
            "hasMore": has_more,
            "totalCount": int(total or 0),
        }


def get_recent_completed_history(
    conv_id: str,
    max_turns: int = 6,
    max_chars: int = 3400,
    exclude_turn_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return recent completed Q&A messages in chronological order for prompt injection."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM messages
             WHERE conversation_id = ?
               AND status = 'completed'
             ORDER BY rowid DESC
             LIMIT ?
            """,
            (conv_id, max_turns * 3),
        ).fetchall()

    # Keep only turns that have a completed assistant reply (plus their user question)
    msgs = [_row_to_message(r) for r in rows]
    completed_turns = {
        m["turnId"]
        for m in msgs
        if m["role"] == "assistant"
        and m["status"] == "completed"
        and m["content"].strip()
        and m["turnId"] != exclude_turn_id
    }
    filtered = [m for m in msgs if m["turnId"] in completed_turns]
    filtered.reverse()

    # Trim from oldest if exceeding turn/char budget
    by_turn: List[Tuple[str, List[Dict[str, Any]]]] = []
    seen_t: Dict[str, List[Dict[str, Any]]] = {}
    for m in filtered:
        tid = m["turnId"]
        if tid not in seen_t:
            seen_t[tid] = []
            by_turn.append((tid, seen_t[tid]))
        seen_t[tid].append(m)

    by_turn = by_turn[-max_turns:]
    selected: List[Dict[str, Any]] = []
    used = 0
    for _, t_msgs in reversed(by_turn):
        turn_len = sum(len(x["content"]) for x in t_msgs)
        if selected and used + turn_len > max_chars:
            break
        selected = t_msgs + selected
        used += turn_len
    return selected


def get_active_run_for_conversation(conv_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM chat_runs
             WHERE conversation_id = ? AND status IN ('queued', 'running')
             ORDER BY rowid DESC
             LIMIT 1
            """,
            (conv_id,),
        ).fetchone()
        return _row_to_run(row) if row else None


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM chat_runs WHERE id = ?", (run_id,)
        ).fetchone()
        return _row_to_run(row) if row else None


def get_run_by_request_id(request_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM chat_runs WHERE request_id = ?", (request_id,)
        ).fetchone()
        return _row_to_run(row) if row else None


def get_message(msg_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
        return _row_to_message(row) if row else None


def create_turn_and_run(
    conversation_id: str,
    request_id: str,
    engine: str,
    question: str,
    scope: str = "full",
    answer_style: str = "brief",
    anchor: Optional[Dict[str, Any]] = None,
    article_hash: str = "",
    coverage: str = "",
    coverage_label: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
    """Atomically create user message + queued chat_run (idempotent on request_id).

    Returns (user_message, run, reused_existing).
    """
    now = now_iso()
    anchor_str = json.dumps(anchor or {}, ensure_ascii=False)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing_run = conn.execute(
            "SELECT * FROM chat_runs WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        if existing_run:
            u_row = conn.execute(
                """
                SELECT * FROM messages
                 WHERE conversation_id = ? AND turn_id = ? AND role = 'user'
                 ORDER BY rowid DESC LIMIT 1
                """,
                (existing_run["conversation_id"], existing_run["turn_id"]),
            ).fetchone()
            conn.execute("COMMIT")
            return (_row_to_message(u_row) if u_row else {}, _row_to_run(existing_run), True)

        # Prevent concurrent runs on the same article conversation
        active = conn.execute(
            """
            SELECT id FROM chat_runs
             WHERE conversation_id = ? AND status IN ('queued', 'running')
             LIMIT 1
            """,
            (conversation_id,),
        ).fetchone()
        if active:
            conn.execute("ROLLBACK")
            raise RuntimeError("当前文章已有正在回答的问题，请稍候或先停止当前回答")

        turn_id = _new_id("turn")
        user_msg_id = _new_id("msg")
        run_id = _new_id("run")

        conn.execute(
            """
            INSERT INTO messages
                (id, conversation_id, turn_id, role, content, engine, scope, answer_style,
                 anchor_json, article_hash, coverage, coverage_label, status, error_code, created_at)
            VALUES (?, ?, ?, 'user', ?, ?, ?, ?, ?, ?, ?, ?, 'completed', '', ?)
            """,
            (
                user_msg_id,
                conversation_id,
                turn_id,
                question,
                engine,
                scope,
                answer_style,
                anchor_str,
                article_hash,
                coverage,
                coverage_label,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO chat_runs
                (id, conversation_id, request_id, turn_id, engine, status, partial_text,
                 assistant_message_id, coverage, coverage_label, error_code, error_message, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'queued', '', '', ?, ?, '', '', ?, ?)
            """,
            (
                run_id,
                conversation_id,
                request_id,
                turn_id,
                engine,
                coverage,
                coverage_label,
                now,
                now,
            ),
        )
        conn.execute(
            """
            UPDATE conversations
               SET last_engine = ?, revision = revision + 1, updated_at = ?
             WHERE id = ?
            """,
            (engine, now, conversation_id),
        )
        u_row = conn.execute("SELECT * FROM messages WHERE id = ?", (user_msg_id,)).fetchone()
        r_row = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_message(u_row), _row_to_run(r_row), False


def update_run_status(
    run_id: str,
    status: Optional[str] = None,
    partial_text: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return None
        if row["status"] in ("completed", "failed", "cancelled"):
            conn.execute("COMMIT")
            return _row_to_run(row)
        next_status = status or row["status"]
        next_partial = row["partial_text"] if partial_text is None else partial_text
        conn.execute(
            """
            UPDATE chat_runs
               SET status = ?, partial_text = ?, updated_at = ?
             WHERE id = ?
            """,
            (next_status, next_partial, now, run_id),
        )
        updated = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_run(updated)


def finalize_run_completed(
    run_id: str,
    content: str,
    scope: str = "full",
    answer_style: str = "brief",
    anchor: Optional[Dict[str, Any]] = None,
    article_hash: str = "",
    coverage: str = "",
    coverage_label: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Atomically save assistant message and mark run completed (no-op if already terminal)."""
    now = now_iso()
    anchor_str = json.dumps(anchor or {}, ensure_ascii=False)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return None, None
        if row["status"] in ("completed", "failed", "cancelled"):
            msg_row = (
                conn.execute("SELECT * FROM messages WHERE id = ?", (row["assistant_message_id"],)).fetchone()
                if row["assistant_message_id"]
                else None
            )
            conn.execute("COMMIT")
            return _row_to_run(row), (_row_to_message(msg_row) if msg_row else None)

        msg_id = _new_id("msg")
        conn.execute(
            """
            INSERT INTO messages
                (id, conversation_id, turn_id, role, content, engine, scope, answer_style,
                 anchor_json, article_hash, coverage, coverage_label, status, error_code, created_at)
            VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?, ?, ?, 'completed', '', ?)
            """,
            (
                msg_id,
                row["conversation_id"],
                row["turn_id"],
                content,
                row["engine"],
                scope,
                answer_style,
                anchor_str,
                article_hash,
                coverage or row["coverage"],
                coverage_label or row["coverage_label"],
                now,
            ),
        )
        conn.execute(
            """
            UPDATE chat_runs
               SET status = 'completed',
                   partial_text = ?,
                   assistant_message_id = ?,
                   error_code = '',
                   error_message = '',
                   updated_at = ?
             WHERE id = ?
            """,
            (content, msg_id, now, run_id),
        )
        conn.execute(
            "UPDATE conversations SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, row["conversation_id"]),
        )
        r_row = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        m_row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_run(r_row), _row_to_message(m_row)


def finalize_run_terminal_error(
    run_id: str,
    status: str,
    error_code: str,
    error_message: str,
    partial_text: str = "",
) -> Optional[Dict[str, Any]]:
    """Mark a run failed or cancelled (keeps user message only on cancel/failure? Removes orphan user msg on fail if clean)."""
    if status not in ("failed", "cancelled"):
        status = "failed"
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return None
        if row["status"] in ("completed", "failed", "cancelled"):
            conn.execute("COMMIT")
            return _row_to_run(row)

        # Mark the turn's user message status so failed/cancelled turns don't pollute context or look answered
        conn.execute(
            """
            UPDATE messages
               SET status = ?, error_code = ?
             WHERE conversation_id = ? AND turn_id = ? AND role = 'user'
            """,
            (status, error_code, row["conversation_id"], row["turn_id"]),
        )
        conn.execute(
            """
            UPDATE chat_runs
               SET status = ?,
                   partial_text = ?,
                   error_code = ?,
                   error_message = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (status, partial_text or row["partial_text"], error_code, error_message, now, run_id),
        )
        conn.execute(
            "UPDATE conversations SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, row["conversation_id"]),
        )
        updated = conn.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_run(updated)


def clear_conversation(conv_id: str) -> Dict[str, Any]:
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            raise KeyError(f"对话不存在: {conv_id}")
        cur = conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
        conn.execute("DELETE FROM chat_runs WHERE conversation_id = ? AND status NOT IN ('queued', 'running')", (conv_id,))
        conn.execute(
            "UPDATE conversations SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, conv_id),
        )
        conn.execute("COMMIT")
        return {"cleared": True, "conversationId": conv_id, "deletedMessages": cur.rowcount or 0}


def delete_turn(conv_id: str, turn_id: str) -> Dict[str, Any]:
    now = now_iso()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM messages WHERE conversation_id = ? AND turn_id = ?",
            (conv_id, turn_id),
        )
        conn.execute(
            "UPDATE conversations SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, conv_id),
        )
        conn.execute("COMMIT")
        return {"deleted": (cur.rowcount or 0) > 0, "deletedMessages": cur.rowcount or 0}
