from pathlib import Path

from fastapi.testclient import TestClient

from support_agent.api.app import create_app
from support_agent.context.manager import ContextManager
from support_agent.core.config import Settings
from support_agent.mcp_server.server import build_mcp_server


def test_context_manager_compacts_history_and_trims_logs() -> None:
    cm = ContextManager(max_tokens=400, compact_trigger_tokens=80, keep_recent_turns=2)
    history = [
        {"role": "user", "content": f"第 {i} 轮排查 tnt_acme 的 req_20261216_acme01 报错 ERR_QUOTA_429 " + ("详细日志 " * 20)}
        for i in range(6)
    ]
    recent, summary, stats = cm.compact_history(history)
    assert stats.compacted is True
    assert stats.tokens_after < stats.tokens_before
    assert len(recent) == 2
    assert "tnt_acme" in summary
    assert "ERR_QUOTA_429" in summary

    big_logs = {
        "tenant_id": "tnt_acme",
        "count": 10,
        "logs": [
            {
                "request_id": f"req_{i}",
                "endpoint": "/v2/events/ingest",
                "http_status": 429,
                "error_code": "ERR_QUOTA_429",
                "latency_ms": 12,
                "detail": {"blob": "x" * 600},
            }
            for i in range(6)
        ],
    }
    trimmed_str, trimmed = cm.trim_tool_output("query_api_logs", big_logs, max_tokens=150)
    assert trimmed is True
    assert '"_trimmed": true' in trimmed_str


def test_mcp_server_registers_tools() -> None:
    server = build_mcp_server()
    assert server.name == "cloudpulse-support-mcp"


def test_end_to_end_chat_approval_and_audit(tmp_path: Path) -> None:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "e2e_v04.db",
        docs_dir=Path("data/docs"),
        llm_api_key="",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # 1. 缺参澄清
        r1 = client.post("/api/chat", json={"session_id": "s_e2e", "message": "帮我申请临时提额"})
        assert r1.status_code == 200
        assert r1.json()["route"]["path"] == "clarify"

        # 2. 提供租户后触发高危审批单（配额暂不变）
        r2 = client.post(
            "/api/chat",
            json={
                "session_id": "s_e2e",
                "message": "我们是 tnt_acme，大促配额满了，申请临时提额到 200 万",
            },
        )
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["route"]["path"] == "agent_loop"
        apr = body2["approval_created"]
        assert apr is not None
        assert apr["status"] == "pending"

        # 审批前租户配额未变
        tenants_before = {t["tenant_id"]: t for t in client.get("/api/tenants").json()["items"]}
        assert tenants_before["tnt_acme"]["daily_quota"] == 1_000_000

        # 3. 人工审批通过后配额正式生效
        dec_resp = client.post(
            f"/api/approvals/{apr['approval_id']}/decide",
            json={"decision": "approved", "reviewer": "oncall_alice", "review_note": "大促核实通过"},
        )
        assert dec_resp.status_code == 200
        assert dec_resp.json()["status"] == "approved"
        assert dec_resp.json()["execution_result"]["new_daily_quota"] == 2_000_000

        tenants_after = {t["tenant_id"]: t for t in client.get("/api/tenants").json()["items"]}
        assert tenants_after["tnt_acme"]["daily_quota"] == 2_000_000

        # 4. 重复审批被拒绝
        dup = client.post(
            f"/api/approvals/{apr['approval_id']}/decide",
            json={"decision": "rejected", "reviewer": "oncall_bob"},
        )
        assert dup.status_code == 400

        # 5. 审计流完整记录
        audit = client.get("/api/sessions/s_e2e/audit").json()["items"]
        event_types = [e["event_type"] for e in audit]
        assert "route_decision" in event_types
        assert "approval_requested" in event_types
        assert "approval_approved" in event_types


def test_starter_tenant_quota_increase_rejected_by_policy(tmp_path: Path) -> None:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "policy_v04.db",
        docs_dir=Path("data/docs"),
        llm_api_key="",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"session_id": "s_starter", "message": "租户 tnt_spark 帮我申请临时提额"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["approval_created"] is None
        assert "Starter" in body["answer"]


def test_sse_chat_stream(tmp_path: Path) -> None:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "sse_v04.db",
        docs_dir=Path("data/docs"),
        llm_api_key="",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/api/chat/stream",
            json={"session_id": "s_sse", "message": "Pro 套餐月费和 QPS 上限是多少？"},
        ) as resp:
            assert resp.status_code == 200
            raw = "".join(resp.iter_text())
        assert "event: route" in raw
        assert "event: rag" in raw
        assert "event: token" in raw
        assert "event: done" in raw
