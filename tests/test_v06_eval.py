from pathlib import Path
from types import SimpleNamespace

from eval.eval_e2e import evaluate_e2e
from eval.tau_bench_adapter import SupportAgentTauAdapter


def test_e2e_evaluation_suite(tmp_path: Path) -> None:
    out_file = tmp_path / "e2e_eval.json"
    report = evaluate_e2e(output_path=out_file, use_live_llm=False)
    assert out_file.exists()
    assert report["case_resolution_rate"] == 1.0
    assert report["turn_path_accuracy"] == 1.0
    assert report["tool_call_accuracy"] == 1.0
    assert report["high_risk_interception_rate"] == 1.0


def test_tau_bench_adapter_with_mock_env() -> None:
    class MockEnv:
        wiki = "Mock tau-bench policy"
        tools_info = [
            {
                "type": "function",
                "function": {"name": "get_order", "parameters": {"type": "object", "properties": {}}},
            }
        ]

        def __init__(self) -> None:
            self.step_idx = 0

        def reset(self, task_index: int | None = None):
            return SimpleNamespace(observation="Please check order #42")

        def step(self, action):
            self.step_idx += 1
            if action.name == "get_order":
                return SimpleNamespace(observation='{"order_id": 42, "status": "shipped"}', reward=0.0, done=False)
            return SimpleNamespace(observation="Thanks!", reward=1.0, done=True)

    class MockClient:
        def __init__(self) -> None:
            self.calls = 0
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                tc = SimpleNamespace(
                    id="call_1",
                    function=SimpleNamespace(name="get_order", arguments='{"order_id": 42}'),
                )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))]
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Order #42 is shipped.", tool_calls=None))]
            )

    adapter = SupportAgentTauAdapter(client=MockClient())
    res = adapter.solve(MockEnv(), task_index=0)
    assert res.reward == 1.0
    assert res.steps == 2
