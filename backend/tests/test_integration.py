"""Integration: real ChromaDB (temp dir) + real retriever + real graph.

Only the network boundary is faked: client.models.generate_content. The real
generate_json / generate_answer / retry / schema-parsing code all run.
"""
import importlib
import json
import re
import sys
import types
from unittest import mock

import pytest

from agent import prompts
from agent.schemas import (
    AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
    RewrittenQuery,
)

LEAVE = "Employees receive 20 days of annual leave."
PAY = "Salary is paid monthly on the last working day."


def embed(text):
    t = text.lower()
    return [float(t.count("leave")), float(t.count("salary")), 0.001]


@pytest.fixture()
def rag_env(tmp_path, monkeypatch):
    import chromadb
    from agent import graph, nodes
    from rag import llm_service

    monkeypatch.chdir(tmp_path)
    for m in ("rag.vector_store", "rag.retriever"):
        sys.modules.pop(m, None)
    real = chromadb.PersistentClient
    monkeypatch.setattr(chromadb, "PersistentClient",
                        lambda path: real(path=str(tmp_path / path)))
    vector_store = importlib.import_module("rag.vector_store")
    retriever = importlib.import_module("rag.retriever")
    monkeypatch.setattr(retriever, "model", types.SimpleNamespace(
        encode=lambda q: types.SimpleNamespace(tolist=lambda: embed(q))))
    vector_store.store_documents(
        "handbook.pdf", [LEAVE, PAY], [embed(LEAVE), embed(PAY)])

    # Use the freshly-imported (temp-DB) retriever inside the graph.
    monkeypatch.setattr(nodes, "retrieve_context", retriever.retrieve_context)
    monkeypatch.setattr(graph, "_graph", None)
    return types.SimpleNamespace(llm=llm_service, vector_store=vector_store)


class FakeGemini:
    """Plays Gemini: answers each pipeline step based on the request."""

    def __init__(self, grounded=True, claims=(), relevant=True):
        self.grounded, self.claims = grounded, list(claims)
        self.relevant = relevant       # False: every chunk is graded irrelevant
        self.steps = []

    def __call__(self, model, contents, config=None):
        schema = getattr(config, "response_schema", None)
        name = getattr(schema, "__name__", "answer")
        self.steps.append(name)
        assert model == "gemini-2.5-flash"
        if schema is QueryAnalysis:
            text = QueryAnalysis(
                standalone_query="How many days of leave do I get?",
                was_rewritten=True).model_dump_json()
        elif schema is GradingResult:
            # Grade by chunk content, parsing the "[i] (source: ..)\n<text>" blocks.
            blocks = re.findall(r"\[(\d+)\] \(source: [^)]*\)\n(.*?)(?=\n\n\[\d+\]|\n*$)",
                                contents, re.S)
            text = GradingResult(grades=[
                ChunkGrade(index=int(i),
                           relevant=self.relevant and "leave" in body.lower())
                for i, body in blocks]).model_dump_json()
        elif schema is RewrittenQuery:
            text = RewrittenQuery(query="annual leave entitlement").model_dump_json()
        elif schema is AnswerVerification:
            text = AnswerVerification(
                grounded=self.grounded, reason="scripted",
                unsupported_claims=self.claims).model_dump_json()
        else:
            text = "You get 20 days of annual leave."
        return types.SimpleNamespace(text=text, parsed=None)


def ask(rag_env, gemini):
    from services.rag_service import ask_question
    with mock.patch.object(rag_env.llm.client.models, "generate_content", gemini):
        return ask_question("how many days of leave?")


def test_grounded_answer_end_to_end(rag_env):
    gemini = FakeGemini(grounded=True)
    out = ask(rag_env, gemini)
    assert gemini.steps == [
        "QueryAnalysis", "GradingResult", "answer", "AnswerVerification"]
    assert set(out) == {"question", "answer", "context"}
    assert out["question"] == "how many days of leave?"
    assert out["answer"] == "You get 20 days of annual leave."
    # Both chunks were retrieved, but only the relevant one is cited.
    assert out["context"] == [{"source": "handbook.pdf", "text": LEAVE}]
    assert "distance" not in json.dumps(out)


def test_ungrounded_answer_end_to_end(rag_env):
    gemini = FakeGemini(grounded=False, claims=["20 days"])
    out = ask(rag_env, gemini)
    assert gemini.steps[-1] == "AnswerVerification"
    assert out == {
        "question": "how many days of leave?",
        "answer": prompts.NO_ANSWER_MESSAGE,
        "context": [],
    }


def test_nothing_relevant_retries_once_then_no_answer(rag_env):
    gemini = FakeGemini(relevant=False)
    out = ask(rag_env, gemini)
    # Two retrievals and gradings, one rewrite; no answer or verification call.
    assert gemini.steps == [
        "QueryAnalysis", "GradingResult", "RewrittenQuery", "GradingResult"]
    assert out["answer"] == prompts.NO_ANSWER_MESSAGE
    assert out["context"] == []
