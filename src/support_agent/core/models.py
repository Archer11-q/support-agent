from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class Tenant(BaseModel):
    tenant_id: str
    company_name: str
    plan: Literal["Starter", "Pro", "Enterprise"]
    status: Literal["active", "overdue", "suspended"]
    qps_limit: int
    daily_quota: int
    daily_used: int
    key_version: int
    webhook_url: str
    webhook_secret_version: int
    ip_whitelist: list[str] = Field(default_factory=list)


class ApiLog(BaseModel):
    request_id: str
    tenant_id: str
    endpoint: str
    method: str
    http_status: int
    error_code: str | None = None
    latency_ms: int
    client_ip: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class Ticket(BaseModel):
    ticket_id: str
    tenant_id: str
    title: str
    category: str
    priority: Literal["low", "medium", "high", "urgent"]
    status: Literal["open", "in_progress", "pending_approval", "resolved", "escalated"]
    summary: str
    created_at: datetime
    updated_at: datetime


class ApprovalRequest(BaseModel):
    approval_id: str
    session_id: str
    tenant_id: str
    action_type: Literal["request_quota_increase", "reset_webhook_secret"]
    payload: dict[str, Any]
    reason: str
    status: Literal["pending", "approved", "rejected"]
    reviewer: str | None = None
    review_note: str | None = None
    execution_result: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class AuditEvent(BaseModel):
    event_id: str
    session_id: str
    tenant_id: str | None = None
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
