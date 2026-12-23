from typing import TypedDict


class AgentState(TypedDict, total=False):
    """State passed between graph nodes."""

    question: str               # the user's original question, never modified
    history: list[dict]         # optional prior turns: {role, content}
    standalone_query: str       # query used for retrieval (may be rewritten)
    retrieval_attempts: int
    documents: list[dict]       # last retrieval: {text, source, distance}
    relevant_docs: list[dict]   # documents that passed grading
    answer: str
    grounded: bool              # verifier verdict for `answer`
    verification_reason: str
    unsupported_claims: list[str]
    context: list[dict]         # final citations: {source, text}
