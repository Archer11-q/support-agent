import re
from pathlib import Path
from typing import Literal

import jieba
import numpy as np
from pydantic import BaseModel
from rank_bm25 import BM25Okapi

from support_agent.core.config import Settings, get_settings
from support_agent.rag.chunker import DocChunk, load_and_chunk_dir
from support_agent.rag.clients import (
    EmbeddingClient,
    RerankClient,
    build_embedding_client,
    build_rerank_client,
)

jieba.setLogLevel(20)

ASCII_SPECIAL_RE = re.compile(r"[A-Za-z0-9_/\-\.]{2,}")

SearchMode = Literal["vector", "bm25", "hybrid", "hybrid_rerank"]


class RetrievedChunk(BaseModel):
    chunk_id: str
    source_file: str
    section_title: str
    chunk_type: str
    content: str
    score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None
    rerank_score: float | None = None


def tokenize_for_bm25(text: str) -> list[str]:
    """中英文混合分词：保留完整错误码与 API 路径，同时对中文做 jieba 切词。"""
    special_tokens = [tok.lower() for tok in ASCII_SPECIAL_RE.findall(text)]
    jieba_tokens = [tok.strip().lower() for tok in jieba.cut_for_search(text) if tok.strip()]
    return jieba_tokens + special_tokens


class HybridRetriever:
    """支持纯向量、BM25、RRF 混合检索与 Reranker 的统一检索引擎。"""

    def __init__(
        self,
        embedding_client: EmbeddingClient | None = None,
        rerank_client: RerankClient | None = None,
        settings: Settings | None = None,
        rrf_k: int = 60,
    ) -> None:
        self.settings = settings or get_settings()
        self.embedding_client = embedding_client or build_embedding_client(self.settings)
        self.rerank_client = rerank_client or build_rerank_client(self.settings)
        self.rrf_k = rrf_k

        self.chunks: list[DocChunk] = []
        self._bm25: BM25Okapi | None = None
        self._matrix: np.ndarray | None = None

    def index_chunks(self, chunks: list[DocChunk]) -> int:
        self.chunks = list(chunks)
        if not self.chunks:
            self._bm25 = None
            self._matrix = None
            return 0

        tokenized_corpus = [tokenize_for_bm25(c.content) for c in self.chunks]
        self._bm25 = BM25Okapi(tokenized_corpus)

        vectors = self.embedding_client.embed([c.content for c in self.chunks])
        mat = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        self._matrix = mat / norms
        return len(self.chunks)

    def index_directory(self, docs_dir: Path | None = None) -> int:
        target_dir = docs_dir or self.settings.docs_dir
        chunks = load_and_chunk_dir(target_dir)
        return self.index_chunks(chunks)

    def _bm25_scores(self, query: str) -> list[tuple[int, float]]:
        assert self._bm25 is not None
        scores = self._bm25.get_scores(tokenize_for_bm25(query))
        ranked = sorted(enumerate(scores.tolist()), key=lambda x: x[1], reverse=True)
        return ranked

    def _vector_scores(self, query: str) -> list[tuple[int, float]]:
        assert self._matrix is not None
        q_vec = np.asarray(self.embedding_client.embed([query])[0], dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 0:
            q_vec = q_vec / q_norm
        sims = (self._matrix @ q_vec).tolist()
        ranked = sorted(enumerate(sims), key=lambda x: x[1], reverse=True)
        return ranked

    def search(
        self,
        query: str,
        top_k: int = 5,
        mode: SearchMode = "hybrid_rerank",
        candidate_k: int = 12,
    ) -> list[RetrievedChunk]:
        if not self.chunks or self._bm25 is None or self._matrix is None:
            return []

        bm25_ranked = self._bm25_scores(query)
        vec_ranked = self._vector_scores(query)

        bm25_rank_map = {idx: rank + 1 for rank, (idx, _) in enumerate(bm25_ranked)}
        vec_rank_map = {idx: rank + 1 for rank, (idx, _) in enumerate(vec_ranked)}

        if mode == "bm25":
            selected = bm25_ranked[:top_k]
            return [self._to_result(idx, score, bm25_rank_map, vec_rank_map) for idx, score in selected]

        if mode == "vector":
            selected = vec_ranked[:top_k]
            return [self._to_result(idx, score, bm25_rank_map, vec_rank_map) for idx, score in selected]

        # RRF 融合
        rrf_scores: dict[int, float] = {}
        for idx, _ in bm25_ranked[:candidate_k]:
            rrf_scores[idx] = rrf_scores.get(idx, 0.0) + 1.0 / (self.rrf_k + bm25_rank_map[idx])
        for idx, _ in vec_ranked[:candidate_k]:
            rrf_scores[idx] = rrf_scores.get(idx, 0.0) + 1.0 / (self.rrf_k + vec_rank_map[idx])

        fused = sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)

        if mode == "hybrid":
            return [
                self._to_result(idx, score, bm25_rank_map, vec_rank_map)
                for idx, score in fused[:top_k]
            ]

        # hybrid_rerank
        cand_indices = [idx for idx, _ in fused[:candidate_k]]
        cand_docs = [self.chunks[idx].content for idx in cand_indices]
        reranked = self.rerank_client.rerank(query, cand_docs, top_n=top_k)
        results: list[RetrievedChunk] = []
        for local_idx, r_score in reranked:
            global_idx = cand_indices[local_idx]
            results.append(
                self._to_result(
                    global_idx,
                    r_score,
                    bm25_rank_map,
                    vec_rank_map,
                    rerank_score=r_score,
                )
            )
        return results

    def _to_result(
        self,
        idx: int,
        score: float,
        bm25_rank_map: dict[int, int],
        vec_rank_map: dict[int, int],
        rerank_score: float | None = None,
    ) -> RetrievedChunk:
        chunk = self.chunks[idx]
        return RetrievedChunk(
            chunk_id=chunk.chunk_id,
            source_file=chunk.source_file,
            section_title=chunk.section_title,
            chunk_type=chunk.chunk_type,
            content=chunk.content,
            score=round(float(score), 6),
            bm25_rank=bm25_rank_map.get(idx),
            vector_rank=vec_rank_map.get(idx),
            rerank_score=round(float(rerank_score), 6) if rerank_score is not None else None,
        )
