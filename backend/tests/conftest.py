"""Shared test setup: no real embedding model, no live Gemini."""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
if not os.environ.get("GEMINI_API_KEY", "").strip():
    os.environ["GEMINI_API_KEY"] = "test-key"

# Importing rag.embedding_service loads SentenceTransformer (slow, downloads
# weights). Unit tests never need it, so register a lightweight stand-in.
_stub = types.ModuleType("rag.embedding_service")
_stub.model = types.SimpleNamespace(
    encode=lambda q: types.SimpleNamespace(tolist=lambda: [0.0])
)
_stub.generate_embeddings = lambda chunks: [[0.0] for _ in chunks]
sys.modules.setdefault("rag.embedding_service", _stub)


class ScriptedLLM:
    """Stands in for nodes.generate_json: returns queued responses per schema."""

    def __init__(self):
        self.queues = {}
        self.calls = []  # (schema name, prompt)

    def add(self, schema, *responses):
        self.queues.setdefault(schema, []).extend(responses)

    def count(self, schema):
        return sum(1 for name, _ in self.calls if name == schema.__name__)

    def __call__(self, prompt, schema):
        self.calls.append((schema.__name__, prompt))
        queue = self.queues.get(schema)
        assert queue, f"unexpected {schema.__name__} call"
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeRetriever:
    """Stands in for nodes.retrieve_context: one result list per call."""

    def __init__(self, *results):
        self.results = list(results)
        self.queries = []

    def __call__(self, query, k=3, source=None):
        self.queries.append((query, k))
        assert self.results, "unexpected retrieval call"
        return self.results.pop(0)


def chunk(text, source="doc.pdf", distance=0.5):
    return {"text": text, "source": source, "distance": distance}


@pytest.fixture()
def graph_env(monkeypatch):
    """Fresh graph cache plus scripted LLM; retriever/answer set per test."""
    from agent import graph, nodes

    monkeypatch.setattr(graph, "_graph", None)
    llm = ScriptedLLM()
    monkeypatch.setattr(nodes, "generate_json", llm)
    return llm, nodes, graph
