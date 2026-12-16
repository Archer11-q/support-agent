"""RAG 检索层四模式对照评测：vector vs bm25 vs hybrid(RRF) vs hybrid_rerank。"""

import json
import math
from pathlib import Path

from support_agent.core.config import get_settings
from support_agent.rag.retriever import HybridRetriever, SearchMode

MODES: list[SearchMode] = ["vector", "bm25", "hybrid", "hybrid_rerank"]


def evaluate_rag(
    eval_path: Path = Path("eval/rag_eval_set.json"),
    docs_dir: Path | None = None,
    output_path: Path | None = Path("eval/outputs/rag_eval.json"),
) -> dict[str, dict[str, float]]:
    settings = get_settings()
    retriever = HybridRetriever(settings=settings)
    retriever.index_directory(docs_dir or settings.docs_dir)

    cases = json.loads(eval_path.read_text(encoding="utf-8"))
    summary: dict[str, dict[str, float]] = {}

    for mode in MODES:
        r1 = r3 = r5 = 0
        mrr_sum = 0.0
        ndcg5_sum = 0.0

        for case in cases:
            hits = retriever.search(case["query"], top_k=5, mode=mode)
            first_hit_rank: int | None = None
            for rank, hit in enumerate(hits, start=1):
                if (
                    hit.source_file == case["expected_file"]
                    and case["must_contain"] in hit.content
                ):
                    first_hit_rank = rank
                    break

            if first_hit_rank is not None:
                if first_hit_rank <= 1:
                    r1 += 1
                if first_hit_rank <= 3:
                    r3 += 1
                if first_hit_rank <= 5:
                    r5 += 1
                    ndcg5_sum += 1.0 / math.log2(first_hit_rank + 1)
                mrr_sum += 1.0 / first_hit_rank

        n = max(1, len(cases))
        summary[mode] = {
            "total": len(cases),
            "recall@1": round(r1 / n, 4),
            "recall@3": round(r3 / n, 4),
            "recall@5": round(r5 / n, 4),
            "mrr": round(mrr_sum / n, 4),
            "ndcg@5": round(ndcg5_sum / n, 4),
        }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(
                {
                    "embedding_backend": retriever.embedding_client.__class__.__name__,
                    "rerank_backend": retriever.rerank_client.__class__.__name__,
                    "metrics": summary,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return summary


def main() -> None:
    metrics = evaluate_rag()
    print("| Mode | Recall@1 | Recall@3 | Recall@5 | MRR | NDCG@5 |")
    print("| --- | --- | --- | --- | --- | --- |")
    for mode, m in metrics.items():
        print(
            f"| {mode} | {m['recall@1']:.4f} | {m['recall@3']:.4f} "
            f"| {m['recall@5']:.4f} | {m['mrr']:.4f} | {m['ndcg@5']:.4f} |"
        )


if __name__ == "__main__":
    main()
