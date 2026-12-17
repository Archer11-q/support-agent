import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from support_agent.api.app import create_app
from support_agent.core.config import Settings
from support_agent.mcp_server.tools import SupportToolbox
from support_agent.rag.retriever import HybridRetriever
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


def test_pending_approval_deduplication_and_db_unique_constraint(tmp_path: Path) -> None:
    cfg = Settings(storage_backend="sqlite", sqlite_path=tmp_path / "dedup.db")
    store = SupportStore(cfg)
    store.init_schema()
    seed_demo_data(store)
    toolbox = SupportToolbox(store=store, retriever=HybridRetriever(settings=cfg))

    r1 = toolbox.reset_webhook_secret("tnt_nova", "首次提交", session_id="s1")
    r2 = toolbox.reset_webhook_secret("tnt_nova", "重复提交", session_id="s2")

    assert r1["submitted"] is True
    assert r2["submitted"] is True
    assert r2.get("deduplicated") is True
    assert r1["approval"]["approval_id"] == r2["approval"]["approval_id"]
    assert len(store.list_approvals(status="pending")) == 1

    # 数据库局部唯一索引应拦截绕过工具层的并发重复写入
    with pytest.raises(sqlite3.IntegrityError):
        store.create_approval(
            session_id="s3",
            tenant_id="tnt_nova",
            action_type="reset_webhook_secret",
            payload={"current_secret_version": 4, "next_secret_version": 5},
            reason="bypass",
        )


def test_optimistic_lock_rejects_stale_webhook_and_quota_approval(tmp_path: Path) -> None:
    cfg = Settings(storage_backend="sqlite", sqlite_path=tmp_path / "optlock.db")
    app = create_app(cfg)
    with TestClient(app) as client:
        store: SupportStore = app.state.store

        # 构造一条快照为 v4 的审批单，但租户底层版本已被外部更新为 v5
        apr = store.create_approval(
            session_id="s_lock",
            tenant_id="tnt_nova",
            action_type="reset_webhook_secret",
            payload={"current_secret_version": 4, "next_secret_version": 5},
            reason="测试版本冲突",
        )
        with store._conn() as conn:
            conn.execute(
                "UPDATE tenants SET webhook_secret_version = 5 WHERE tenant_id = ?",
                ("tnt_nova",),
            )

        resp = client.post(
            f"/api/approvals/{apr.approval_id}/decide",
            json={"decision": "approved", "reviewer": "oncall_alice"},
        )
        assert resp.status_code == 409
        assert "conflict" in resp.json()["detail"]

        # 确认租户版本未被错误递增到 v6
        tenant = store.get_tenant("tnt_nova")
        assert tenant is not None
        assert tenant.webhook_secret_version == 5
