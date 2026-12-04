"""Embedding provider used by persistent memory retrieval."""

from __future__ import annotations

import os
import re
from typing import Protocol

import httpx


def _normalize_openai_base_url(base_url: str) -> str:
    stripped = base_url.strip().rstrip("/")
    if stripped and not re.search(r"/v\d+$", stripped):
        stripped += "/v1"
    return stripped


class EmbeddingProvider(Protocol):
    def embed(self, text: str) -> list[float]: ...

    def embed_many(self, texts: list[str]) -> list[list[float]]: ...


class OpenAIEmbeddingProvider:
    """Small OpenAI-compatible /embeddings client (no SDK dependency)."""

    def __init__(self, *, base_url: str, api_key: str, model: str) -> None:
        self.base_url = _normalize_openai_base_url(base_url)
        self.api_key = api_key
        self.model = model

    def embed(self, text: str) -> list[float]:
        return self.embed_many([text])[0]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        response = httpx.post(
            f"{self.base_url}/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": texts},
            timeout=15.0,
        )
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError as exc:
            # 200 + 非 JSON（代理错误页）：给出可诊断的错误，调用方会回退哈希向量
            raise ValueError(
                f"embedding endpoint returned a non-JSON body: {response.text[:200]}"
            ) from exc
        rows = sorted(data["data"], key=lambda item: int(item.get("index", 0)))
        return [[float(value) for value in row["embedding"]] for row in rows]


def embedding_provider_from_env() -> EmbeddingProvider | None:
    """Build the configured real-vector provider; absent config means lexical fallback."""
    model = os.getenv("RA_EMBEDDING_MODEL", "").strip()
    if not model:
        return None
    base = (os.getenv("RA_EMBEDDING_BASE_URL") or os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1").strip()
    key = (os.getenv("RA_EMBEDDING_API_KEY") or os.getenv("LLM_API_KEY") or "").strip()
    if not key:
        return None
    return OpenAIEmbeddingProvider(base_url=base, api_key=key, model=model)
