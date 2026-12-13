import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

import ticket_tools
from main import app


def test_close_confirmation_can_be_replayed_after_expiry(tmp_path, monkeypatch):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    issued_at = 1000
    monkeypatch.setattr(ticket_tools, "time", lambda: issued_at)
    client = TestClient(app)
    preview = "/tickets/close/preview"
    confirm = "/tickets/close/confirm"
    audit = "/tickets/T-1025/close-audit"
    ticket = {"ticket_id": "T-1025"}

    first = client.post(preview, json=ticket).json()["confirmation_id"]
    second = client.post(preview, json=ticket).json()["confirmation_id"]
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已完成"}
    assert client.get(audit).json() == []
    assert client.get("/tickets/T-9999/close-audit").status_code == 404

    payload = {"confirmation_id": first}
    expected = {**ticket, "status": "已关闭"}
    assert client.post(confirm, json=payload).json() == expected
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已关闭"}
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409

    issued_at += ticket_tools.CONFIRMATION_TTL_SECONDS
    assert TestClient(app).post(confirm, json=payload).json() == expected
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409
    assert client.get(audit).json() == [{
        **ticket,
        "previous_status": "已完成",
        "new_status": "已关闭",
        "closed_at": "1970-01-01T00:16:40+00:00",
    }]


@pytest.mark.parametrize("failed_write", [
    "UPDATE OF result_status ON ticket_close_confirmations",
    "INSERT ON ticket_close_audit",
], ids=["confirmation-result", "audit"])
def test_failed_write_rolls_back_ticket_close(tmp_path, monkeypatch, failed_write):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    confirmation_id = ticket_tools.prepare_ticket_close("T-1025")["confirmation_id"]

    with ticket_tools.ticket_transaction() as db:
        db.execute(f"""
            CREATE TRIGGER fail_write
            BEFORE {failed_write}
            BEGIN
                SELECT RAISE(ABORT, 'simulated write failure');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="simulated write failure"):
        ticket_tools.close_ticket(confirmation_id)

    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已完成"}
    assert ticket_tools.list_ticket_close_audit("T-1025") == []
    with ticket_tools.ticket_transaction() as db:
        result = db.execute(
            "SELECT result_status FROM ticket_close_confirmations WHERE confirmation_id = ?",
            (confirmation_id,),
        ).fetchone()
        assert result == (None,)
        db.execute("DROP TRIGGER fail_write")

    assert ticket_tools.close_ticket(confirmation_id) == {
        "ticket_id": "T-1025",
        "status": "已关闭",
    }
    assert len(ticket_tools.list_ticket_close_audit("T-1025")) == 1


def test_expired_confirmation_cannot_close_ticket_for_first_time(tmp_path, monkeypatch):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    now = 1000
    monkeypatch.setattr(ticket_tools, "time", lambda: now)
    confirmation_id = ticket_tools.prepare_ticket_close("T-1025")["confirmation_id"]

    now += ticket_tools.CONFIRMATION_TTL_SECONDS
    response = TestClient(app).post(
        "/tickets/close/confirm", json={"confirmation_id": confirmation_id}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "确认已失效，请重新预览"}
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已完成"}


@pytest.mark.parametrize("same_confirmation", [True, False], ids=["same", "distinct"])
def test_concurrent_ticket_close(tmp_path, monkeypatch, same_confirmation):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    first = ticket_tools.prepare_ticket_close("T-1025")["confirmation_id"]
    second = first if same_confirmation else ticket_tools.prepare_ticket_close(
        "T-1025"
    )["confirmation_id"]
    barrier = Barrier(2)

    def confirm(confirmation_id):
        barrier.wait(timeout=5)
        try:
            result = ticket_tools.close_ticket(confirmation_id)
        except ticket_tools.TicketCloseError as exc:
            return exc.status_code
        assert result == {"ticket_id": "T-1025", "status": "已关闭"}
        return 200

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = sorted(executor.map(confirm, (first, second)))

    assert statuses == ([200, 200] if same_confirmation else [200, 409])
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已关闭"}
    assert len(ticket_tools.list_ticket_close_audit("T-1025")) == 1
