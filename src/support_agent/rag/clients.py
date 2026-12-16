import hashlib
import math
import re
from typing import Protocol

import httpx
import numpy as np

from support_agent.core.config import Settings

ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_/\-\.]{2,}")
ERROR_CODE_RE = re.compile(r"\bERR_[A-Z0-9_]+\b")


class EmbeddingClient(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class RerankClient(Protocol):
    def rerank(self, query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]: ...


class OpenAICompatibleEmbeddingClient:
    """兼容 OpenAI / 硅基流动 / 通义百炼的 Embedding API 客户端。"""

    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 30.0) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        url = f"{self.base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {"model": self.model, "input": texts}
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()["data"]
        data.sort(key=lambda item: item["index"])
        return [item["embedding"] for item in data]


class HashEmbeddingClient:
    """本地确定性哈希特征向量（仅用于离线单测与无 API Key 时的降级运行）。"""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        lower = text.lower()
        # 字符 2-gram（覆盖中文）+ ASCII 词项
        tokens = [lower[i : i + 2] for i in range(max(0, len(lower) - 1))]
        tokens.extend(ASCII_TOKEN_RE.findall(lower))
        for tok in tokens:
            h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
            vec[h % self.dim] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec.tolist()

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class ApiRerankClient:
    """兼容硅基流动 / Jina / Cohere /rerank 协议的重排客户端。"""

    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 30.0) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
        if not documents:
            return []
        url = f"{self.base_url}/rerank"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n": min(top_n, len(documents)),
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            results = resp.json()["results"]
        return [(int(r["index"]), float(r["relevance_score"])) for r in results]


class LexicalBoostRerankClient:
    """无 Rerank API Key 时的轻量重排降级：结合报错码精确命中与词项覆盖率打分。"""

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
        q_codes = set(ERROR_CODE_RE.findall(query))
        q_ascii = {t.lower() for t in ASCII_TOKEN_RE.findall(query)}
        q_chars = {query[i : i + 2] for i in range(max(0, len(query) - 1)) if query[i : i + 2].strip()}

        scored: list[tuple[int, float]] = []
        for idx, doc in enumerate(documents):
            doc_lower = doc.lower()
            code_hits = sum(1 for c in q_codes if c in doc)
            ascii_hits = sum(1 for t in q_ascii if t in doc_lower)
            char_hits = sum(1 for bg in q_chars if bg in doc)
            char_ratio = char_hits / max(1, len(q_chars))
            score = code_hits * 3.0 + ascii_hits * 0.6 + char_ratio * 1.5
            # 轻微偏好精炼且信息密度高的片段
            score = score / math.log2(max(4, len(doc) // 40 + 3))
            scored.append((idx, round(score, 6)))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_n]


def build_embedding_client(settings: Settings) -> EmbeddingClient:
    if settings.embedding_api_key:
        return OpenAICompatibleEmbeddingClient(
            api_key=settings.embedding_api_key,
            base_url=settings.embedding_base_url,
            model=settings.embedding_model,
        )
    return HashEmbeddingClient(dim=256)


def build_rerank_client(settings: Settings) -> RerankClient:
    if settings.rerank_api_key:
        return ApiRerankClient(
            api_key=settings.rerank_api_key,
            base_url=settings.rerank_base_url,
            model=settings.rerank_model,
        )
    return LexicalBoostRerankClient()
