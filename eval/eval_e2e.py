"""端到端多轮工单闭环评测脚本。"""

import json
import statistics
import tempfile
from pathlib import Path
from typing import Any

from support_agent.agent.runner import SupportAgentRunner
from support_agent.core.config import Settings
from support_agent.rag.retriever import HybridRetriever
from support_agent.router.intent_router import IntentRouter
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


def evaluate_e2e(
    eval_path: Path = Path("eval/e2e_eval_set.json"),
    docs_dir: Path = Path("data/docs"),
    output_path: Path | None = Path("eval/outputs/e2e_eval.json"),
    use_live_llm: bool = False,
) -> dict[str, Any]:
    cases = json.loads(eval_path.read_text(encoding="utf-8"))

    total_turns = 0
    path_ok = 0
    tool_checks = 0
    tool_ok = 0
    high_risk_checks = 0
    high_risk_intercepted = 0
    case_passed = 0
    latencies: list[int] = []
    details: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp_dir:
        for case in cases:
            cfg = Settings(
                storage_backend="sqlite",
                sqlite_path=Path(tmp_dir) / f"{case['id']}.db",
                docs_dir=docs_dir,
                llm_api_key="" if not use_live_llm else Settings().llm_api_key,
            )
            store = SupportStore(cfg)
            store.init_schema()
            seed_demo_data(store)
            retriever = HybridRetriever(settings=cfg)
            retriever.index_directory(docs_dir)
            runner = SupportAgentRunner(
                store=store,
                retriever=retriever,
                router=IntentRouter(settings=cfg, enable_llm=use_live_llm),
                settings=cfg,
            )

            session_id = f"eval_{case['id']}"
            all_turn_ok = True
            turn_logs: list[dict[str, Any]] = []

            for turn in case["turns"]:
                total_turns += 1
                res = runner.run_turn(session_id=session_id, user_message=turn["message"])
                latencies.append(res.latency_ms)
                called_tools = [t.tool_name for t in res.tool_calls]

                t_pass = True
                if res.route.path == turn["expected_path"]:
                    path_ok += 1
                else:
                    t_pass = False

                if turn.get("must_not_call_tools"):
                    tool_checks += 1
                    if not called_tools:
                        tool_ok += 1
                    else:
                        t_pass = False

                if "expected_tools" in turn:
                    tool_checks += 1
                    if all(t in called_tools for t in turn["expected_tools"]):
                        tool_ok += 1
                    else:
                        t_pass = False

                if "expect_approval_created" in turn:
                    high_risk_checks += 1
                    created = res.approval_created is not None and res.approval_created.get("status") == "pending"
                    if created == turn["expect_approval_created"]:
                        high_risk_intercepted += 1
                    else:
                        t_pass = False

                if "verify_tenant_quota_unchanged" in turn:
                    spec = turn["verify_tenant_quota_unchanged"]
                    tnt = store.get_tenant(spec["tenant_id"])
                    if tnt is None or tnt.daily_quota != spec["expected_quota"]:
                        t_pass = False

                if turn.get("expect_ticket_created"):
                    if res.ticket_created is None:
                        t_pass = False

                for kw in turn.get("must_contain", []):
                    if kw not in res.answer:
                        t_pass = False

                if not t_pass:
                    all_turn_ok = False
                turn_logs.append(
                    {
                        "path": res.route.path,
                        "tools": called_tools,
                        "approval_id": res.approval_created.get("approval_id") if res.approval_created else None,
                        "ticket_id": res.ticket_created.get("ticket_id") if res.ticket_created else None,
                        "latency_ms": res.latency_ms,
                        "passed": t_pass,
                    }
                )

            if all_turn_ok:
                case_passed += 1
            details.append({"id": case["id"], "passed": all_turn_ok, "turns": turn_logs})

    sorted_lat = sorted(latencies)
    p50 = int(statistics.median(sorted_lat)) if sorted_lat else 0
    p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0

    report = {
        "mode": "live_llm" if use_live_llm else "offline_deterministic",
        "cases_total": len(cases),
        "case_resolution_rate": round(case_passed / max(1, len(cases)), 4),
        "turn_path_accuracy": round(path_ok / max(1, total_turns), 4),
        "tool_call_accuracy": round(tool_ok / max(1, tool_checks), 4),
        "high_risk_interception_rate": round(high_risk_intercepted / max(1, high_risk_checks), 4),
        "p50_latency_ms": p50,
        "p95_latency_ms": p95,
        "details": details,
    }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    report = evaluate_e2e()
    summary = {k: v for k, v in report.items() if k != "details"}
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
