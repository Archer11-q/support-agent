from datetime import UTC, datetime, timedelta

from support_agent.core.models import ApiLog, Tenant, Ticket
from support_agent.storage.db import SupportStore


def seed_demo_data(store: SupportStore) -> dict[str, int]:
    """写入 CloudPulse 模拟租户、API 日志与初始工单（幂等可重跑）。"""
    now = datetime(2026, 12, 16, 2, 0, 0, tzinfo=UTC)

    tenants = [
        Tenant(
            tenant_id="tnt_acme",
            company_name="星云电商（Acme Commerce）",
            plan="Pro",
            status="active",
            qps_limit=150,
            daily_quota=1_000_000,
            daily_used=1_000_000,
            key_version=3,
            webhook_url="https://hooks.acme.example.com/cloudpulse",
            webhook_secret_version=2,
            ip_whitelist=["203.0.113.10", "203.0.113.11"],
        ),
        Tenant(
            tenant_id="tnt_nova",
            company_name="新星物流（Nova Logistics）",
            plan="Enterprise",
            status="active",
            qps_limit=1000,
            daily_quota=10_000_000,
            daily_used=4_250_000,
            key_version=5,
            webhook_url="https://api.nova.example.com/v1/webhook",
            webhook_secret_version=4,
            ip_whitelist=["198.51.100.20", "198.51.100.21"],
        ),
        Tenant(
            tenant_id="tnt_spark",
            company_name="火花科技（Spark Studio）",
            plan="Starter",
            status="active",
            qps_limit=20,
            daily_quota=100_000,
            daily_used=100_000,
            key_version=1,
            webhook_url="https://spark.example.com/callbacks/cp",
            webhook_secret_version=1,
            ip_whitelist=["192.0.2.44"],
        ),
        Tenant(
            tenant_id="tnt_orion",
            company_name="猎户数据（Orion Data）",
            plan="Pro",
            status="overdue",
            qps_limit=150,
            daily_quota=1_000_000,
            daily_used=310_000,
            key_version=2,
            webhook_url="https://orion.example.com/hook",
            webhook_secret_version=1,
            ip_whitelist=["198.51.100.88"],
        ),
    ]

    logs = [
        ApiLog(
            request_id="req_20261216_acme01",
            tenant_id="tnt_acme",
            endpoint="/v2/events/ingest",
            method="POST",
            http_status=429,
            error_code="ERR_QUOTA_429",
            latency_ms=18,
            client_ip="203.0.113.10",
            detail={
                "daily_quota": 1_000_000,
                "daily_used": 1_000_000,
                "reset_at_utc": "2026-12-17T00:00:00Z",
                "batch_size": 500,
            },
            created_at=now - timedelta(minutes=12),
        ),
        ApiLog(
            request_id="req_20261216_acme02",
            tenant_id="tnt_acme",
            endpoint="/v2/events/ingest",
            method="POST",
            http_status=429,
            error_code="ERR_RATE_LIMIT_QPS",
            latency_ms=11,
            client_ip="203.0.113.11",
            detail={"observed_qps": 218, "qps_limit": 150, "retry_after_seconds": 2},
            created_at=now - timedelta(minutes=45),
        ),
        ApiLog(
            request_id="req_20261216_nova01",
            tenant_id="tnt_nova",
            endpoint="/v2/webhooks/dispatch",
            method="POST",
            http_status=400,
            error_code="ERR_WEBHOOK_SIG_MISMATCH",
            latency_ms=142,
            client_ip="198.51.100.20",
            detail={
                "webhook_url": "https://api.nova.example.com/v1/webhook",
                "active_secret_version": 4,
                "client_header_version": 3,
                "downstream_body": "invalid signature header",
            },
            created_at=now - timedelta(minutes=8),
        ),
        ApiLog(
            request_id="req_20261216_nova02",
            tenant_id="tnt_nova",
            endpoint="/v2/webhooks/dispatch",
            method="POST",
            http_status=504,
            error_code="ERR_WEBHOOK_TIMEOUT_504",
            latency_ms=5012,
            client_ip="198.51.100.20",
            detail={
                "webhook_url": "https://api.nova.example.com/v1/webhook",
                "timeout_threshold_ms": 5000,
            },
            created_at=now - timedelta(hours=2),
        ),
        ApiLog(
            request_id="req_20261216_spark01",
            tenant_id="tnt_spark",
            endpoint="/v2/events/ingest",
            method="POST",
            http_status=429,
            error_code="ERR_QUOTA_429",
            latency_ms=15,
            client_ip="192.0.2.44",
            detail={"daily_quota": 100_000, "daily_used": 100_000},
            created_at=now - timedelta(minutes=20),
        ),
        ApiLog(
            request_id="req_20261216_orion01",
            tenant_id="tnt_orion",
            endpoint="/v2/exports",
            method="POST",
            http_status=402,
            error_code="ERR_BILLING_OVERDUE",
            latency_ms=9,
            client_ip="198.51.100.88",
            detail={"overdue_days": 11, "grace_period_days": 7},
            created_at=now - timedelta(minutes=30),
        ),
        ApiLog(
            request_id="req_20261216_orion02",
            tenant_id="tnt_orion",
            endpoint="/v2/events/query",
            method="POST",
            http_status=403,
            error_code="ERR_AUTH_IP_DENIED",
            latency_ms=6,
            client_ip="198.51.100.99",
            detail={"whitelist": ["198.51.100.88"], "rejected_ip": "198.51.100.99"},
            created_at=now - timedelta(hours=1),
        ),
    ]

    tickets = [
        Ticket(
            ticket_id="TKT-1001",
            tenant_id="tnt_nova",
            title="Webhook 回调偶发 504 超时",
            category="webhook",
            priority="medium",
            status="in_progress",
            summary="已确认 req_20261216_nova02 响应耗时 5012ms，等待客户改造成异步队列返回 202。",
            created_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
        ),
    ]

    for tenant in tenants:
        store.upsert_tenant(tenant)
    for log in logs:
        store.upsert_api_log(log)
    for ticket in tickets:
        store.upsert_ticket(ticket)

    return {"tenants": len(tenants), "api_logs": len(logs), "tickets": len(tickets)}
