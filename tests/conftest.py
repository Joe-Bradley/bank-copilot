import json

import pytest


@pytest.fixture
def ticket_headers(monkeypatch):
    grants = {
        "u_42": {"token": "a" * 32, "close": ["T-1025", "T-9999"]},
        "u_87": {"token": "b" * 32, "close": ["T-1025"]},
        "reader": {"token": "c" * 32, "read": ["T-1025"]},
        "other_desk": {"token": "d" * 32, "read": ["T-1024"]},
    }
    monkeypatch.setenv("BANK_COPILOT_TICKET_GRANTS", json.dumps(grants))
    return {employee: {"Authorization": f"Bearer {data['token']}"} for employee, data in grants.items()}
