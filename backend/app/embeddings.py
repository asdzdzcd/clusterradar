"""Turn text into vectors with Amazon Titan Text Embeddings V2 on Bedrock."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from .config import Settings

DIMENSIONS = 1024  # must match chunks.embedding in schema.sql
PARALLEL_CALLS = 4  # Titan takes one text per call


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def vector_literal(vector: list[float]) -> str:
    """A vector as pgvector text input; cast it with ::vector."""
    return f"[{','.join(map(str, vector))}]"


def passage_text(section: str, content: str) -> str:
    """What is embedded for a passage: its section heading gives the vector context."""
    return f"{section}\n{content}".strip()


class TitanEmbedder:
    def __init__(self, model: str, client: Any):
        self.model = model
        self._client = client

    def _embed_one(self, text: str) -> list[float]:
        response = self._client.invoke_model(
            modelId=self.model,
            body=json.dumps({"inputText": text, "dimensions": DIMENSIONS, "normalize": True}),
            contentType="application/json",
            accept="application/json",
        )
        vector = json.loads(response["body"].read())["embedding"]
        if len(vector) != DIMENSIONS:
            raise ValueError(f"{self.model} returned {len(vector)} dimensions, expected {DIMENSIONS}")
        return vector

    def embed(self, texts: list[str]) -> list[list[float]]:
        with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
            return list(pool.map(self._embed_one, texts))


def get_embedder(settings: Settings) -> Embedder | None:
    """None when no model is configured: text is still stored and keyword search works."""
    if not settings.embedding_model_id:
        return None
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "bedrock-runtime",
        region_name=settings.embedding_region or None,
        config=Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 4, "mode": "adaptive"}),
    )
    return TitanEmbedder(settings.embedding_model_id, client)
