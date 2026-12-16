"""τ-bench (tau-bench) 外部多轮工具执行基准适配器。

兼容 tau-bench Env 协议（env.reset / env.step / env.tools_info / env.wiki），
将本项目的 ContextManager（历史压缩 + 工具输出裁剪）与 OpenAI Function Calling 循环接入外部基准评测。
"""

import json
from dataclasses import dataclass
from typing import Any, Protocol

from openai import OpenAI

from support_agent.context.manager import ContextManager
from support_agent.core.config import Settings, get_settings


class TauBenchEnv(Protocol):
    tools_info: list[dict[str, Any]]
    wiki: str

    def reset(self, task_index: int | None = None) -> Any: ...
    def step(self, action: Any) -> Any: ...


@dataclass
class TauAction:
    name: str
    kwargs: dict[str, Any]


@dataclass
class TauSolveResult:
    reward: float
    steps: int
    compacted_count: int
    trimmed_tool_outputs: int
    messages: list[dict[str, Any]]


class SupportAgentTauAdapter:
    """将 support-agent 的上下文管理与工具执行循环适配至 tau-bench 评测接口。"""

    def __init__(
        self,
        settings: Settings | None = None,
        max_steps: int = 12,
        client: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.max_steps = max_steps
        self.context_manager = ContextManager(
            max_tokens=self.settings.context_max_tokens,
            compact_trigger_tokens=self.settings.context_compact_trigger_tokens,
        )
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        return OpenAI(
            api_key=self.settings.llm_api_key,
            base_url=self.settings.llm_base_url,
            timeout=self.settings.llm_timeout_seconds,
        )

    def solve(self, env: TauBenchEnv, task_index: int | None = None) -> TauSolveResult:
        reset_res = env.reset(task_index=task_index)
        obs = getattr(reset_res, "observation", str(reset_res))

        system_prompt = getattr(env, "wiki", "You are a helpful support agent.")
        history: list[dict[str, Any]] = [{"role": "user", "content": obs}]
        summary = ""
        compacted_count = 0
        trimmed_count = 0
        reward = 0.0

        client = self._get_client()

        for step in range(1, self.max_steps + 1):
            recent, summary, stats = self.context_manager.compact_history(history, summary)
            if stats.compacted:
                compacted_count += 1

            prompt_msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            if summary:
                prompt_msgs.append({"role": "system", "content": f"Conversation Summary:\n{summary}"})
            prompt_msgs.extend(recent)

            resp = client.chat.completions.create(
                model=self.settings.llm_strong_model,
                messages=prompt_msgs,
                tools=getattr(env, "tools_info", None),
                temperature=0.0,
            )
            msg = resp.choices[0].message

            if getattr(msg, "tool_calls", None):
                tc = msg.tool_calls[0]
                fn_name = tc.function.name
                kwargs = json.loads(tc.function.arguments or "{}")
                step_res = env.step(TauAction(name=fn_name, kwargs=kwargs))
                tool_obs = getattr(step_res, "observation", str(step_res))
                trimmed_str, was_trimmed = self.context_manager.trim_tool_output(
                    fn_name, {"observation": tool_obs}
                )
                if was_trimmed:
                    trimmed_count += 1
                history.append({"role": "assistant", "content": f"[call {fn_name}] {kwargs}"})
                history.append({"role": "tool", "content": trimmed_str})
            else:
                text = (msg.content or "").strip()
                step_res = env.step(TauAction(name="respond", kwargs={"content": text}))
                history.append({"role": "assistant", "content": text})
                history.append({"role": "user", "content": getattr(step_res, "observation", "")})

            reward = float(getattr(step_res, "reward", 0.0))
            if getattr(step_res, "done", False):
                return TauSolveResult(
                    reward=reward,
                    steps=step,
                    compacted_count=compacted_count,
                    trimmed_tool_outputs=trimmed_count,
                    messages=history,
                )

        return TauSolveResult(
            reward=reward,
            steps=self.max_steps,
            compacted_count=compacted_count,
            trimmed_tool_outputs=trimmed_count,
            messages=history,
        )
