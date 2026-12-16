import json
import re
from typing import Any

import tiktoken
from pydantic import BaseModel

KEY_ID_RE = re.compile(r"\b(?:tnt_[a-zA-Z0-9_]+|req_[a-zA-Z0-9_]+|ERR_[A-Z0-9_]+|TKT-[A-Z0-9]+|apr_[a-zA-Z0-9]+)\b")


class ContextStats(BaseModel):
    tokens_before: int
    tokens_after: int
    compacted: bool = False
    tool_outputs_trimmed: int = 0
    saved_tokens: int = 0


class ContextManager:
    """管理多轮会话上下文窗口：保持系统前缀稳定（利于 Prompt Caching）、裁剪超长工具日志、压缩早期历史。"""

    def __init__(
        self,
        max_tokens: int = 6000,
        compact_trigger_tokens: int = 4200,
        keep_recent_turns: int = 4,
    ) -> None:
        self.max_tokens = max_tokens
        self.compact_trigger_tokens = compact_trigger_tokens
        self.keep_recent_turns = keep_recent_turns
        self._enc = tiktoken.get_encoding("cl100k_base")

    def count_tokens(self, text: str) -> int:
        return len(self._enc.encode(text or ""))

    def count_messages_tokens(self, messages: list[dict[str, Any]]) -> int:
        total = 0
        for m in messages:
            total += 4 + self.count_tokens(str(m.get("content", "")))
        return total

    def trim_tool_output(self, tool_name: str, result: dict[str, Any], max_tokens: int = 450) -> tuple[str, bool]:
        """将超长工具输出按结构精简，保留关键 ID、错误码与指标，防止日志撑爆上下文。"""
        raw = json.dumps(result, ensure_ascii=False)
        if self.count_tokens(raw) <= max_tokens:
            return raw, False

        compact_obj: dict[str, Any]
        if tool_name == "query_api_logs" and "logs" in result:
            slim_logs = [
                {
                    "request_id": item.get("request_id"),
                    "endpoint": item.get("endpoint"),
                    "http_status": item.get("http_status"),
                    "error_code": item.get("error_code"),
                    "latency_ms": item.get("latency_ms"),
                    "detail": item.get("detail"),
                }
                for item in result["logs"][:3]
            ]
            compact_obj = {
                "tenant_id": result.get("tenant_id"),
                "count": result.get("count"),
                "logs": slim_logs,
                "_trimmed": True,
            }
        elif tool_name == "search_knowledge_base" and "hits" in result:
            slim_hits = [
                {
                    "source_file": h.get("source_file"),
                    "section_title": h.get("section_title"),
                    "content": str(h.get("content", ""))[:400],
                }
                for h in result["hits"][:3]
            ]
            compact_obj = {"query": result.get("query"), "hits": slim_hits, "_trimmed": True}
        else:
            compact_obj = {"summary": raw[: max_tokens * 2], "_trimmed": True}

        return json.dumps(compact_obj, ensure_ascii=False), True

    def compact_history(
        self,
        history: list[dict[str, Any]],
        existing_summary: str = "",
    ) -> tuple[list[dict[str, Any]], str, ContextStats]:
        """当历史消息 Token 超过触发阈值时，将早期对话压缩为结构化摘要，仅保留近期若干轮原文。"""
        tokens_before = self.count_messages_tokens(history) + self.count_tokens(existing_summary)
        if tokens_before <= self.compact_trigger_tokens or len(history) <= self.keep_recent_turns:
            return (
                history,
                existing_summary,
                ContextStats(tokens_before=tokens_before, tokens_after=tokens_before, compacted=False),
            )

        older = history[: -self.keep_recent_turns]
        recent = history[-self.keep_recent_turns :]

        extracted_ids: set[str] = set(KEY_ID_RE.findall(existing_summary))
        snippets: list[str] = []
        for msg in older:
            content = str(msg.get("content", "")).strip()
            extracted_ids.update(KEY_ID_RE.findall(content))
            role = msg.get("role", "user")
            snippets.append(f"- {role}: {content[:80]}")

        parts: list[str] = []
        if existing_summary:
            parts.append(existing_summary.strip())
        if extracted_ids:
            parts.append(f"关键标识: {', '.join(sorted(extracted_ids))}")
        parts.append("早期对话要点:\n" + "\n".join(snippets[-6:]))
        new_summary = "\n".join(parts)

        # 控制摘要自身不超过预算的 25%
        max_summary_chars = max(300, self.max_tokens)
        if len(new_summary) > max_summary_chars:
            new_summary = new_summary[-max_summary_chars:]

        tokens_after = self.count_messages_tokens(recent) + self.count_tokens(new_summary)
        return (
            recent,
            new_summary,
            ContextStats(
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                compacted=True,
                saved_tokens=max(0, tokens_before - tokens_after),
            ),
        )
