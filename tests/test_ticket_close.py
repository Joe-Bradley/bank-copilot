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
    ticket = {"ticket_id": "T-1025"}

    first = client.post(preview, json=ticket).json()["confirmation_id"]
    second = client.post(preview, json=ticket).json()["confirmation_id"]
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已完成"}

    payload = {"confirmation_id": first}
    expected = {**ticket, "status": "已关闭"}
    assert client.post(confirm, json=payload).json() == expected
    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已关闭"}
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409

    issued_at += ticket_tools.CONFIRMATION_TTL_SECONDS
    assert TestClient(app).post(confirm, json=payload).json() == expected
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409


def test_failed_result_write_rolls_back_ticket_close(tmp_path, monkeypatch):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    confirmation_id = ticket_tools.prepare_ticket_close("T-1025")["confirmation_id"]

    with ticket_tools.ticket_transaction() as db:
        db.execute("""
            CREATE TRIGGER fail_result_write
            BEFORE UPDATE OF result_status ON ticket_close_confirmations
            BEGIN
                SELECT RAISE(ABORT, 'simulated result write failure');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="simulated result write failure"):
        ticket_tools.close_ticket(confirmation_id)

    assert ticket_tools.lookup_ticket("T-1025") == {"status": "已完成"}
    with ticket_tools.ticket_transaction() as db:
        result = db.execute(
            "SELECT result_status FROM ticket_close_confirmations WHERE confirmation_id = ?",
            (confirmation_id,),
        ).fetchone()
        assert result == (None,)
        db.execute("DROP TRIGGER fail_result_write")

    assert ticket_tools.close_ticket(confirmation_id) == {
        "ticket_id": "T-1025",
        "status": "已关闭",
    }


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
