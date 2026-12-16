import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from openai import OpenAI
from pydantic import BaseModel, Field

from support_agent.context.manager import ContextManager, ContextStats
from support_agent.core.config import Settings, get_settings
from support_agent.mcp_server.tools import SupportToolbox
from support_agent.rag.retriever import HybridRetriever, RetrievedChunk
from support_agent.router.intent_router import IntentRouter, RouteDecision
from support_agent.storage.db import SupportStore

QUOTA_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(万|百万|k|K|m|M)?(?![A-Za-z0-9_])")

STATIC_SYSTEM_PROMPT = """你是 CloudPulse API 平台的技术支持工程师。
工作规范：
1. 必须先基于检索文档与真实工具查询结果作答，严禁编造租户配额、日志或报错原因。
2. 涉及高危变更（临时提额 request_quota_increase、重置 Webhook 密钥 reset_webhook_secret）时，必须通过工具提交审批单，并明确告知客户已进入人工审批队列，切勿宣称已立即生效。
3. 若排查确认存在故障或已发起变更审批，按需调用 create_ticket 创建跟踪工单。
4. 回答简洁、结构化，给出明确的根因、证据（request_id / 配额数据 / 文档依据）与下一步建议。"""


class ToolCallTrace(BaseModel):
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    trimmed: bool = False


class TurnResult(BaseModel):
    session_id: str
    answer: str
    route: RouteDecision
    rag_hits: list[RetrievedChunk] = Field(default_factory=list)
    tool_calls: list[ToolCallTrace] = Field(default_factory=list)
    context_stats: ContextStats
    approval_created: dict[str, Any] | None = None
    ticket_created: dict[str, Any] | None = None
    latency_ms: int
    used_llm: bool = False


def _parse_target_quota(query: str, default_quota: int) -> int:
    """从自然语言中解析期望日配额（如 '200 万' -> 2_000_000），解析不到时默认按当前配额 2 倍。"""
    for match in QUOTA_NUM_RE.finditer(query):
        val = float(match.group(1))
        unit = match.group(2)
        if unit == "万":
            return int(val * 10_000)
        if unit == "百万":
            return int(val * 1_000_000)
        if unit in ("k", "K"):
            return int(val * 1_000)
        if unit in ("m", "M"):
            return int(val * 1_000_000)
        if val >= 100_000:
            return int(val)
    return default_quota


class SupportAgentRunner:
    """支持快路径 RAG、缺参澄清与多步 MCP 工具闭环的统一执行器。"""

    def __init__(
        self,
        store: SupportStore,
        retriever: HybridRetriever,
        router: IntentRouter | None = None,
        context_manager: ContextManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.store = store
        self.retriever = retriever
        self.router = router or IntentRouter(settings=self.settings)
        self.context_manager = context_manager or ContextManager(
            max_tokens=self.settings.context_max_tokens,
            compact_trigger_tokens=self.settings.context_compact_trigger_tokens,
        )
        self.toolbox = SupportToolbox(store=self.store, retriever=self.retriever)

    def run_turn(
        self,
        session_id: str,
        user_message: str,
        tenant_id: str | None = None,
    ) -> TurnResult:
        t0 = time.perf_counter()
        session = self.store.ensure_session(session_id, tenant_id=tenant_id)
        effective_tenant = tenant_id or session.get("tenant_id")

        history = self.store.list_messages(session_id)
        recent_history, compacted_summary, ctx_stats = self.context_manager.compact_history(
            history, existing_summary=session.get("compacted_summary", "")
        )
        if ctx_stats.compacted:
            self.store.update_session_summary(session_id, compacted_summary)

        decision = self.router.route(user_message, session_tenant_id=effective_tenant)
        resolved_tenant = decision.slots.tenant_id or effective_tenant
        if resolved_tenant and not session.get("tenant_id"):
            self.store.ensure_session(session_id, tenant_id=resolved_tenant)

        self.store.append_message(session_id, "user", user_message, {"route": decision.path})
        self.store.append_audit_event(
            session_id=session_id,
            tenant_id=resolved_tenant,
            event_type="route_decision",
            payload=decision.model_dump(mode="json"),
        )

        rag_hits: list[RetrievedChunk] = []
        tool_calls: list[ToolCallTrace] = []
        approval_created: dict[str, Any] | None = None
        ticket_created: dict[str, Any] | None = None
        used_llm = False

        if decision.path == "reject":
            answer = (
                "您好，我是 CloudPulse API 平台的技术支持助手，仅处理平台文档咨询、"
                "接口故障排查与工单/配额审批等技术支持事务。如需平台协助请直接告诉我。"
            )
        elif decision.path == "clarify":
            answer = decision.clarifying_question or "请补充租户 ID 或具体报错信息，以便我为您排查。"
        elif decision.path == "fast_rag":
            rag_hits = self.retriever.search(user_message, top_k=3, mode="hybrid_rerank")
            answer, used_llm = self._answer_fast_rag(user_message, rag_hits, compacted_summary)
        else:
            rag_hits = self.retriever.search(user_message, top_k=3, mode="hybrid_rerank")
            if self.settings.llm_api_key:
                answer, tool_calls, approval_created, ticket_created, trimmed_cnt = (
                    self._run_llm_agent_loop(
                        session_id=session_id,
                        user_message=user_message,
                        decision=decision,
                        rag_hits=rag_hits,
                        recent_history=recent_history,
                        compacted_summary=compacted_summary,
                    )
                )
                used_llm = True
            else:
                answer, tool_calls, approval_created, ticket_created, trimmed_cnt = (
                    self._run_deterministic_sop_loop(
                        session_id=session_id,
                        user_message=user_message,
                        decision=decision,
                        rag_hits=rag_hits,
                    )
                )
            ctx_stats.tool_outputs_trimmed = trimmed_cnt

        self.store.append_message(
            session_id,
            "assistant",
            answer,
            {"path": decision.path, "tool_count": len(tool_calls)},
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        self.store.append_audit_event(
            session_id=session_id,
            tenant_id=resolved_tenant,
            event_type="turn_completed",
            payload={
                "path": decision.path,
                "tool_names": [t.tool_name for t in tool_calls],
                "approval_id": approval_created.get("approval_id") if approval_created else None,
                "ticket_id": ticket_created.get("ticket_id") if ticket_created else None,
                "latency_ms": latency_ms,
                "context_stats": ctx_stats.model_dump(mode="json"),
            },
        )

        return TurnResult(
            session_id=session_id,
            answer=answer,
            route=decision,
            rag_hits=rag_hits,
            tool_calls=tool_calls,
            context_stats=ctx_stats,
            approval_created=approval_created,
            ticket_created=ticket_created,
            latency_ms=latency_ms,
            used_llm=used_llm,
        )

    def _answer_fast_rag(
        self,
        user_message: str,
        rag_hits: list[RetrievedChunk],
        compacted_summary: str,
    ) -> tuple[str, bool]:
        if not rag_hits:
            return "未在当前技术文档中检索到直接匹配的条目，建议补充具体错误码或接口路径。", False

        context_block = "\n\n".join(
            f"[文档 {idx + 1}: {h.source_file} / {h.section_title}]\n{h.content}"
            for idx, h in enumerate(rag_hits)
        )
        if self.settings.llm_api_key:
            try:
                client = OpenAI(
                    api_key=self.settings.llm_api_key,
                    base_url=self.settings.llm_base_url,
                    timeout=self.settings.llm_timeout_seconds,
                )
                messages: list[dict[str, Any]] = [
                    {"role": "system", "content": STATIC_SYSTEM_PROMPT},
                ]
                if compacted_summary:
                    messages.append({"role": "system", "content": f"历史摘要：\n{compacted_summary}"})
                messages.append(
                    {
                        "role": "user",
                        "content": f"请依据以下检索文档回答用户问题：\n\n{context_block}\n\n用户问题：{user_message}",
                    }
                )
                resp = client.chat.completions.create(
                    model=self.settings.llm_fast_model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0.1,
                )
                return (resp.choices[0].message.content or "").strip(), True
            except Exception:
                pass

        top = rag_hits[0]
        return (
            f"根据文档《{top.source_file}》（{top.section_title}）的相关说明：\n\n"
            f"{top.content}\n\n如需进一步核查您的租户实时日志或配额，请提供租户 ID。"
        ), False

    def _run_llm_agent_loop(
        self,
        session_id: str,
        user_message: str,
        decision: RouteDecision,
        rag_hits: list[RetrievedChunk],
        recent_history: list[dict[str, Any]],
        compacted_summary: str,
    ) -> tuple[str, list[ToolCallTrace], dict[str, Any] | None, dict[str, Any] | None, int]:
        client = OpenAI(
            api_key=self.settings.llm_api_key,
            base_url=self.settings.llm_base_url,
            timeout=self.settings.llm_timeout_seconds,
        )
        # 静态系统提示放最前，最大化 Prompt Caching 命中率
        messages: list[dict[str, Any]] = [{"role": "system", "content": STATIC_SYSTEM_PROMPT}]
        if compacted_summary:
            messages.append({"role": "system", "content": f"会话历史摘要：\n{compacted_summary}"})
        if rag_hits:
            docs_text = "\n\n".join(h.content for h in rag_hits[:2])
            messages.append({"role": "system", "content": f"参考技术文档：\n{docs_text}"})
        for h in recent_history[-4:]:
            if h["role"] in ("user", "assistant"):
                messages.append({"role": h["role"], "content": h["content"]})
        messages.append(
            {
                "role": "user",
                "content": f"[已识别槽位: {decision.slots.model_dump_json()}]\n{user_message}",
            }
        )

        traces: list[ToolCallTrace] = []
        approval_created: dict[str, Any] | None = None
        ticket_created: dict[str, Any] | None = None
        trimmed_cnt = 0

        for _ in range(self.settings.agent_max_steps):
            resp = client.chat.completions.create(
                model=self.settings.llm_strong_model,
                messages=messages,  # type: ignore[arg-type]
                tools=self.toolbox.openai_tool_schemas(),  # type: ignore[arg-type]
                temperature=0.1,
            )
            msg = resp.choices[0].message
            if not msg.tool_calls:
                return (
                    (msg.content or "").strip(),
                    traces,
                    approval_created,
                    ticket_created,
                    trimmed_cnt,
                )

            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                fn_name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                result = self.toolbox.invoke(fn_name, args, session_id=session_id)
                trimmed_str, was_trimmed = self.context_manager.trim_tool_output(fn_name, result)
                if was_trimmed:
                    trimmed_cnt += 1
                traces.append(
                    ToolCallTrace(
                        tool_name=fn_name,
                        arguments=args,
                        result=result,
                        trimmed=was_trimmed,
                    )
                )
                if fn_name in ("request_quota_increase", "reset_webhook_secret") and result.get("submitted"):
                    approval_created = result.get("approval")
                if fn_name == "create_ticket" and result.get("created"):
                    ticket_created = result.get("ticket")
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": trimmed_str,
                    }
                )

        return (
            "已完成多轮工具排查并达到步数上限，请查看以上工具检查结果或等待人工支持跟进。",
            traces,
            approval_created,
            ticket_created,
            trimmed_cnt,
        )

    def _run_deterministic_sop_loop(
        self,
        session_id: str,
        user_message: str,
        decision: RouteDecision,
        rag_hits: list[RetrievedChunk],
    ) -> tuple[str, list[ToolCallTrace], dict[str, Any] | None, dict[str, Any] | None, int]:
        """无 LLM Key 时按标准 SOP 依次调用真实 MCP 工具，保证离线端到端闭环可测试。"""
        tenant_id = decision.slots.tenant_id
        assert tenant_id is not None

        traces: list[ToolCallTrace] = []
        approval_created: dict[str, Any] | None = None
        ticket_created: dict[str, Any] | None = None
        trimmed_cnt = 0

        def call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
            nonlocal trimmed_cnt
            res = self.toolbox.invoke(tool_name, args, session_id=session_id)
            _, trimmed = self.context_manager.trim_tool_output(tool_name, res)
            if trimmed:
                trimmed_cnt += 1
            traces.append(ToolCallTrace(tool_name=tool_name, arguments=args, result=res, trimmed=trimmed))
            return res

        t_info = call("get_tenant_info", {"tenant_id": tenant_id})
        if not t_info.get("found"):
            return f"未查到租户 `{tenant_id}`，请核对租户 ID 是否拼写正确。", traces, None, None, trimmed_cnt

        tenant = t_info["tenant"]
        lines: list[str] = [
            f"已完成租户 `{tenant_id}`（{tenant['company_name']}，{tenant['plan']} 套餐，状态 `{tenant['status']}`）核查："
        ]

        # 查日志
        log_args: dict[str, Any] = {"tenant_id": tenant_id, "limit": 3}
        if decision.slots.request_id:
            log_args["request_id"] = decision.slots.request_id
        if decision.slots.error_code:
            log_args["error_code"] = decision.slots.error_code
        logs_res = call("query_api_logs", log_args)
        logs = logs_res.get("logs", [])
        if logs:
            top_log = logs[0]
            lines.append(
                f"- **最近错误日志**：`{top_log['request_id']}` -> `{top_log['endpoint']}` "
                f"返回 HTTP `{top_log['http_status']}`（错误码 `{top_log['error_code']}`，耗时 {top_log['latency_ms']}ms）。"
            )
            if top_log["error_code"] == "ERR_QUOTA_429":
                q_res = call("check_quota_usage", {"tenant_id": tenant_id})
                lines.append(
                    f"- **配额核对**：当日已用 `{q_res['daily_used']:,}` / `{q_res['daily_quota']:,}`"
                    f"（使用率 {q_res['usage_percent']}%），将于 UTC 00:00 重置。"
                )

        # 处理高危或工单动作
        action = decision.slots.requested_action
        if action == "request_quota_increase":
            target = _parse_target_quota(user_message, default_quota=int(tenant["daily_quota"]) * 2)
            apr_res = call(
                "request_quota_increase",
                {
                    "tenant_id": tenant_id,
                    "target_daily_quota": target,
                    "duration_days": 7,
                    "reason": user_message[:120],
                },
            )
            if apr_res.get("submitted"):
                approval_created = apr_res["approval"]
                lines.append(
                    f"- **审批已提交**：临时提额申请 `{approval_created['approval_id']}`"
                    f"（目标日配额 `{target:,}`，7 天）已挂起进入人工审批队列，审批通过后生效。"
                )
            else:
                lines.append(f"- **提额受限**：{apr_res.get('error')}")
        elif action == "reset_webhook_secret":
            apr_res = call(
                "reset_webhook_secret",
                {"tenant_id": tenant_id, "reason": user_message[:120]},
            )
            if apr_res.get("submitted"):
                approval_created = apr_res["approval"]
                lines.append(
                    f"- **审批已提交**：Webhook 密钥重置单 `{approval_created['approval_id']}`"
                    " 已进入人工审批队列；审批通过后新密钥生效，旧密钥保留 15 分钟双活宽限期。"
                )
        elif action == "create_ticket" or (logs and logs[0].get("http_status", 200) >= 400):
            tkt_res = call(
                "create_ticket",
                {
                    "tenant_id": tenant_id,
                    "title": f"{tenant_id} 技术支持排查跟进",
                    "category": "troubleshoot",
                    "priority": "high" if logs and logs[0].get("http_status", 200) >= 500 else "medium",
                    "summary": user_message[:200],
                },
            )
            if tkt_res.get("created"):
                ticket_created = tkt_res["ticket"]
                lines.append(f"- **跟进工单**：已创建工单 `{ticket_created['ticket_id']}`（状态 `open`）。")

        if rag_hits:
            lines.append(f"- **文档依据**：参考《{rag_hits[0].source_file}》— {rag_hits[0].section_title}。")

        return "\n".join(lines), traces, approval_created, ticket_created, trimmed_cnt

    async def stream_turn(
        self,
        session_id: str,
        user_message: str,
        tenant_id: str | None = None,
    ) -> AsyncIterator[str]:
        """SSE 流式输出事件：依次推送 route -> rag -> tool -> context -> token -> done。"""
        result = self.run_turn(session_id=session_id, user_message=user_message, tenant_id=tenant_id)

        def fmt(event: str, data: Any) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        yield fmt("route", result.route.model_dump(mode="json"))
        yield fmt("rag", [h.model_dump(mode="json") for h in result.rag_hits])
        for tc in result.tool_calls:
            yield fmt("tool", tc.model_dump(mode="json"))
        yield fmt("context", result.context_stats.model_dump(mode="json"))

        # 按片段流式推送正文，便于前端打字机展示
        chunk_size = 24
        for i in range(0, len(result.answer), chunk_size):
            yield fmt("token", {"text": result.answer[i : i + chunk_size]})

        yield fmt(
            "done",
            {
                "session_id": result.session_id,
                "latency_ms": result.latency_ms,
                "approval_created": result.approval_created,
                "ticket_created": result.ticket_created,
                "used_llm": result.used_llm,
            },
        )
