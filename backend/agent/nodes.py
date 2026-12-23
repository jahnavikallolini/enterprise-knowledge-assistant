from rag.retriever import retrieve_context
from rag.llm_service import generate_answer

from .state import AgentState

RETRIEVAL_K = 3


def retrieve(state: AgentState) -> dict:
    documents = retrieve_context(
        state["question"],
        k=RETRIEVAL_K
    )

    return {"documents": documents}


def generate(state: AgentState) -> dict:
    answer = generate_answer(
        question=state["question"],
        context_chunks=state["documents"]
    )

    return {"answer": answer}


def finalize(state: AgentState) -> dict:
    # Keep the existing citation shape: only source and text.
    context = [
        {
            "source": document["source"],
            "text": document["text"]
        }
        for document in state["documents"]
    ]

    return {"context": context}
