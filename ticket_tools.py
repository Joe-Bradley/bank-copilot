import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from time import time

from ticket_auth import TicketOperator

TICKET_DB_PATH = Path(os.getenv("BANK_COPILOT_TICKET_DB_PATH", str(Path(__file__).with_name("tickets.sqlite3"))))
CONFIRMATION_TTL_SECONDS = 300

INITIAL_TICKETS = {
    "T-1024": {"status": "处理中"},
    "T-1025": {"status": "已完成"},
}

class TicketCloseError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@contextmanager
def ticket_transaction():
    with closing(sqlite3.connect(TICKET_DB_PATH)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                ticket_id TEXT PRIMARY KEY,
                status TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_close_confirmations (
                confirmation_id TEXT PRIMARY KEY,
                ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
                expires_at REAL NOT NULL,
                result_status TEXT,
                operator_id TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_close_audit (
                confirmation_id TEXT PRIMARY KEY NOT NULL
                    REFERENCES ticket_close_confirmations(confirmation_id),
                ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
                previous_status TEXT NOT NULL,
                new_status TEXT NOT NULL,
                closed_at TEXT NOT NULL,
                operator_id TEXT
            )
        """)
        for table in ("ticket_close_confirmations", "ticket_close_audit"):
            columns = db.execute(f"PRAGMA table_info({table})")
            if all(column[1] != "operator_id" for column in columns):
                db.execute(f"ALTER TABLE {table} ADD COLUMN operator_id TEXT")
        db.executemany(
            "INSERT OR IGNORE INTO tickets (ticket_id, status) VALUES (?, ?)",
            [(ticket_id, ticket["status"]) for ticket_id, ticket in INITIAL_TICKETS.items()],
        )
        yield db


def require_ticket_read(ticket_id: str, operator: TicketOperator) -> None:
    if not operator.can_read(ticket_id):
        raise TicketCloseError(403, "没有权限查看该工单")


def lookup_ticket(ticket_id: str, operator: TicketOperator) -> dict[str, str]:
    require_ticket_read(ticket_id, operator)
    with ticket_transaction() as db:
        row = db.execute(
            "SELECT status FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    if row is None:
        return {"error": "未找到该工单"}
    return {"status": row[0]}


def list_ticket_close_audit(ticket_id: str, operator: TicketOperator) -> list[dict[str, str | None]]:
    require_ticket_read(ticket_id, operator)
    with ticket_transaction() as db:
        if db.execute("SELECT 1 FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone() is None:
            raise TicketCloseError(404, "未找到该工单")
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT ticket_id, previous_status, new_status, closed_at, operator_id
            FROM ticket_close_audit WHERE ticket_id = ? ORDER BY rowid DESC
            """,
            (ticket_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def prepare_ticket_close(ticket_id: str, operator: TicketOperator) -> dict[str, str]:
    if ticket_id not in operator.close:
        raise TicketCloseError(403, "没有权限关闭该工单")
    with ticket_transaction() as db:
        row = db.execute(
            "SELECT status FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
        if row is None:
            raise TicketCloseError(404, "未找到该工单")
        if row[0] != "已完成":
            raise TicketCloseError(409, "只有已完成的工单可以关闭")

        confirmation_id = token_urlsafe(24)
        db.execute(
            """
            INSERT INTO ticket_close_confirmations (confirmation_id, ticket_id, expires_at, operator_id)
            VALUES (?, ?, ?, ?)
            """,
            (confirmation_id, ticket_id, time() + CONFIRMATION_TTL_SECONDS, operator.employee_id),
        )
    return {"confirmation_id": confirmation_id, "ticket_id": ticket_id}


def close_ticket(confirmation_id: str, operator: TicketOperator) -> dict[str, str]:
    with ticket_transaction() as db:
        row = db.execute(
            """
            SELECT ticket_id, expires_at, result_status, operator_id
            FROM ticket_close_confirmations WHERE confirmation_id = ?
            """,
            (confirmation_id,),
        ).fetchone()
        if row is None or row[3] is None:
            raise TicketCloseError(409, "确认已失效，请重新预览")

        ticket_id, expires_at, result_status, preview_operator_id = row
        if preview_operator_id != operator.employee_id or ticket_id not in operator.close:
            raise TicketCloseError(403, "没有权限使用该关单凭证")
        if result_status is not None:
            return {"ticket_id": ticket_id, "status": result_status}
        confirmed_at = time()
        if expires_at <= confirmed_at:
            raise TicketCloseError(409, "确认已失效，请重新预览")

        previous_status, new_status = "已完成", "已关闭"
        updated = db.execute(
            "UPDATE tickets SET status = ? WHERE ticket_id = ? AND status = ?",
            (new_status, ticket_id, previous_status),
        )
        if updated.rowcount != 1:
            raise TicketCloseError(409, "工单状态已变化，请重新查询")
        db.execute(
            "UPDATE ticket_close_confirmations SET result_status = ? WHERE confirmation_id = ?",
            (new_status, confirmation_id),
        )
        db.execute(
            """
            INSERT INTO ticket_close_audit
                (confirmation_id, ticket_id, previous_status, new_status, closed_at, operator_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (confirmation_id, ticket_id, previous_status, new_status,
             datetime.fromtimestamp(confirmed_at, tz=UTC).isoformat(), operator.employee_id),
        )
    return {"ticket_id": ticket_id, "status": new_status}


TICKET_TOOL_PARAMETERS = {
    "type": "object",
    "properties": {
        "ticket_id": {"type": "string", "description": "工单编号，例如 T-1024。"},
    },
    "required": ["ticket_id"],
}

ticket_tool = {
    "type": "function",
    "function": {
        "name": "lookup_ticket",
        "description": "根据工单编号查询处理状态，例如 T-1024。",
        "parameters": TICKET_TOOL_PARAMETERS,
    },
}

ticket_close_audit_tool = {
    "type": "function",
    "function": {
        "name": "list_ticket_close_audit",
        "description": "查询工单的状态变化、UTC 关闭时间和操作者员工 ID。空记录没有关闭时间，空员工 ID 表示旧记录未登记操作者。",
        "parameters": TICKET_TOOL_PARAMETERS,
    },
}
