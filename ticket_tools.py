import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from time import time

TICKET_DB_PATH = Path(__file__).with_name("tickets.sqlite3")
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
                result_status TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_close_audit (
                confirmation_id TEXT PRIMARY KEY NOT NULL
                    REFERENCES ticket_close_confirmations(confirmation_id),
                ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
                previous_status TEXT NOT NULL,
                new_status TEXT NOT NULL,
                closed_at TEXT NOT NULL
            )
        """)
        db.executemany(
            "INSERT OR IGNORE INTO tickets (ticket_id, status) VALUES (?, ?)",
            [(ticket_id, ticket["status"]) for ticket_id, ticket in INITIAL_TICKETS.items()],
        )
        yield db


def lookup_ticket(ticket_id: str) -> dict[str, str]:
    with ticket_transaction() as db:
        row = db.execute(
            "SELECT status FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    if row is None:
        return {"error": "未找到该工单"}
    return {"status": row[0]}


def list_ticket_close_audit(ticket_id: str) -> list[dict[str, str]]:
    with ticket_transaction() as db:
        if db.execute("SELECT 1 FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone() is None:
            raise TicketCloseError(404, "未找到该工单")
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT ticket_id, previous_status, new_status, closed_at
            FROM ticket_close_audit WHERE ticket_id = ? ORDER BY rowid DESC
            """,
            (ticket_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def prepare_ticket_close(ticket_id: str) -> dict[str, str]:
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
            INSERT INTO ticket_close_confirmations (confirmation_id, ticket_id, expires_at)
            VALUES (?, ?, ?)
            """,
            (confirmation_id, ticket_id, time() + CONFIRMATION_TTL_SECONDS),
        )
    return {"confirmation_id": confirmation_id, "ticket_id": ticket_id}


def close_ticket(confirmation_id: str) -> dict[str, str]:
    with ticket_transaction() as db:
        row = db.execute(
            """
            SELECT ticket_id, expires_at, result_status
            FROM ticket_close_confirmations WHERE confirmation_id = ?
            """,
            (confirmation_id,),
        ).fetchone()
        if row is None:
            raise TicketCloseError(409, "确认已失效，请重新预览")

        ticket_id, expires_at, result_status = row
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
                (confirmation_id, ticket_id, previous_status, new_status, closed_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (confirmation_id, ticket_id, previous_status, new_status,
             datetime.fromtimestamp(confirmed_at, tz=UTC).isoformat()),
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
        "description": "查询指定工单的关单记录，包括状态变化和 UTC 关闭时间。记录为空时无法得知历史关闭时间。",
        "parameters": TICKET_TOOL_PARAMETERS,
    },
}

if __name__ == "__main__":
    # 测试票据查找功能
    test_ticket_id = "T-1024"
    ticket_info = lookup_ticket(test_ticket_id)
    if "status" in ticket_info:
        print(f"票据 {test_ticket_id} 的状态是: {ticket_info['status']}")
    else:
        print(f"票据 {test_ticket_id} 不存在。")
