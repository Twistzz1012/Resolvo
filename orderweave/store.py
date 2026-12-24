from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .clock import iso_utc, now_utc
from .db import connect, transaction
from .schemas import SessionState


class StateConflict(Exception):
    pass


class StoreError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": {"code": self.code, "message": self.message}}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def create_session(
    session_id: str,
    customer_id: str,
    mode: str = "multi",
    db_path: str | Path | None = None,
) -> SessionState:
    now = iso_utc()
    state = SessionState(session_id=session_id, customer_id=customer_id, verified=True, mode=mode)  # type: ignore[arg-type]
    with transaction(db_path) as conn:
        customer = conn.execute("SELECT customer_id FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
        if not customer:
            raise StoreError("CUSTOMER_NOT_FOUND", "客户不存在。")
        conn.execute(
            "INSERT INTO session_state(session_id, customer_id, version, state_json, created_at, updated_at) VALUES(?,?,?,?,?,?)",
            (session_id, customer_id, state.version, state.model_dump_json(), now, now),
        )
    return state


def load_state(session_id: str, db_path: str | Path | None = None) -> SessionState:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT state_json FROM session_state WHERE session_id=?", (session_id,)).fetchone()
        if not row:
            raise StoreError("SESSION_NOT_FOUND", "会话不存在。")
        state = SessionState.model_validate_json(row["state_json"])
        return state
    finally:
        conn.close()


def save_state(
    state: SessionState, expected_version: int | None = None, db_path: str | Path | None = None
) -> SessionState:
    """Optimistic compare-and-swap save. Returns the new state with bumped version."""
    expected = expected_version if expected_version is not None else state.version
    new_state = state.model_copy(deep=True, update={"version": expected + 1})
    now = iso_utc()
    with transaction(db_path) as conn:
        cur = conn.execute(
            "UPDATE session_state SET state_json=?, version=?, updated_at=? WHERE session_id=? AND version=?",
            (new_state.model_dump_json(), new_state.version, now, state.session_id, expected),
        )
        if cur.rowcount != 1:
            raise StateConflict("会话状态已被其他操作更新，请重试。")
    return new_state


def append_message(
    session_id: str,
    role: str,
    content: str,
    meta: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    now = iso_utc()
    with transaction(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO messages(session_id, role, content, meta_json, created_at) VALUES(?,?,?,?,?)",
            (session_id, role, content, _dumps(meta or {}), now),
        )
        mid = cur.lastrowid
    return {"id": mid, "session_id": session_id, "role": role, "content": content, "meta": meta or {}, "created_at": now}


def list_messages(session_id: str, db_path: str | Path | None = None, limit: int = 200) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id ASC LIMIT ?", (session_id, limit)
        ).fetchall()
        return [
            {"id": r["id"], "role": r["role"], "content": r["content"], "meta": _loads(r["meta_json"], {}), "created_at": r["created_at"]}
            for r in rows
        ]
    finally:
        conn.close()


def get_message(message_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = connect(db_path)
    try:
        r = conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if not r:
            return None
        return {"id": r["id"], "session_id": r["session_id"], "role": r["role"], "content": r["content"], "meta": _loads(r["meta_json"], {}), "created_at": r["created_at"]}
    finally:
        conn.close()


def history_for_llm(session_id: str, db_path: str | Path | None = None, limit: int = 24) -> list[dict[str, str]]:
    rows = list_messages(session_id, db_path, limit=1000)
    tidy: list[dict[str, str]] = []
    for r in rows[-limit:]:
        if r["role"] == "user":
            tidy.append({"role": "user", "content": r["content"]})
        elif r["role"] in ("assistant", "human"):
            tidy.append({"role": "assistant", "content": r["content"]})
    return tidy


def append_event(
    session_id: str,
    run_id: str | None,
    event_type: str,
    payload: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> None:
    with transaction(db_path) as conn:
        row = conn.execute("SELECT COALESCE(MAX(seq),0) AS s FROM events WHERE session_id=?", (session_id,)).fetchone()
        seq = int(row["s"]) + 1
        conn.execute(
            "INSERT INTO events(session_id, run_id, seq, type, payload_json, created_at) VALUES(?,?,?,?,?,?)",
            (session_id, run_id, seq, event_type, _dumps(payload or {}), iso_utc()),
        )


def list_events(session_id: str, after_id: int = 0, limit: int = 500, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM events WHERE session_id=? AND id>? ORDER BY id ASC LIMIT ?",
            (session_id, after_id, limit),
        ).fetchall()
        return [
            {"id": r["id"], "seq": r["seq"], "run_id": r["run_id"], "type": r["type"], "payload": _loads(r["payload_json"], {}), "created_at": r["created_at"]}
            for r in rows
        ]
    finally:
        conn.close()


def record_tool_dispatch(
    session_id: str,
    run_id: str | None,
    role: str | None,
    tool_name: str,
    arguments: dict[str, Any],
    db_path: str | Path | None = None,
) -> int:
    with transaction(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO tool_calls(session_id, run_id, role, tool_name, arguments_json, status, created_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, run_id, role, tool_name, _dumps(arguments), "dispatched", iso_utc()),
        )
        return int(cur.lastrowid)


def finish_tool_call(
    call_id: int, result: dict[str, Any] | None, status: str = "ok", db_path: str | Path | None = None
) -> None:
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE tool_calls SET result_json=?, status=?, finished_at=? WHERE id=?",
            (_dumps(result or {}), status, iso_utc(), call_id),
        )


def list_tool_calls(session_id: str, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM tool_calls WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
        return [
            {
                "id": r["id"], "run_id": r["run_id"], "role": r["role"], "tool_name": r["tool_name"],
                "arguments": _loads(r["arguments_json"], {}), "result": _loads(r["result_json"], {}),
                "status": r["status"], "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def _ticket_row(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def list_tickets(status: str | None = None, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        sql = (
            "SELECT t.*, c.name AS customer_name, c.phone AS customer_phone "
            "FROM tickets t JOIN customers c ON c.customer_id=t.customer_id"
        )
        params: list[Any] = []
        if status:
            sql += " WHERE t.status=?"
            params.append(status)
        sql += " ORDER BY CASE t.status WHEN 'open' THEN 0 WHEN 'claimed' THEN 1 ELSE 2 END, "
        sql += " CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, t.created_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_ticket_detail(ticket_id: str, db_path: str | Path | None = None) -> dict[str, Any]:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT t.*, c.name AS customer_name, c.phone AS customer_phone "
            "FROM tickets t JOIN customers c ON c.customer_id=t.customer_id WHERE t.id=?",
            (ticket_id,),
        ).fetchone()
        if not row:
            raise StoreError("TICKET_NOT_FOUND", "工单不存在。")
        ticket = dict(row)
    finally:
        conn.close()
    ticket["messages"] = list_messages(ticket["session_id"], db_path, limit=500)
    return ticket


def get_open_ticket_for_session(session_id: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM tickets WHERE session_id=? AND status IN ('open','claimed') ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def claim_ticket(ticket_id: str, agent_name: str, db_path: str | Path | None = None) -> dict[str, Any]:
    agent_name = (agent_name or "").strip() or "人工坐席"
    with transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise StoreError("TICKET_NOT_FOUND", "工单不存在。")
        if row["status"] == "resolved":
            raise StoreError("TICKET_RESOLVED", "工单已结束，不能再次认领。")
        if row["status"] == "claimed" and row["assigned_to"] != agent_name:
            raise StoreError("TICKET_CLAIMED", f"工单已由 {row['assigned_to']} 认领。")
        conn.execute(
            "UPDATE tickets SET status='claimed', assigned_to=?, updated_at=? WHERE id=?",
            (agent_name, iso_utc(), ticket_id),
        )
        ticket = dict(conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone())
    return ticket


def human_reply(ticket_id: str, agent_name: str, content: str, db_path: str | Path | None = None) -> dict[str, Any]:
    content = (content or "").strip()
    if not content:
        raise StoreError("EMPTY_REPLY", "回复内容不能为空。")
    if len(content) > 2000:
        raise StoreError("REPLY_TOO_LONG", "回复内容不能超过 2000 个字符。")
    agent_name = (agent_name or "").strip() or "人工坐席"
    with transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise StoreError("TICKET_NOT_FOUND", "工单不存在。")
        if row["status"] == "resolved":
            raise StoreError("TICKET_RESOLVED", "工单已结束。")
        if row["status"] == "claimed" and row["assigned_to"] and row["assigned_to"] != agent_name:
            raise StoreError("TICKET_CLAIMED", f"工单已由 {row['assigned_to']} 认领。")
        conn.execute(
            "UPDATE tickets SET status='claimed', assigned_to=?, updated_at=? WHERE id=?",
            (agent_name, iso_utc(), ticket_id),
        )
        meta = {"agent": agent_name, "ticket_id": ticket_id}
        cur = conn.execute(
            "INSERT INTO messages(session_id, role, content, meta_json, created_at) VALUES(?,?,?,?,?)",
            (row["session_id"], "human", content, _dumps(meta), iso_utc()),
        )
        mid = cur.lastrowid
    return {"id": mid, "session_id": row["session_id"], "role": "human", "content": content, "meta": meta, "created_at": iso_utc()}


def resolve_ticket(ticket_id: str, agent_name: str, db_path: str | Path | None = None) -> dict[str, Any]:
    agent_name = (agent_name or "").strip() or "人工坐席"
    with transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise StoreError("TICKET_NOT_FOUND", "工单不存在。")
        if row["status"] == "resolved":
            return dict(row)
        now = iso_utc()
        conn.execute(
            "UPDATE tickets SET status='resolved', assigned_to=COALESCE(assigned_to, ?), resolved_at=?, updated_at=? WHERE id=?",
            (agent_name, now, now, ticket_id),
        )
        sr = conn.execute("SELECT state_json FROM session_state WHERE session_id=?", (row["session_id"],)).fetchone()
        if sr:
            state = SessionState.model_validate_json(sr["state_json"])
            if state.phase == "waiting_human" and state.ticket_id == ticket_id:
                state.phase = "active"
                state.ticket_id = None
                state.last_role = None
                state.last_intent = None
                state.deferred_intents = []
                expected_version = state.version
                state.version += 1
                cur = conn.execute(
                    "UPDATE session_state SET state_json=?, version=?, updated_at=? "
                    "WHERE session_id=? AND version=?",
                    (state.model_dump_json(), state.version, now, row["session_id"], expected_version),
                )
                if cur.rowcount != 1:
                    raise StateConflict("会话状态已被其他操作更新，请重试。")
                conn.execute(
                    "INSERT INTO messages(session_id, role, content, meta_json, created_at) VALUES(?,?,?,?,?)",
                    (
                        row["session_id"], "assistant",
                        "人工坐席已完成本次服务，后续可以继续向智能助手咨询。",
                        _dumps({"kind": "handoff_resolved", "ticket_id": ticket_id, "agent": agent_name}),
                        now,
                    ),
                )
        return dict(conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone())


def get_recent_assistant_messages(session_id: str, limit: int = 5, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    rows = list_messages(session_id, db_path, limit=1000)
    return [m for m in rows if m["role"] == "assistant"][-limit:]
