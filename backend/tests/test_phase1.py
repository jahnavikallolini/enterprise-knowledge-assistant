"""Phase 1 tests. Run from backend/: python -m pytest tests -q"""
import os
import sys
import types
from unittest import mock

import pytest
from google.genai import errors
from pydantic import BaseModel

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture()
def stores(tmp_path, monkeypatch):
    """Real Chroma in a temp dir, so the repo's database is never touched."""
    monkeypatch.chdir(tmp_path)
    for m in ("rag.vector_store", "rag.retriever"):
        sys.modules.pop(m, None)
    import chromadb
    real = chromadb.PersistentClient
    # Chroma caches clients by path string; use an absolute path per test.
    monkeypatch.setattr(
        chromadb, "PersistentClient",
        lambda path: real(path=str(tmp_path / path)),
    )
    import importlib
    # `from rag import x` would reuse the stale package attribute.
    vector_store = importlib.import_module("rag.vector_store")
    retriever = importlib.import_module("rag.retriever")
    fake_model = types.SimpleNamespace(
        encode=lambda q: types.SimpleNamespace(tolist=lambda: [1.0, 0.0])
    )
    monkeypatch.setattr(retriever, "model", fake_model)
    vector_store.store_documents("a.pdf", ["alpha", "beta"], [[1.0, 0.0], [0.0, 1.0]])
    vector_store.store_documents("b.pdf", ["gamma"], [[0.9, 0.1]])
    return vector_store, retriever


def test_vector_store_helpers(stores):
    vs, _ = stores
    assert vs.list_sources() == ["a.pdf", "b.pdf"]
    assert len(vs.get_chunks_by_source("a.pdf")) == 2
    assert len(vs.get_chunks_by_source("a.pdf", limit=1)) == 1
    assert vs.get_chunks_by_source("a.pdf", 1)[0].keys() == {"text", "source"}


def test_retriever_distance_and_filter(stores):
    _, r = stores
    res = r.retrieve_context("q", k=2)
    assert res[0]["text"] == "alpha" and "distance" in res[0]
    assert {"text", "source"} <= res[0].keys()
    only_b = r.retrieve_context("q", k=3, source="b.pdf")
    assert [d["source"] for d in only_b] == ["b.pdf"]


def test_graph_lazy_and_runs_with_mocks(graph_env):
    from unittest import mock
    from agent.schemas import (
        AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
    )
    llm, nodes, graph = graph_env
    assert graph._graph is None
    docs = [{"text": "t", "source": "s.pdf", "distance": 0.1}]
    llm.add(QueryAnalysis, QueryAnalysis(standalone_query="q?", was_rewritten=False))
    llm.add(GradingResult, GradingResult(grades=[ChunkGrade(index=0, relevant=True)]))
    llm.add(AnswerVerification, AnswerVerification(grounded=True, reason="ok"))
    with mock.patch.object(nodes, "retrieve_context", return_value=docs), \
         mock.patch.object(nodes, "generate_answer", return_value="ans") as gen:
        g = graph.get_graph()
        assert graph.get_graph() is g
        out = g.invoke({"question": "q?"})
    gen.assert_called_once_with(question="q?", context_chunks=docs)
    assert out["answer"] == "ans"
    assert out["context"] == [{"source": "s.pdf", "text": "t"}]


def test_ask_question_contract(graph_env):
    from unittest import mock
    from agent.schemas import (
        AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
    )
    from services.rag_service import ask_question
    llm, nodes, _ = graph_env
    docs = [{"text": "t", "source": "s.pdf", "distance": 0.1}]
    llm.add(QueryAnalysis, QueryAnalysis(standalone_query="q", was_rewritten=False))
    llm.add(GradingResult, GradingResult(grades=[ChunkGrade(index=0, relevant=True)]))
    llm.add(AnswerVerification, AnswerVerification(grounded=True, reason="ok"))
    with mock.patch.object(nodes, "retrieve_context", return_value=docs), \
         mock.patch.object(nodes, "generate_answer", return_value="none"):
        r = ask_question("q")
    assert r == {
        "question": "q",
        "answer": "none",
        "context": [{"source": "s.pdf", "text": "t"}],
    }


def _api_error(cls, code):
    return cls(code, {"error": {"message": "x", "status": "S"}})


def test_retry_on_429_then_success(monkeypatch):
    from rag import llm_service as llm
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    calls = [_api_error(errors.ClientError, 429),
             _api_error(errors.ServerError, 503),
             types.SimpleNamespace(text="ok")]

    def fake(**kw):
        v = calls.pop(0)
        if isinstance(v, Exception):
            raise v
        return v
    with mock.patch.object(llm.client.models, "generate_content", side_effect=fake):
        assert llm.generate_text("p", system="s") == "ok"


def test_no_retry_on_400(monkeypatch):
    from rag import llm_service as llm
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=_api_error(errors.ClientError, 400)) as m:
        with pytest.raises(errors.ClientError):
            llm.generate_text("p")
    assert m.call_count == 1


def test_generate_json_and_answer():
    from rag import llm_service as llm

    class S(BaseModel):
        x: int
    resp = types.SimpleNamespace(parsed=None, text='{"x": 3}')
    with mock.patch.object(llm.client.models, "generate_content", return_value=resp):
        assert llm.generate_json("p", S) == S(x=3)
    with mock.patch.object(llm.client.models, "generate_content",
                           return_value=types.SimpleNamespace(text="hi")) as m:
        assert llm.generate_answer("q", [{"text": "c"}]) == "hi"
        assert m.call_args.kwargs["model"] == "gemini-2.5-flash"
