import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

import ticket_tools
from main import app
from ticket_auth import TicketOperator


OPERATOR = TicketOperator(employee_id="u_42", close={"T-1025", "T-9999"})


def test_close_confirmation_can_be_replayed_after_expiry(tmp_path, monkeypatch, ticket_headers):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    issued_at = 1000
    monkeypatch.setattr(ticket_tools, "time", lambda: issued_at)
    client = TestClient(app, headers=ticket_headers["u_42"])
    preview = "/tickets/close/preview"
    confirm = "/tickets/close/confirm"
    audit = "/tickets/T-1025/close-audit"
    ticket = {"ticket_id": "T-1025"}

    first = client.post(preview, json=ticket).json()["confirmation_id"]
    second = client.post(preview, json=ticket).json()["confirmation_id"]
    assert ticket_tools.lookup_ticket("T-1025", OPERATOR) == {"status": "已完成"}
    assert client.get(audit).json() == []
    assert client.get("/tickets/T-9999/close-audit").status_code == 404

    payload = {"confirmation_id": first}
    expected = {**ticket, "status": "已关闭"}
    assert client.post(confirm, json=payload).json() == expected
    assert ticket_tools.lookup_ticket("T-1025", OPERATOR) == {"status": "已关闭"}
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409

    issued_at += ticket_tools.CONFIRMATION_TTL_SECONDS
    assert TestClient(app, headers=ticket_headers["u_42"]).post(confirm, json=payload).json() == expected
    assert client.post(confirm, json={"confirmation_id": second}).status_code == 409
    assert client.get(audit).json() == [{
        **ticket,
        "previous_status": "已完成",
        "new_status": "已关闭",
        "closed_at": "1970-01-01T00:16:40+00:00",
        "operator_id": "u_42",
    }]


@pytest.mark.parametrize("failed_write", [
    "UPDATE OF result_status ON ticket_close_confirmations",
    "INSERT ON ticket_close_audit",
], ids=["confirmation-result", "audit"])
def test_failed_write_rolls_back_ticket_close(tmp_path, monkeypatch, failed_write):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    confirmation_id = ticket_tools.prepare_ticket_close("T-1025", OPERATOR)["confirmation_id"]

    with ticket_tools.ticket_transaction() as db:
        db.execute(f"""
            CREATE TRIGGER fail_write
            BEFORE {failed_write}
            BEGIN
                SELECT RAISE(ABORT, 'simulated write failure');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="simulated write failure"):
        ticket_tools.close_ticket(confirmation_id, OPERATOR)

    assert ticket_tools.lookup_ticket("T-1025", OPERATOR) == {"status": "已完成"}
    assert ticket_tools.list_ticket_close_audit("T-1025", OPERATOR) == []
    with ticket_tools.ticket_transaction() as db:
        result = db.execute(
            "SELECT result_status FROM ticket_close_confirmations WHERE confirmation_id = ?",
            (confirmation_id,),
        ).fetchone()
        assert result == (None,)
        db.execute("DROP TRIGGER fail_write")

    assert ticket_tools.close_ticket(confirmation_id, OPERATOR) == {
        "ticket_id": "T-1025",
        "status": "已关闭",
    }
    assert len(ticket_tools.list_ticket_close_audit("T-1025", OPERATOR)) == 1


def test_expired_confirmation_cannot_close_ticket_for_first_time(tmp_path, monkeypatch, ticket_headers):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    now = 1000
    monkeypatch.setattr(ticket_tools, "time", lambda: now)
    confirmation_id = ticket_tools.prepare_ticket_close("T-1025", OPERATOR)["confirmation_id"]

    now += ticket_tools.CONFIRMATION_TTL_SECONDS
    response = TestClient(app, headers=ticket_headers["u_42"]).post(
        "/tickets/close/confirm", json={"confirmation_id": confirmation_id}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "确认已失效，请重新预览"}
    assert ticket_tools.lookup_ticket("T-1025", OPERATOR) == {"status": "已完成"}


@pytest.mark.parametrize("same_confirmation", [True, False], ids=["same", "distinct"])
def test_concurrent_ticket_close(tmp_path, monkeypatch, same_confirmation):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    first = ticket_tools.prepare_ticket_close("T-1025", OPERATOR)["confirmation_id"]
    second = first if same_confirmation else ticket_tools.prepare_ticket_close(
        "T-1025", OPERATOR
    )["confirmation_id"]
    barrier = Barrier(2)

    def confirm(confirmation_id):
        barrier.wait(timeout=5)
        try:
            result = ticket_tools.close_ticket(confirmation_id, OPERATOR)
        except ticket_tools.TicketCloseError as exc:
            return exc.status_code
        assert result == {"ticket_id": "T-1025", "status": "已关闭"}
        return 200

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = sorted(executor.map(confirm, (first, second)))

    assert statuses == ([200, 200] if same_confirmation else [200, 409])
    assert ticket_tools.lookup_ticket("T-1025", OPERATOR) == {"status": "已关闭"}
    assert len(ticket_tools.list_ticket_close_audit("T-1025", OPERATOR)) == 1


def test_operator_owns_confirmation_and_audit(tmp_path, monkeypatch, ticket_headers):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    client = TestClient(app)
    preview = "/tickets/close/preview"
    confirm = "/tickets/close/confirm"
    audit = "/tickets/T-1025/close-audit"
    ticket = {"ticket_id": "T-1025", "operator_id": "forged"}
    owner = ticket_headers["u_42"]
    colleague = ticket_headers["u_87"]
    reader = ticket_headers["reader"]

    assert client.post(preview, json=ticket).status_code == 401
    invalid = client.get(audit, headers={"Authorization": "Bearer " + "x" * 32})
    assert invalid.status_code == 401
    assert invalid.headers["WWW-Authenticate"] == "Bearer"
    assert client.post(preview, json=ticket, headers=reader).status_code == 403
    assert client.get(audit, headers=ticket_headers["other_desk"]).status_code == 403
    assert client.get(audit, headers=reader).json() == []
    issue = client.post(preview, json=ticket, headers=owner)
    assert issue.status_code == 200
    payload = {"confirmation_id": issue.json()["confirmation_id"], "operator_id": "forged"}
    assert client.post(confirm, json=payload).status_code == 401
    assert client.post(confirm, json=payload, headers=colleague).status_code == 403
    assert client.post(confirm, json=payload, headers=reader).status_code == 403
    assert client.get(audit, headers=reader).json() == []

    assert client.post(confirm, json=payload, headers=owner).status_code == 200
    assert client.post(confirm, json=payload, headers=colleague).status_code == 403
    records = client.get(audit, headers=reader).json()
    assert [record["operator_id"] for record in records] == ["u_42"]


def test_migrates_previous_audit_without_assigning_an_operator(tmp_path, monkeypatch, ticket_headers):
    db_path = tmp_path / "tickets.sqlite3"
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", db_path)
    with ticket_tools.ticket_transaction() as db:
        db.execute("ALTER TABLE ticket_close_confirmations DROP COLUMN operator_id")
        db.execute("ALTER TABLE ticket_close_audit DROP COLUMN operator_id")
        db.execute("UPDATE tickets SET status = '已关闭' WHERE ticket_id = 'T-1024'")
        db.execute("""
            INSERT INTO ticket_close_confirmations VALUES
                ('old-confirmation', 'T-1024', 9999999999, '已关闭')
        """)
        db.execute("""
            INSERT INTO ticket_close_audit VALUES
                ('old-confirmation', 'T-1024', '已完成', '已关闭', '2026-12-13T07:00:00+00:00')
        """)

    client = TestClient(app)
    audit = client.get("/tickets/T-1024/close-audit", headers=ticket_headers["other_desk"])
    assert audit.json() == [{
        "ticket_id": "T-1024", "previous_status": "已完成", "new_status": "已关闭",
        "closed_at": "2026-12-13T07:00:00+00:00", "operator_id": None,
    }]
    response = client.post("/tickets/close/confirm", headers=ticket_headers["u_42"], json={
        "confirmation_id": "old-confirmation",
    })
    assert response.status_code == 409
