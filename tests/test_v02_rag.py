from pathlib import Path

from fastapi.testclient import TestClient

from eval.eval_rag import evaluate_rag
from support_agent.api.app import create_app
from support_agent.core.config import Settings
from support_agent.rag.chunker import chunk_markdown, load_and_chunk_dir
from support_agent.rag.clients import HashEmbeddingClient, LexicalBoostRerankClient
from support_agent.rag.retriever import HybridRetriever, tokenize_for_bm25


def test_table_aware_chunking_preserves_headers() -> None:
    md = """# 测试文档

## 1. 错误码表

| 错误码 | HTTP | 说明 |
| --- | --- | --- |
| `ERR_A_001` | 400 | 这是第一条较长的错误说明文本 |
| `ERR_B_002` | 401 | 这是第二条较长的错误说明文本 |
| `ERR_C_003` | 429 | 这是第三条较长的错误说明文本 |
"""
    chunks = chunk_markdown(md, source_file="sample.md", max_chars=90)
    assert len(chunks) >= 2
    for c in chunks:
        assert c.chunk_type == "table"
        assert "| 错误码 | HTTP | 说明 |" in c.content


def test_tokenizer_keeps_error_codes_and_paths() -> None:
    tokens = tokenize_for_bm25("接口 /v2/events/ingest 报 ERR_QUOTA_429")
    assert "err_quota_429" in tokens
    assert "/v2/events/ingest" in tokens


def test_hybrid_retriever_modes_on_corpus() -> None:
    chunks = load_and_chunk_dir(Path("data/docs"))
    assert len(chunks) >= 10

    retriever = HybridRetriever(
        embedding_client=HashEmbeddingClient(dim=256),
        rerank_client=LexicalBoostRerankClient(),
    )
    retriever.index_chunks(chunks)

    for mode in ("vector", "bm25", "hybrid", "hybrid_rerank"):
        hits = retriever.search("ERR_QUOTA_429 什么时候重置", top_k=3, mode=mode)
        assert len(hits) == 3
        assert any("ERR_QUOTA_429" in h.content for h in hits)


def test_eval_rag_script(tmp_path: Path) -> None:
    out_file = tmp_path / "rag_eval.json"
    metrics = evaluate_rag(output_path=out_file)
    assert out_file.exists()
    assert metrics["hybrid_rerank"]["recall@3"] >= 0.8


def test_api_rag_search(tmp_path: Path) -> None:
    cfg = Settings(
        storage_backend="sqlite",
        sqlite_path=tmp_path / "rag_api.db",
        docs_dir=Path("data/docs"),
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/rag/search", params={"q": "ERR_WEBHOOK_TIMEOUT_504", "top_k": 3})
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 3
        assert "ERR_WEBHOOK_TIMEOUT_504" in items[0]["content"]
