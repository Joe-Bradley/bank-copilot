import sqlite3
from contextlib import closing, contextmanager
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
        if expires_at <= time():
            raise TicketCloseError(409, "确认已失效，请重新预览")

        updated = db.execute(
            "UPDATE tickets SET status = ? WHERE ticket_id = ? AND status = ?",
            ("已关闭", ticket_id, "已完成"),
        )
        if updated.rowcount != 1:
            raise TicketCloseError(409, "工单状态已变化，请重新查询")
        db.execute(
            "UPDATE ticket_close_confirmations SET result_status = ? WHERE confirmation_id = ?",
            ("已关闭", confirmation_id),
        )
    return {"ticket_id": ticket_id, "status": "已关闭"}


ticket_tool = {
    "type": "function",
    "function": {
        "name": "lookup_ticket",
        "description": "根据工单编号查询处理状态，例如 T-1024。",
        "parameters": {
            "type": "object",
            "properties": {
                "ticket_id": {
                    "type": "string",
                    "description": "工单编号，例如 T-1024。",
                }
            },
            "required": ["ticket_id"],
        },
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
