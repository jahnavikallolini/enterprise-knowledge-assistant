from langgraph.graph import StateGraph, START, END

from .state import AgentState
from . import nodes

_graph = None


def build_graph():
    builder = StateGraph(AgentState)

    builder.add_node("understand_query", nodes.understand_query)
    builder.add_node("retrieve", nodes.retrieve)
    builder.add_node("grade_documents", nodes.grade_documents)
    builder.add_node("rewrite_query", nodes.rewrite_query)
    builder.add_node("generate", nodes.generate)
    builder.add_node("verify_answer", nodes.verify_answer)
    builder.add_node("no_answer", nodes.no_answer)
    builder.add_node("finalize", nodes.finalize)

    builder.add_edge(START, "understand_query")
    builder.add_edge("understand_query", "retrieve")
    builder.add_edge("retrieve", "grade_documents")
    builder.add_conditional_edges(
        "grade_documents",
        nodes.route_after_grading,
        ["generate", "rewrite_query", "no_answer"]
    )
    builder.add_edge("rewrite_query", "retrieve")
    builder.add_edge("generate", "verify_answer")
    builder.add_conditional_edges(
        "verify_answer",
        nodes.route_after_verification,
        ["finalize", "no_answer"]
    )
    builder.add_edge("no_answer", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile()


def get_graph():
    """Build the workflow on first use and reuse it afterwards."""
    global _graph

    if _graph is None:
        _graph = build_graph()

    return _graph
