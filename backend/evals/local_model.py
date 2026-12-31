"""A free embedding model that runs on this computer, for measuring search without paying for Bedrock.

Needs `pip install -r requirements-evals.txt`. The first run downloads about 640 MB.
It is not the model used in AWS, so its scores show what vectors add, not what Titan would score.
"""

from __future__ import annotations

import os

from app.embeddings import DIMENSIONS

LOCAL_MODEL = "mixedbread-ai/mxbai-embed-large-v1"  # 1024 dimensions, like chunks.embedding


class LocalEmbedder:
    model = LOCAL_MODEL

    def __init__(self) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(LOCAL_MODEL, cache_dir=os.environ.get("EVAL_MODEL_DIR"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = [vector.tolist() for vector in self._model.embed(texts)]
        if any(len(vector) != DIMENSIONS for vector in vectors):
            raise ValueError(f"{LOCAL_MODEL} did not return {DIMENSIONS} dimensions")
        return vectors
