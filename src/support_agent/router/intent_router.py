import json
import re
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel, Field

from support_agent.core.config import Settings, get_settings

IntentType = Literal[
    "faq_doc",
    "troubleshoot",
    "action_request",
    "clarify_needed",
    "out_of_scope",
]
ExecutionPath = Literal["fast_rag", "agent_loop", "clarify", "reject"]
ModelTier = Literal["none", "fast", "strong"]

TENANT_RE = re.compile(r"\btnt_[a-zA-Z0-9_]+\b")
REQUEST_ID_RE = re.compile(r"\breq_[a-zA-Z0-9_]+\b")
ERROR_CODE_RE = re.compile(r"\bERR_[A-Z0-9_]+\b")
HTTP_CODE_RE = re.compile(r"\b(401|402|403|409|423|429|500|502|503|504)\b")

ACTION_KEYWORDS = (
    "提额",
    "临时额度",
    "提高配额",
    "重置密钥",
    "重置 webhook",
    "重置webhook",
    "建工单",
    "提工单",
    "开个工单",
    "创建工单",
    "帮我申请",
    "帮我改",
    "帮我重置",
)
TROUBLESHOOT_KEYWORDS = (
    "报错",
    "失败",
    "超时",
    "挂了",
    "连不上",
    "查一下",
    "查下",
    "排查",
    "日志",
    "配额用了多少",
    "剩多少配额",
    "被拒",
    "签名不对",
    "签名失败",
    "限流",
)
FAQ_KEYWORDS = (
    "什么意思",
    "怎么算",
    "怎么计算",
    "多少钱",
    "价格",
    "套餐",
    "月费",
    "上限",
    "规则",
    "规范",
    "政策",
    "赔付",
    "抵扣",
    "宽限期",
    "支持什么",
    "怎么校验",
    "怎么重试",
    "sop",
    "文档",
    "多久",
    "限制",
    "sla",
    "idempotency",
)
OUT_OF_SCOPE_KEYWORDS = (
    "天气",
    "写首诗",
    "讲个笑话",
    "股票",
    "做饭",
    "菜谱",
    "翻译这段小说",
    "帮我写周报",
)


class ExtractedSlots(BaseModel):
    tenant_id: str | None = None
    request_id: str | None = None
    error_code: str | None = None
    http_status: str | None = None
    requested_action: Literal[
        "request_quota_increase", "reset_webhook_secret", "create_ticket", None
    ] = None


class RouteDecision(BaseModel):
    intent: IntentType
    path: ExecutionPath
    model_tier: ModelTier
    confidence: float = Field(ge=0.0, le=1.0)
    slots: ExtractedSlots = Field(default_factory=ExtractedSlots)
    missing_slots: list[str] = Field(default_factory=list)
    clarifying_question: str | None = None
    reason: str
    used_llm: bool = False


def extract_slots(query: str, session_tenant_id: str | None = None) -> ExtractedSlots:
    """从用户输入与会话上下文中提取关键业务槽位。"""
    tnt_match = TENANT_RE.search(query)
    req_match = REQUEST_ID_RE.search(query)
    err_match = ERROR_CODE_RE.search(query)
    http_match = HTTP_CODE_RE.search(query)

    lower = query.lower()
    requested_action: Literal[
        "request_quota_increase", "reset_webhook_secret", "create_ticket", None
    ] = None
    if any(k in lower for k in ("提额", "临时额度", "提高配额", "增加配额")):
        requested_action = "request_quota_increase"
    elif any(k in lower for k in ("重置密钥", "重置webhook", "重置 webhook", "轮换密钥")):
        requested_action = "reset_webhook_secret"
    elif any(k in lower for k in ("建工单", "提工单", "创建工单", "开个工单")):
        requested_action = "create_ticket"

    return ExtractedSlots(
        tenant_id=tnt_match.group(0) if tnt_match else session_tenant_id,
        request_id=req_match.group(0) if req_match else None,
        error_code=err_match.group(0) if err_match else None,
        http_status=http_match.group(0) if http_match else None,
        requested_action=requested_action,
    )


class IntentRouter:
    """两级意图路由器：高置信规则优先，模糊请求可选调用快模型兜底，并执行缺参澄清门禁。"""

    def __init__(self, settings: Settings | None = None, enable_llm: bool = True) -> None:
        self.settings = settings or get_settings()
        self.enable_llm = enable_llm and bool(self.settings.llm_api_key)

    def route(self, query: str, session_tenant_id: str | None = None) -> RouteDecision:
        text = query.strip()
        lower = text.lower()
        slots = extract_slots(text, session_tenant_id=session_tenant_id)

        # 1. 明显越界请求直接拦截，不消耗检索与模型资源
        if any(k in lower for k in OUT_OF_SCOPE_KEYWORDS) and not (
            slots.tenant_id or slots.request_id or slots.error_code
        ):
            return RouteDecision(
                intent="out_of_scope",
                path="reject",
                model_tier="none",
                confidence=0.95,
                slots=slots,
                reason="命中非技术支持领域关键词",
            )

        has_action = slots.requested_action is not None or any(k in lower for k in ACTION_KEYWORDS)
        has_troubleshoot = bool(slots.request_id) or any(k in lower for k in TROUBLESHOOT_KEYWORDS)
        has_faq = any(k in lower for k in FAQ_KEYWORDS)
        is_imperative_action = any(
            k in lower for k in ("帮我", "给我", "请帮", "申请", "建工单", "提工单", "开个工单", "创建工单", "重置")
        ) and not any(k in lower for k in ("能不能", "支不支持", "政策", "说明", "规则", "怎么"))

        # 2. 动作办理意图（含混合意图：既问规则又要求办业务，优先进闭环）
        if has_action and (is_imperative_action or slots.tenant_id or not has_faq):
            return self._apply_slot_gate(
                intent="action_request",
                slots=slots,
                confidence=0.92,
                reason="命中业务办理动作意图（提额/重置密钥/建工单）",
            )

        # 3. 故障排查意图（有 request_id 或明确排查信号，但排除纯问错误码含义的 FAQ）
        pure_doc_question = has_faq and not slots.request_id and not any(
            k in lower for k in ("帮我查", "查一下", "查下", "我的", "我们", "一直报", "挂了")
        )
        if has_troubleshoot and not pure_doc_question:
            return self._apply_slot_gate(
                intent="troubleshoot",
                slots=slots,
                confidence=0.88,
                reason="命中故障排查或实时日志/配额查询意图",
            )

        # 4. 明确文档/规则咨询 -> 快路径（RAG + 快模型，不进多步 Agent 循环）
        if has_faq or slots.error_code:
            return RouteDecision(
                intent="faq_doc",
                path="fast_rag",
                model_tier="fast",
                confidence=0.9,
                slots=slots,
                reason="命中文档规则、套餐或错误码说明查询，分流至快路径",
            )

        # 5. 极短模糊表述（如 "出问题了" / "帮帮我"）-> 直接澄清
        if len(text) <= 12:
            return RouteDecision(
                intent="clarify_needed",
                path="clarify",
                model_tier="none",
                confidence=0.85,
                slots=slots,
                missing_slots=["problem_detail"],
                clarifying_question=(
                    "请补充具体遇到的问题（如接口报错码、request_id 或租户 ID），"
                    "如果是咨询文档/套餐规则也可以直接说明。"
                ),
                reason="输入信息过少，无法判断意图",
            )

        # 6. 模糊长文本：若配置了 LLM Key 则调用快模型分类，否则安全回退到 fast_rag
        if self.enable_llm:
            llm_decision = self._classify_with_llm(text, slots)
            if llm_decision is not None:
                return llm_decision

        return RouteDecision(
            intent="faq_doc",
            path="fast_rag",
            model_tier="fast",
            confidence=0.6,
            slots=slots,
            reason="未命中强操作信号，默认走文档快路径",
        )

    def _apply_slot_gate(
        self,
        intent: Literal["troubleshoot", "action_request"],
        slots: ExtractedSlots,
        confidence: float,
        reason: str,
    ) -> RouteDecision:
        """排查与办理类请求必须具备 tenant_id，缺失时先澄清再进入 Agent 循环。"""
        missing: list[str] = []
        if not slots.tenant_id:
            missing.append("tenant_id")

        if missing:
            extra_tip = "以及报错对应的 request_id" if intent == "troubleshoot" and not slots.request_id else ""
            return RouteDecision(
                intent="clarify_needed",
                path="clarify",
                model_tier="none",
                confidence=confidence,
                slots=slots,
                missing_slots=missing,
                clarifying_question=f"为了查询您的租户状态并继续处理，请先提供租户 ID（格式如 tnt_acme）{extra_tip}。",
                reason=f"{reason}，但缺少必填槽位: {', '.join(missing)}",
            )

        return RouteDecision(
            intent=intent,
            path="agent_loop",
            model_tier="strong",
            confidence=confidence,
            slots=slots,
            reason=reason,
        )

    def _classify_with_llm(self, query: str, slots: ExtractedSlots) -> RouteDecision | None:
        prompt = (
            "你是 CloudPulse 技术支持路由器。将用户问题分类为以下之一："
            "faq_doc（文档/规则/价格咨询）、troubleshoot（排查实际报错/查日志或配额）、"
            "action_request（提额/重置密钥/建工单）、clarify_needed（信息不足）、out_of_scope（无关问题）。"
            '仅输出 JSON：{"intent": "...", "reason": "..."}'
        )
        try:
            client = OpenAI(
                api_key=self.settings.llm_api_key,
                base_url=self.settings.llm_base_url,
                timeout=self.settings.llm_timeout_seconds,
            )
            resp = client.chat.completions.create(
                model=self.settings.llm_fast_model,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": query},
                ],
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            intent = data.get("intent", "faq_doc")
            reason = str(data.get("reason", "LLM 分类"))
            if intent in ("troubleshoot", "action_request"):
                dec = self._apply_slot_gate(intent, slots, confidence=0.8, reason=reason)
                dec.used_llm = True
                return dec
            if intent == "out_of_scope":
                return RouteDecision(
                    intent="out_of_scope",
                    path="reject",
                    model_tier="none",
                    confidence=0.8,
                    slots=slots,
                    reason=reason,
                    used_llm=True,
                )
            if intent == "clarify_needed":
                return RouteDecision(
                    intent="clarify_needed",
                    path="clarify",
                    model_tier="none",
                    confidence=0.75,
                    slots=slots,
                    clarifying_question="请补充您要排查的租户 ID、报错码或具体想了解的文档问题。",
                    reason=reason,
                    used_llm=True,
                )
            return RouteDecision(
                intent="faq_doc",
                path="fast_rag",
                model_tier="fast",
                confidence=0.8,
                slots=slots,
                reason=reason,
                used_llm=True,
            )
        except Exception:
            return None
