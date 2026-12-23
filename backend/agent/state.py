from typing import TypedDict


class AgentState(TypedDict, total=False):
    """State passed between graph nodes."""

    question: str
    documents: list[dict]   # retrieved chunks: {text, source, distance}
    answer: str
    context: list[dict]     # final citations: {source, text}
