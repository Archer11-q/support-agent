import uuid
from datetime import UTC, datetime
from typing import Any

from support_agent.core.models import Ticket
from support_agent.rag.retriever import HybridRetriever
from support_agent.storage.db import SupportStore


class SupportToolbox:
    """CloudPulse 业务工具集合：只读查询自动执行，高危写操作强制挂起进入审批队列。"""

    def __init__(self, store: SupportStore, retriever: HybridRetriever) -> None:
        self.store = store
        self.retriever = retriever

    def get_tenant_info(self, tenant_id: str) -> dict[str, Any]:
        tenant = self.store.get_tenant(tenant_id)
        if tenant is None:
            return {"found": False, "error": f"未找到租户 {tenant_id}"}
        return {"found": True, "tenant": tenant.model_dump(mode="json")}

    def check_quota_usage(self, tenant_id: str) -> dict[str, Any]:
        tenant = self.store.get_tenant(tenant_id)
        if tenant is None:
            return {"found": False, "error": f"未找到租户 {tenant_id}"}
        remaining = max(0, tenant.daily_quota - tenant.daily_used)
        usage_pct = round(tenant.daily_used / max(1, tenant.daily_quota) * 100, 2)
        return {
            "found": True,
            "tenant_id": tenant.tenant_id,
            "plan": tenant.plan,
            "status": tenant.status,
            "qps_limit": tenant.qps_limit,
            "daily_quota": tenant.daily_quota,
            "daily_used": tenant.daily_used,
            "daily_remaining": remaining,
            "usage_percent": usage_pct,
        }

    def query_api_logs(
        self,
        tenant_id: str,
        request_id: str | None = None,
        error_code: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        logs = self.store.query_api_logs(
            tenant_id=tenant_id,
            request_id=request_id,
            error_code=error_code,
            limit=min(limit, 20),
        )
        return {
            "tenant_id": tenant_id,
            "count": len(logs),
            "logs": [log.model_dump(mode="json") for log in logs],
        }

    def search_knowledge_base(self, query: str, top_k: int = 3) -> dict[str, Any]:
        hits = self.retriever.search(query, top_k=min(top_k, 5), mode="hybrid_rerank")
        return {
            "query": query,
            "count": len(hits),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

    def create_ticket(
        self,
        tenant_id: str,
        title: str,
        category: str,
        priority: str,
        summary: str,
        session_id: str = "mcp",
    ) -> dict[str, Any]:
        if self.store.get_tenant(tenant_id) is None:
            return {"created": False, "error": f"未找到租户 {tenant_id}"}
        valid_priority = priority if priority in ("low", "medium", "high", "urgent") else "medium"
        now = datetime.now(UTC)
        ticket = Ticket(
            ticket_id=f"TKT-{uuid.uuid4().hex[:6].upper()}",
            tenant_id=tenant_id,
            title=title,
            category=category,
            priority=valid_priority,  # type: ignore[arg-type]
            status="open",
            summary=summary,
            created_at=now,
            updated_at=now,
        )
        self.store.upsert_ticket(ticket)
        self.store.append_audit_event(
            session_id=session_id,
            tenant_id=tenant_id,
            event_type="ticket_created",
            payload={"ticket_id": ticket.ticket_id, "title": title, "priority": valid_priority},
        )
        return {"created": True, "ticket": ticket.model_dump(mode="json")}

    def request_quota_increase(
        self,
        tenant_id: str,
        target_daily_quota: int,
        duration_days: int,
        reason: str,
        session_id: str = "mcp",
    ) -> dict[str, Any]:
        """高危写操作：校验套餐政策后生成待审批单，不直接修改租户配额。"""
        tenant = self.store.get_tenant(tenant_id)
        if tenant is None:
            return {"submitted": False, "error": f"未找到租户 {tenant_id}"}
        if tenant.status != "active":
            return {
                "submitted": False,
                "policy_rejected": True,
                "error": f"租户当前状态为 {tenant.status}，不允许申请临时提额。",
            }
        if tenant.plan == "Starter":
            return {
                "submitted": False,
                "policy_rejected": True,
                "error": "Starter 套餐不支持临时提额，请先升级至 Pro 套餐。",
            }

        max_multiplier = 2 if tenant.plan == "Pro" else 3
        max_days = 7 if tenant.plan == "Pro" else 14
        max_allowed = tenant.daily_quota * max_multiplier
        if target_daily_quota > max_allowed:
            return {
                "submitted": False,
                "policy_rejected": True,
                "error": f"{tenant.plan} 套餐单次临时提额上限为 {max_allowed:,} 次/天（当前配额 {max_multiplier} 倍）。",
            }
        if duration_days > max_days:
            return {
                "submitted": False,
                "policy_rejected": True,
                "error": f"{tenant.plan} 套餐临时提额有效期不能超过 {max_days} 天。",
            }

        existing = self.store.find_pending_approval(tenant_id, "request_quota_increase")
        if existing is not None:
            return {
                "submitted": True,
                "deduplicated": True,
                "requires_human_approval": True,
                "approval": existing.model_dump(mode="json"),
            }

        approval = self.store.create_approval(
            session_id=session_id,
            tenant_id=tenant_id,
            action_type="request_quota_increase",
            payload={
                "current_daily_quota": tenant.daily_quota,
                "target_daily_quota": target_daily_quota,
                "duration_days": duration_days,
            },
            reason=reason,
        )
        self.store.append_audit_event(
            session_id=session_id,
            tenant_id=tenant_id,
            event_type="approval_requested",
            payload={
                "approval_id": approval.approval_id,
                "action_type": approval.action_type,
                "payload": approval.payload,
            },
        )
        return {
            "submitted": True,
            "requires_human_approval": True,
            "approval": approval.model_dump(mode="json"),
        }

    def reset_webhook_secret(
        self,
        tenant_id: str,
        reason: str,
        session_id: str = "mcp",
    ) -> dict[str, Any]:
        """高危写操作：提交 Webhook 密钥重置审批单，经人工确认后才执行版本递增。"""
        tenant = self.store.get_tenant(tenant_id)
        if tenant is None:
            return {"submitted": False, "error": f"未找到租户 {tenant_id}"}

        existing = self.store.find_pending_approval(tenant_id, "reset_webhook_secret")
        if existing is not None:
            return {
                "submitted": True,
                "deduplicated": True,
                "requires_human_approval": True,
                "approval": existing.model_dump(mode="json"),
            }

        approval = self.store.create_approval(
            session_id=session_id,
            tenant_id=tenant_id,
            action_type="reset_webhook_secret",
            payload={
                "current_secret_version": tenant.webhook_secret_version,
                "next_secret_version": tenant.webhook_secret_version + 1,
                "webhook_url": tenant.webhook_url,
            },
            reason=reason,
        )
        self.store.append_audit_event(
            session_id=session_id,
            tenant_id=tenant_id,
            event_type="approval_requested",
            payload={
                "approval_id": approval.approval_id,
                "action_type": approval.action_type,
                "payload": approval.payload,
            },
        )
        return {
            "submitted": True,
            "requires_human_approval": True,
            "approval": approval.model_dump(mode="json"),
        }

    def openai_tool_schemas(self) -> list[dict[str, Any]]:
        """返回 OpenAI Function Calling 兼容的工具定义。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_tenant_info",
                    "description": "查询租户套餐档位、状态、IP白名单与Webhook配置",
                    "parameters": {
                        "type": "object",
                        "properties": {"tenant_id": {"type": "string"}},
                        "required": ["tenant_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "check_quota_usage",
                    "description": "查询租户当日API配额使用情况与剩余额度",
                    "parameters": {
                        "type": "object",
                        "properties": {"tenant_id": {"type": "string"}},
                        "required": ["tenant_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "query_api_logs",
                    "description": "按租户ID、request_id或error_code查询最近API调用日志",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tenant_id": {"type": "string"},
                            "request_id": {"type": "string"},
                            "error_code": {"type": "string"},
                            "limit": {"type": "integer", "default": 5},
                        },
                        "required": ["tenant_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_knowledge_base",
                    "description": "检索CloudPulse技术文档（错误码、API参考、套餐SLA、排障SOP）",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "top_k": {"type": "integer", "default": 3},
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "create_ticket",
                    "description": "为租户创建技术支持跟进工单",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tenant_id": {"type": "string"},
                            "title": {"type": "string"},
                            "category": {"type": "string"},
                            "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
                            "summary": {"type": "string"},
                        },
                        "required": ["tenant_id", "title", "category", "priority", "summary"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "request_quota_increase",
                    "description": "高危操作：为Pro/Enterprise租户提交临时日配额提额审批单（需人工审批）",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tenant_id": {"type": "string"},
                            "target_daily_quota": {"type": "integer"},
                            "duration_days": {"type": "integer"},
                            "reason": {"type": "string"},
                        },
                        "required": ["tenant_id", "target_daily_quota", "duration_days", "reason"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "reset_webhook_secret",
                    "description": "高危操作：提交Webhook密钥重置审批单（需人工审批，旧密钥保留15分钟宽限期）",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tenant_id": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["tenant_id", "reason"],
                    },
                },
            },
        ]

    def invoke(self, tool_name: str, arguments: dict[str, Any], session_id: str) -> dict[str, Any]:
        if tool_name == "get_tenant_info":
            return self.get_tenant_info(arguments["tenant_id"])
        if tool_name == "check_quota_usage":
            return self.check_quota_usage(arguments["tenant_id"])
        if tool_name == "query_api_logs":
            return self.query_api_logs(
                tenant_id=arguments["tenant_id"],
                request_id=arguments.get("request_id"),
                error_code=arguments.get("error_code"),
                limit=int(arguments.get("limit", 5)),
            )
        if tool_name == "search_knowledge_base":
            return self.search_knowledge_base(
                query=arguments["query"],
                top_k=int(arguments.get("top_k", 3)),
            )
        if tool_name == "create_ticket":
            return self.create_ticket(
                tenant_id=arguments["tenant_id"],
                title=arguments["title"],
                category=arguments.get("category", "general"),
                priority=arguments.get("priority", "medium"),
                summary=arguments["summary"],
                session_id=session_id,
            )
        if tool_name == "request_quota_increase":
            return self.request_quota_increase(
                tenant_id=arguments["tenant_id"],
                target_daily_quota=int(arguments["target_daily_quota"]),
                duration_days=int(arguments.get("duration_days", 7)),
                reason=arguments.get("reason", "业务高峰临时提额"),
                session_id=session_id,
            )
        if tool_name == "reset_webhook_secret":
            return self.reset_webhook_secret(
                tenant_id=arguments["tenant_id"],
                reason=arguments.get("reason", "密钥轮换或签名异常重置"),
                session_id=session_id,
            )
        return {"error": f"未知工具: {tool_name}"}
