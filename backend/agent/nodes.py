import logging

from rag.retriever import retrieve_context
from rag.llm_service import generate_answer, generate_json

from . import prompts
from .schemas import (
    AnswerVerification, GradingResult, QueryAnalysis, RewrittenQuery,
)
from .state import AgentState

logger = logging.getLogger(__name__)

RETRIEVAL_K = 5
MAX_RETRIEVAL_ATTEMPTS = 2  # the initial attempt plus one retry


def understand_query(state: AgentState) -> dict:
    question = state["question"]

    analysis = generate_json(
        prompts.understand_query_prompt(
            question,
            state.get("history", [])
        ),
        QueryAnalysis
    )

    # An empty rewrite is unusable; fall back to the user's own words.
    standalone = analysis.standalone_query.strip() or question

    return {
        "standalone_query": standalone,
        "retrieval_attempts": 0
    }


def retrieve(state: AgentState) -> dict:
    attempts = state.get("retrieval_attempts", 0)

    # Hard stop: never exceed the attempt limit, whatever routed us here.
    if attempts >= MAX_RETRIEVAL_ATTEMPTS:
        return {"documents": []}

    documents = retrieve_context(
        state.get("standalone_query") or state["question"],
        k=RETRIEVAL_K
    )

    return {
        "documents": documents,
        "retrieval_attempts": attempts + 1
    }


def grade_documents(state: AgentState) -> dict:
    documents = state.get("documents", [])

    if not documents:
        return {"relevant_docs": []}

    result = generate_json(
        prompts.grade_documents_prompt(
            state.get("standalone_query") or state["question"],
            documents
        ),
        GradingResult
    )

    # An index is relevant only if every grade given for it says so, so
    # conflicting duplicates are rejected. Chunks without a grade, or with a
    # negative or out-of-range index, never match below and count as irrelevant.
    verdicts = {}
    for grade in result.grades:
        verdicts[grade.index] = verdicts.get(grade.index, True) and grade.relevant

    relevant_indexes = {index for index, ok in verdicts.items() if ok}

    return {
        "relevant_docs": [
            document
            for index, document in enumerate(documents)
            if index in relevant_indexes
        ]
    }


def route_after_grading(state: AgentState) -> str:
    if state.get("relevant_docs"):
        return "generate"

    if state.get("retrieval_attempts", 0) < MAX_RETRIEVAL_ATTEMPTS:
        return "rewrite_query"

    return "no_answer"


def rewrite_query(state: AgentState) -> dict:
    # Anchor on the resolved query (the raw follow-up, e.g. "and sick leave?",
    # means nothing without history). The original question is only a fallback.
    failed_query = state.get("standalone_query") or state["question"]

    rewritten = generate_json(
        prompts.rewrite_query_prompt(failed_query),
        RewrittenQuery
    )

    return {
        "standalone_query": rewritten.query.strip() or failed_query
    }


def generate(state: AgentState) -> dict:
    answer = generate_answer(
        question=state.get("standalone_query") or state["question"],
        context_chunks=state["relevant_docs"]
    )

    return {"answer": answer}


def verify_answer(state: AgentState) -> dict:
    answer = state.get("answer")
    relevant_docs = state.get("relevant_docs")

    # Nothing to verify, or nothing to verify it against: never grounded.
    if not answer or not relevant_docs:
        return {
            "grounded": False,
            "verification_reason": "No answer or supporting context to verify.",
            "unsupported_claims": []
        }

    # No try/except on purpose: if Gemini fails or returns unusable output,
    # the error propagates and the unverified answer is never returned.
    result = generate_json(
        prompts.verify_answer_prompt(
            state.get("standalone_query") or state["question"],
            answer,
            relevant_docs
        ),
        AnswerVerification
    )

    # Blank entries are not claims. A "grounded" verdict that still lists a real
    # unsupported claim is contradictory; take the stricter reading.
    unsupported_claims = [
        claim.strip() for claim in result.unsupported_claims if claim.strip()
    ]
    grounded = result.grounded and not unsupported_claims

    if not grounded:
        logger.warning("Answer rejected as ungrounded: %s", result.reason)

    return {
        "grounded": grounded,
        "verification_reason": result.reason,
        "unsupported_claims": unsupported_claims
    }


def route_after_verification(state: AgentState) -> str:
    return "finalize" if state.get("grounded") is True else "no_answer"


def no_answer(state: AgentState) -> dict:
    # Deterministic: no LLM call, and no citations from irrelevant chunks.
    return {
        "answer": prompts.NO_ANSWER_MESSAGE,
        "relevant_docs": []
    }


def finalize(state: AgentState) -> dict:
    # Keep the existing citation shape: only source and text, no distances.
    context = [
        {
            "source": document["source"],
            "text": document["text"]
        }
        for document in state.get("relevant_docs", [])
    ]

    return {"context": context}
