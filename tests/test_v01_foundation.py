import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from support_agent.api.app import create_app
from support_agent.core.config import Settings
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


@pytest.fixture
def sqlite_store(tmp_path: Path) -> SupportStore:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "test_support.db",
    )
    store = SupportStore(cfg)
    store.init_schema()
    seed_demo_data(store)
    return store


def test_seed_and_queries(sqlite_store: SupportStore) -> None:
    tenants = sqlite_store.list_tenants()
    assert len(tenants) == 4
    acme = sqlite_store.get_tenant("tnt_acme")
    assert acme is not None
    assert acme.plan == "Pro"
    assert acme.daily_used == acme.daily_quota

    logs = sqlite_store.query_api_logs("tnt_acme", request_id="req_20261216_acme01")
    assert len(logs) == 1
    assert logs[0].error_code == "ERR_QUOTA_429"


def test_audit_events_are_append_only(sqlite_store: SupportStore) -> None:
    evt = sqlite_store.append_audit_event(
        session_id="sess_01",
        event_type="route_decision",
        payload={"intent": "troubleshoot"},
        tenant_id="tnt_acme",
    )
    events = sqlite_store.list_audit_events("sess_01")
    assert len(events) == 1
    assert events[0].event_id == evt.event_id

    with pytest.raises(sqlite3.IntegrityError):
        with sqlite_store._conn() as conn:
            conn.execute(
                "UPDATE audit_events SET event_type = 'tampered' WHERE event_id = ?",
                (evt.event_id,),
            )

    with pytest.raises(sqlite3.IntegrityError):
        with sqlite_store._conn() as conn:
            conn.execute("DELETE FROM audit_events WHERE event_id = ?", (evt.event_id,))


def test_docs_corpus_exists() -> None:
    docs_dir = Path("data/docs")
    expected = {
        "error_codes.md",
        "api_reference.md",
        "plans_and_sla.md",
        "troubleshooting_sop.md",
    }
    found = {p.name for p in docs_dir.glob("*.md")}
    assert expected.issubset(found)


def test_api_health_and_read_endpoints(tmp_path: Path) -> None:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "api_test.db",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/healthz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["backend"] == "sqlite"

        tenants_resp = client.get("/api/tenants")
        assert tenants_resp.status_code == 200
        assert len(tenants_resp.json()["items"]) == 4

        tickets_resp = client.get("/api/tickets")
        assert tickets_resp.status_code == 200
        assert len(tickets_resp.json()["items"]) == 1
