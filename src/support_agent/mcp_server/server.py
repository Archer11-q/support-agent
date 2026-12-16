"""标准 MCP Server 入口，可将 CloudPulse 业务工具暴露给任意 MCP 客户端。"""

import json

from mcp.server.mcpserver import MCPServer

from support_agent.core.config import get_settings
from support_agent.mcp_server.tools import SupportToolbox
from support_agent.rag.retriever import HybridRetriever
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


def build_mcp_server() -> MCPServer:
    cfg = get_settings()
    store = SupportStore(cfg)
    store.init_schema()
    seed_demo_data(store)
    retriever = HybridRetriever(settings=cfg)
    if cfg.docs_dir.exists():
        retriever.index_directory(cfg.docs_dir)
    toolbox = SupportToolbox(store=store, retriever=retriever)

    server = MCPServer("cloudpulse-support-mcp")

    @server.tool()
    def get_tenant_info(tenant_id: str) -> str:
        """查询租户套餐档位、状态、IP 白名单与 Webhook 配置。"""
        return json.dumps(toolbox.get_tenant_info(tenant_id), ensure_ascii=False)

    @server.tool()
    def check_quota_usage(tenant_id: str) -> str:
        """查询租户当日 API 配额消耗与剩余额度。"""
        return json.dumps(toolbox.check_quota_usage(tenant_id), ensure_ascii=False)

    @server.tool()
    def query_api_logs(
        tenant_id: str,
        request_id: str | None = None,
        error_code: str | None = None,
        limit: int = 5,
    ) -> str:
        """按租户、request_id 或错误码查询近期 API 调用日志。"""
        return json.dumps(
            toolbox.query_api_logs(tenant_id, request_id, error_code, limit),
            ensure_ascii=False,
        )

    @server.tool()
    def search_knowledge_base(query: str, top_k: int = 3) -> str:
        """检索 CloudPulse 技术文档（错误码、API 规范、套餐 SLA 与 SOP）。"""
        return json.dumps(toolbox.search_knowledge_base(query, top_k), ensure_ascii=False)

    @server.tool()
    def create_ticket(
        tenant_id: str,
        title: str,
        category: str,
        priority: str,
        summary: str,
    ) -> str:
        """创建技术支持跟踪工单。"""
        return json.dumps(
            toolbox.create_ticket(tenant_id, title, category, priority, summary),
            ensure_ascii=False,
        )

    @server.tool()
    def request_quota_increase(
        tenant_id: str,
        target_daily_quota: int,
        duration_days: int,
        reason: str,
    ) -> str:
        """高危操作：提交临时提额审批单，经人工审批通过后生效。"""
        return json.dumps(
            toolbox.request_quota_increase(tenant_id, target_daily_quota, duration_days, reason),
            ensure_ascii=False,
        )

    @server.tool()
    def reset_webhook_secret(tenant_id: str, reason: str) -> str:
        """高危操作：提交 Webhook 密钥重置审批单，经人工审批通过后生效。"""
        return json.dumps(toolbox.reset_webhook_secret(tenant_id, reason), ensure_ascii=False)

    return server


def main() -> None:
    server = build_mcp_server()
    server.run()


if __name__ == "__main__":
    main()
