import io
import json

import pytest

from app.embeddings import DIMENSIONS, TitanEmbedder


class Bedrock:
    def __init__(self, size: int = DIMENSIONS):
        self.size = size
        self.calls: list[dict] = []

    def invoke_model(self, *, modelId, body, contentType, accept):  # noqa: N803 (boto3 names)
        request = json.loads(body)
        self.calls.append(request)
        vector = [float(len(request["inputText"]))] * self.size
        return {"body": io.BytesIO(json.dumps({"embedding": vector}).encode())}


def test_vectors_come_back_in_input_order():
    client = Bedrock()
    vectors = TitanEmbedder("titan", client).embed(["a", "bbb", "cc"])
    assert [vector[0] for vector in vectors] == [1.0, 3.0, 2.0]
    assert client.calls[0]["dimensions"] == DIMENSIONS and client.calls[0]["normalize"] is True


def test_wrong_vector_size_is_rejected():
    with pytest.raises(ValueError, match="dimensions"):
        TitanEmbedder("titan", Bedrock(size=3)).embed(["a"])
