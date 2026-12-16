"""意图识别与分流路由评测脚本。"""

import json
from pathlib import Path

from support_agent.core.config import get_settings
from support_agent.router.intent_router import IntentRouter


def evaluate_router(
    eval_path: Path = Path("eval/router_eval_set.json"),
    output_path: Path | None = Path("eval/outputs/router_eval.json"),
    enable_llm: bool = False,
) -> dict[str, float]:
    router = IntentRouter(settings=get_settings(), enable_llm=enable_llm)
    cases = json.loads(eval_path.read_text(encoding="utf-8"))

    path_correct = 0
    clarify_total = 0
    clarify_hit = 0
    fast_or_bypass = 0

    for case in cases:
        dec = router.route(case["query"], session_tenant_id=case.get("session_tenant_id"))
        if dec.path == case["expected_path"]:
            path_correct += 1
        if case["expected_path"] == "clarify":
            clarify_total += 1
            if dec.path == "clarify":
                clarify_hit += 1
        if dec.path in ("fast_rag", "clarify", "reject"):
            fast_or_bypass += 1

    n = max(1, len(cases))
    metrics = {
        "total": len(cases),
        "path_accuracy": round(path_correct / n, 4),
        "clarify_recall": round(clarify_hit / max(1, clarify_total), 4),
        "non_agent_offload_rate": round(fast_or_bypass / n, 4),
    }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics


def main() -> None:
    metrics = evaluate_router()
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
