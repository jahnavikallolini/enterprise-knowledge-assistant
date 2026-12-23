"""Phase 2 tests: query understanding, grading, retry routing, no-answer."""
import types
from unittest import mock

import pytest
from pydantic import BaseModel

from agent import nodes, prompts
from agent.schemas import (
    AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
    RewrittenQuery,
)
from conftest import FakeRetriever, chunk


def analysis(q, rewritten=False):
    return QueryAnalysis(standalone_query=q, was_rewritten=rewritten)


def grades(*flags):
    return GradingResult(
        grades=[ChunkGrade(index=i, relevant=f) for i, f in enumerate(flags)]
    )


def run(graph_env, retriever, question="What is the leave policy?"):
    llm, nodes_mod, graph = graph_env
    with mock.patch.object(nodes_mod, "retrieve_context", retriever), \
         mock.patch.object(nodes_mod, "generate_answer",
                           return_value="ANSWER") as gen:
        out = graph.get_graph().invoke(
            {"question": question, "retrieval_attempts": 0}
        )
    return out, gen


# 1. Query understanding ------------------------------------------------------
def test_understand_query_resolves_history(graph_env):
    llm = graph_env[0]
    llm.add(QueryAnalysis, analysis("What is the sick leave policy?", True))
    out = nodes.understand_query({
        "question": "and sick leave?",
        "history": [{"role": "user", "content": "What is the leave policy?"}],
    })
    assert out == {
        "standalone_query": "What is the sick leave policy?",
        "retrieval_attempts": 0,
    }
    assert "What is the leave policy?" in llm.calls[0][1]


def test_understand_query_empty_rewrite_falls_back_to_question(graph_env):
    graph_env[0].add(QueryAnalysis, analysis("   "))
    out = nodes.understand_query({"question": "Original?"})
    assert out["standalone_query"] == "Original?"


# 2/3. Grading ----------------------------------------------------------------
def test_grading_keeps_only_relevant(graph_env):
    docs = [chunk("a"), chunk("b"), chunk("c")]
    graph_env[0].add(GradingResult, grades(True, False, True))
    out = nodes.grade_documents(
        {"question": "q", "standalone_query": "q", "documents": docs}
    )
    assert out["relevant_docs"] == [docs[0], docs[2]]


def test_grading_all_irrelevant_and_single_batched_call(graph_env):
    llm = graph_env[0]
    llm.add(GradingResult, grades(False, False, False, False, False))
    out = nodes.grade_documents({
        "question": "q", "standalone_query": "q",
        "documents": [chunk(str(i)) for i in range(5)],
    })
    assert out["relevant_docs"] == []
    assert llm.count(GradingResult) == 1


def test_grading_ignores_missing_and_out_of_range_indexes(graph_env):
    docs = [chunk("a"), chunk("b")]
    graph_env[0].add(GradingResult, GradingResult(
        grades=[ChunkGrade(index=7, relevant=True)]))
    out = nodes.grade_documents(
        {"question": "q", "standalone_query": "q", "documents": docs}
    )
    assert out["relevant_docs"] == []


def _grade_docs(graph_env, entries, n_docs=3):
    """Run grade_documents with raw (index, relevant) grade entries."""
    docs = [chunk(str(i)) for i in range(n_docs)]
    graph_env[0].add(GradingResult, GradingResult(
        grades=[ChunkGrade(index=i, relevant=r) for i, r in entries]))
    out = nodes.grade_documents(
        {"question": "q", "standalone_query": "q", "documents": docs}
    )
    return docs, out["relevant_docs"]


def test_grading_conflicting_duplicate_index_is_rejected(graph_env):
    # Index 1 is graded both True and False, in either order.
    docs, kept = _grade_docs(
        graph_env,
        [(0, True), (1, True), (1, False), (2, False), (2, True)],
    )
    assert kept == [docs[0]]


def test_grading_identical_duplicates_are_consistent(graph_env):
    docs, kept = _grade_docs(
        graph_env,
        [(0, True), (0, True), (1, False), (1, False), (2, True)],
    )
    assert kept == [docs[0], docs[2]]       # original order and dicts
    assert kept[0] is docs[0]


def test_grading_negative_index_is_irrelevant(graph_env):
    docs, kept = _grade_docs(graph_env, [(-1, True), (1, True)])
    assert kept == [docs[1]]


# 4. Empty retrieval ----------------------------------------------------------
def test_empty_retrieval_makes_no_grading_call(graph_env):
    llm = graph_env[0]
    out = nodes.grade_documents({"question": "q", "documents": []})
    assert out == {"relevant_docs": []}
    assert llm.count(GradingResult) == 0


# 5. First attempt succeeds ---------------------------------------------------
def test_success_on_first_attempt(graph_env):
    llm = graph_env[0]
    docs = [chunk("leave text", "hr.pdf"), chunk("noise", "x.pdf")]
    llm.add(QueryAnalysis, analysis("What is the leave policy?"))
    llm.add(GradingResult, grades(True, False))
    llm.add(AnswerVerification, AnswerVerification(grounded=True, reason="ok"))
    retriever = FakeRetriever(docs)
    out, gen = run(graph_env, retriever)
    assert out["answer"] == "ANSWER"
    assert out["context"] == [{"source": "hr.pdf", "text": "leave text"}]
    assert out["retrieval_attempts"] == 1
    assert llm.count(RewrittenQuery) == 0
    assert retriever.queries == [("What is the leave policy?", 5)]
    gen.assert_called_once_with(
        question="What is the leave policy?", context_chunks=[docs[0]]
    )


# 6. Success after rewriting --------------------------------------------------
def test_success_after_rewrite(graph_env):
    llm = graph_env[0]
    good = chunk("vacation days", "hr.pdf")
    llm.add(QueryAnalysis, analysis("time off rules"))
    llm.add(GradingResult, grades(False), grades(True))
    llm.add(RewrittenQuery, RewrittenQuery(query="vacation entitlement"))
    llm.add(AnswerVerification, AnswerVerification(grounded=True, reason="ok"))
    retriever = FakeRetriever([chunk("unrelated")], [good])
    out, gen = run(graph_env, retriever)
    assert out["answer"] == "ANSWER"
    assert out["context"] == [{"source": "hr.pdf", "text": "vacation days"}]
    assert out["retrieval_attempts"] == 2
    assert [q for q, _ in retriever.queries] == [
        "time off rules", "vacation entitlement"
    ]
    assert gen.call_args.kwargs["question"] == "vacation entitlement"


# 7/8/9. Failure after second attempt; limit enforced; no-answer --------------
def test_no_answer_after_two_failed_attempts(graph_env):
    llm = graph_env[0]
    llm.add(QueryAnalysis, analysis("q"))
    llm.add(GradingResult, grades(False), grades(False))
    llm.add(RewrittenQuery, RewrittenQuery(query="q2"))
    retriever = FakeRetriever([chunk("x")], [chunk("y")])
    out, gen = run(graph_env, retriever)
    assert out["answer"] == prompts.NO_ANSWER_MESSAGE
    assert out["context"] == []          # irrelevant chunks never cited
    assert out["retrieval_attempts"] == 2
    assert len(retriever.queries) == 2   # exactly one retry
    assert llm.count(RewrittenQuery) == 1
    gen.assert_not_called()              # deterministic, no fabricated answer
    assert "distance" not in str(out["context"])


def test_no_answer_when_retrieval_is_always_empty(graph_env):
    llm = graph_env[0]
    llm.add(QueryAnalysis, analysis("q"))
    llm.add(RewrittenQuery, RewrittenQuery(query="q2"))
    out, gen = run(graph_env, FakeRetriever([], []))
    assert out["answer"] == prompts.NO_ANSWER_MESSAGE
    assert out["context"] == []
    assert llm.count(GradingResult) == 0
    gen.assert_not_called()


def test_retry_limit_enforced_by_router_and_retrieve():
    limit = nodes.MAX_RETRIEVAL_ATTEMPTS
    assert limit == 2
    assert nodes.route_after_grading(
        {"relevant_docs": [], "retrieval_attempts": 1}) == "rewrite_query"
    for attempts in (limit, limit + 5):
        assert nodes.route_after_grading(
            {"relevant_docs": [], "retrieval_attempts": attempts}
        ) == "no_answer"
        # Even if routed to retrieve anyway, it must not search again.
        with mock.patch.object(nodes, "retrieve_context") as search:
            out = nodes.retrieve(
                {"question": "q", "retrieval_attempts": attempts})
        search.assert_not_called()
        assert out == {"documents": []}


def test_no_answer_node_is_deterministic():
    with mock.patch.object(nodes, "generate_json") as llm, \
         mock.patch.object(nodes, "generate_answer") as gen:
        out = nodes.no_answer({"relevant_docs": [chunk("x")]})
    assert out == {"answer": prompts.NO_ANSWER_MESSAGE, "relevant_docs": []}
    llm.assert_not_called()
    gen.assert_not_called()


def test_llm_failure_in_a_node_propagates(graph_env):
    from rag.llm_service import LLMResponseError
    graph_env[0].add(QueryAnalysis, LLMResponseError("boom"))
    with pytest.raises(LLMResponseError):
        run(graph_env, FakeRetriever())


# 10/11. llm_service response handling ---------------------------------------
class Schema(BaseModel):
    x: int


def _patched(llm, response):
    return mock.patch.object(
        llm.client.models, "generate_content", return_value=response
    )


@pytest.mark.parametrize("text", [None, "", "   \n"])
def test_empty_text_raises(text):
    from rag import llm_service as llm
    resp = types.SimpleNamespace(text=text, parsed=None)
    with _patched(llm, resp):
        for call in (lambda: llm.generate_text("p"),
                     lambda: llm.generate_answer("q", [{"text": "c"}]),
                     lambda: llm.generate_json("p", Schema)):
            with pytest.raises(llm.LLMResponseError):
                call()


@pytest.mark.parametrize("text", ["not json", '{"x": "abc"}', "{}"])
def test_invalid_structured_json_raises(text):
    from rag import llm_service as llm
    with _patched(llm, types.SimpleNamespace(text=text, parsed=None)):
        with pytest.raises(llm.LLMResponseError):
            llm.generate_json("p", Schema)


def test_generate_json_uses_parsed_when_available():
    from rag import llm_service as llm
    resp = types.SimpleNamespace(text=None, parsed=Schema(x=1))
    with _patched(llm, resp):
        assert llm.generate_json("p", Schema) == Schema(x=1)


@pytest.mark.parametrize("bad", [dict, list[int], "Schema", Schema(x=1), None])
def test_generate_json_rejects_non_model_schema(bad):
    from rag import llm_service as llm
    with mock.patch.object(llm.client.models, "generate_content") as call:
        with pytest.raises(TypeError):
            llm.generate_json("p", bad)
    call.assert_not_called()


def test_retries_exhausted_reraises_original(monkeypatch):
    from google.genai import errors
    from rag import llm_service as llm
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    err = errors.ServerError(503, {"error": {"message": "x", "status": "S"}})
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=err) as call:
        with pytest.raises(errors.ServerError):
            llm.generate_text("p")
    assert call.call_count == llm.MAX_RETRIES + 1


# --- ChunkGrade.relevant is a strict boolean ---------------------------------
def test_chunk_grade_accepts_only_real_booleans():
    assert ChunkGrade(index=0, relevant=True).relevant is True
    assert ChunkGrade(index=0, relevant=False).relevant is False
    for flag in ("true", "false"):
        assert ChunkGrade.model_validate_json(
            '{"index": 0, "relevant": %s}' % flag).relevant is (flag == "true")


@pytest.mark.parametrize("bad", ["yes", "true", "on", 1, 0, None])
def test_chunk_grade_rejects_non_booleans_from_python(bad):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ChunkGrade(index=0, relevant=bad)


@pytest.mark.parametrize("bad_json", ['"yes"', '"true"', '"on"', "1", "0", "null"])
def test_chunk_grade_rejects_non_booleans_from_json(bad_json):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        GradingResult.model_validate_json(
            '{"grades": [{"index": 0, "relevant": %s}]}' % bad_json)


def test_grading_schema_is_valid_for_gemini_structured_output():
    from google import genai
    from google.genai import _transformers

    api = genai.Client(api_key="test-key")._api_client
    schema = _transformers.t_schema(api, GradingResult)
    item = schema.properties["grades"].items
    assert item.properties["relevant"].type.name == "BOOLEAN"
    assert item.properties["index"].type.name == "INTEGER"
    assert set(item.required) == {"index", "relevant"}


@pytest.mark.parametrize("bad", ['"yes"', "1", "null"])
def test_malformed_grade_fails_loudly_through_generate_json(bad):
    # A bad grade must raise, not be treated as relevant or silently dropped.
    from rag import llm_service as llm
    resp = types.SimpleNamespace(
        text='{"grades": [{"index": 0, "relevant": %s}]}' % bad, parsed=None)
    with mock.patch.object(llm.client.models, "generate_content",
                           return_value=resp):
        with pytest.raises(llm.LLMResponseError):
            llm.generate_json("p", GradingResult)
