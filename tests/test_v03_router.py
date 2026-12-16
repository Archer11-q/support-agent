from pathlib import Path

from fastapi.testclient import TestClient

from eval.eval_router import evaluate_router
from support_agent.api.app import create_app
from support_agent.core.config import Settings
from support_agent.router.intent_router import IntentRouter


def test_router_fast_path_for_faq() -> None:
    router = IntentRouter(enable_llm=False)
    dec = router.route("Pro 套餐的 QPS 上限是多少？")
    assert dec.intent == "faq_doc"
    assert dec.path == "fast_rag"
    assert dec.model_tier == "fast"


def test_router_clarifies_when_tenant_missing() -> None:
    router = IntentRouter(enable_llm=False)
    dec = router.route("接口一直报 429，帮我查一下日志")
    assert dec.intent == "clarify_needed"
    assert dec.path == "clarify"
    assert "tenant_id" in dec.missing_slots
    assert dec.clarifying_question is not None


def test_router_enters_agent_loop_with_slots() -> None:
    router = IntentRouter(enable_llm=False)
    dec = router.route("租户 tnt_acme 的 req_20261216_acme01 报 429，顺便申请临时提额")
    assert dec.intent == "action_request"
    assert dec.path == "agent_loop"
    assert dec.slots.tenant_id == "tnt_acme"
    assert dec.slots.request_id == "req_20261216_acme01"
    assert dec.slots.requested_action == "request_quota_increase"


def test_router_rejects_out_of_scope() -> None:
    router = IntentRouter(enable_llm=False)
    dec = router.route("今天上海天气怎么样？")
    assert dec.intent == "out_of_scope"
    assert dec.path == "reject"


def test_eval_router_script(tmp_path: Path) -> None:
    out_file = tmp_path / "router_eval.json"
    metrics = evaluate_router(output_path=out_file, enable_llm=False)
    assert out_file.exists()
    assert metrics["path_accuracy"] >= 0.9
    assert metrics["clarify_recall"] >= 0.9


def test_api_router_endpoint(tmp_path: Path) -> None:
    cfg = Settings(storage_backend="sqlite", sqlite_path=tmp_path / "router_api.db")
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get(
            "/api/router/classify",
            params={"q": "帮我重置 Webhook 密钥", "tenant_id": "tnt_nova"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["intent"] == "action_request"
        assert body["path"] == "agent_loop"
