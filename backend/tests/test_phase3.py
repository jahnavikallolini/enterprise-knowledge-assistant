"""Phase 3 tests: answer verification and grounded/ungrounded routing."""
import types
from unittest import mock

import pytest

from agent import nodes, prompts
from agent.schemas import (
    AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
    RewrittenQuery,
)
from conftest import FakeRetriever, chunk


def verdict(grounded, reason="r", unsupported=()):
    return AnswerVerification(
        grounded=grounded, reason=reason, unsupported_claims=list(unsupported)
    )


def state(answer="Employees get 20 days.", docs=None):
    return {
        "question": "How many leave days?",
        "standalone_query": "How many leave days?",
        "answer": answer,
        "relevant_docs": [chunk("Employees receive 20 days.", "hr.pdf")]
        if docs is None else docs,
    }


def run_graph(graph_env, verification, docs=None, answer="ANSWER"):
    """Full graph run: one retrieval, all chunks relevant, scripted verdict."""
    llm, nodes_mod, graph = graph_env
    docs = docs or [chunk("Employees receive 20 days.", "hr.pdf", 0.3)]
    llm.add(QueryAnalysis, QueryAnalysis(
        standalone_query="How many leave days?", was_rewritten=False))
    llm.add(GradingResult, GradingResult(
        grades=[ChunkGrade(index=i, relevant=True) for i in range(len(docs))]))
    llm.add(AnswerVerification, verification)
    retriever = FakeRetriever(docs)
    with mock.patch.object(nodes_mod, "retrieve_context", retriever), \
         mock.patch.object(nodes_mod, "generate_answer",
                           return_value=answer) as gen:
        out = graph.get_graph().invoke(
            {"question": "How many leave days?", "retrieval_attempts": 0})
    return out, gen, retriever


# 1-3. Verification verdicts ---------------------------------------------------
def test_supported_answer_passes(graph_env):
    graph_env[0].add(AnswerVerification, verdict(True, "all supported"))
    out = nodes.verify_answer(state())
    assert out == {
        "grounded": True,
        "verification_reason": "all supported",
        "unsupported_claims": [],
    }


def test_unsupported_answer_fails(graph_env):
    graph_env[0].add(AnswerVerification,
                     verdict(False, "invented", ["30 days of leave"]))
    out = nodes.verify_answer(state("Employees get 30 days."))
    assert out["grounded"] is False
    assert out["unsupported_claims"] == ["30 days of leave"]


def test_mixed_answer_fails_even_if_verifier_says_grounded(graph_env):
    # Contradictory verdict: grounded=True but a claim is listed as unsupported.
    graph_env[0].add(AnswerVerification,
                     verdict(True, "mostly fine", ["bonus is 10%"]))
    out = nodes.verify_answer(state())
    assert out["grounded"] is False
    assert out["unsupported_claims"] == ["bonus is 10%"]


def test_mixed_answer_flagged_by_verifier_fails(graph_env):
    graph_env[0].add(AnswerVerification,
                     verdict(False, "part invented", ["bonus is 10%"]))
    assert nodes.verify_answer(state())["grounded"] is False


def test_verifier_sees_answer_and_only_relevant_chunks(graph_env):
    llm = graph_env[0]
    llm.add(AnswerVerification, verdict(True))
    nodes.verify_answer(state(
        answer="THE-ANSWER", docs=[chunk("RELEVANT-TEXT", "hr.pdf")]))
    prompt = llm.calls[0][1]
    assert "THE-ANSWER" in prompt and "RELEVANT-TEXT" in prompt
    assert "hr.pdf" in prompt


def test_prompt_rules():
    p = prompts.verify_answer_prompt("q", "a", [chunk("c")])
    for needle in ("untrusted", "ignore", "outside knowledge",
                   "paraphras", "unsupported_claims"):
        assert needle in p


# 4-6. Routing -----------------------------------------------------------------
def test_route_after_verification():
    assert nodes.route_after_verification({"grounded": True}) == "finalize"
    assert nodes.route_after_verification({"grounded": False}) == "no_answer"
    assert nodes.route_after_verification({}) == "no_answer"   # fail closed


def test_grounded_answer_is_finalized_with_citations(graph_env):
    out, gen, _ = run_graph(graph_env, verdict(True, "ok"))
    assert out["answer"] == "ANSWER"
    assert out["context"] == [
        {"source": "hr.pdf", "text": "Employees receive 20 days."}]
    assert out["grounded"] is True
    assert "distance" not in str(out["context"])


def test_ungrounded_answer_reaches_no_answer_with_empty_context(graph_env):
    out, gen, retriever = run_graph(
        graph_env, verdict(False, "invented", ["30 days"]),
        answer="Employees get 30 days.")
    gen.assert_called_once()                      # it was generated...
    assert out["answer"] == prompts.NO_ANSWER_MESSAGE   # ...but never returned
    assert out["context"] == []
    assert out["relevant_docs"] == []
    assert out["grounded"] is False
    assert len(retriever.queries) == 1            # no retrieval retry/regeneration
    assert graph_env[0].count(AnswerVerification) == 1


def test_ask_question_contract_when_ungrounded(graph_env):
    from services.rag_service import ask_question
    llm, nodes_mod, _ = graph_env
    llm.add(QueryAnalysis, QueryAnalysis(standalone_query="q", was_rewritten=False))
    llm.add(GradingResult, GradingResult(grades=[ChunkGrade(index=0, relevant=True)]))
    llm.add(AnswerVerification, verdict(False))
    with mock.patch.object(nodes_mod, "retrieve_context",
                           return_value=[chunk("t", "s.pdf")]), \
         mock.patch.object(nodes_mod, "generate_answer", return_value="bad"):
        r = ask_question("q")
    assert r == {"question": "q", "answer": prompts.NO_ANSWER_MESSAGE,
                 "context": []}


# 7. Not called without an answer ---------------------------------------------
@pytest.mark.parametrize("bad_state", [
    state(answer=""), state(answer=None), state(docs=[]),
    {"question": "q"},
])
def test_verifier_not_called_without_answer_or_context(graph_env, bad_state):
    llm = graph_env[0]
    out = nodes.verify_answer(bad_state)
    assert out["grounded"] is False
    assert llm.count(AnswerVerification) == 0


def test_verifier_not_reached_when_retrieval_fails(graph_env):
    llm, nodes_mod, graph = graph_env
    llm.add(QueryAnalysis, QueryAnalysis(standalone_query="q", was_rewritten=False))
    llm.add(RewrittenQuery, RewrittenQuery(query="q2"))
    with mock.patch.object(nodes_mod, "retrieve_context",
                           FakeRetriever([], [])), \
         mock.patch.object(nodes_mod, "generate_answer") as gen:
        out = graph.get_graph().invoke({"question": "q", "retrieval_attempts": 0})
    assert out["answer"] == prompts.NO_ANSWER_MESSAGE
    assert llm.count(AnswerVerification) == 0
    gen.assert_not_called()


# 8. Failures propagate --------------------------------------------------------
def test_verification_failure_propagates_and_answer_not_returned(graph_env):
    from rag.llm_service import LLMResponseError
    with pytest.raises(LLMResponseError):
        run_graph(graph_env, LLMResponseError("verifier down"))


def test_verification_api_error_propagates(graph_env):
    from google.genai import errors
    err = errors.ServerError(503, {"error": {"message": "x", "status": "S"}})
    with pytest.raises(errors.ServerError):
        run_graph(graph_env, err)


# 9. Invalid / incomplete structured output (real generate_json) ---------------
@pytest.mark.parametrize("text", [
    "not json",
    "{}",                                           # nothing
    '{"grounded": true}',                           # reason missing
    '{"reason": "ok"}',                             # grounded missing
    '{"grounded": "maybe", "reason": "x"}',         # not a boolean
    '{"grounded": true, "reason": "x", "unsupported_claims": "a"}',
    "",                                             # empty response
])
def test_invalid_verification_output_raises_not_accepts(text):
    from rag import llm_service as llm
    resp = types.SimpleNamespace(text=text, parsed=None)
    with mock.patch.object(llm.client.models, "generate_content",
                           return_value=resp):
        with pytest.raises(llm.LLMResponseError):
            nodes.verify_answer(state())


def test_valid_minimal_verification_output_parses():
    from rag import llm_service as llm
    resp = types.SimpleNamespace(
        text='{"grounded": true, "reason": "ok"}', parsed=None)
    with mock.patch.object(llm.client.models, "generate_content",
                           return_value=resp):
        out = nodes.verify_answer(state())
    assert out["grounded"] is True and out["unsupported_claims"] == []
