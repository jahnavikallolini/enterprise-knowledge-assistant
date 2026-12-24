import os

from rag.document_loader import load_pdf
from rag.chunker import chunk_text
from rag.embedding_service import generate_embeddings
from rag.vector_store import store_documents


def process_document(file_path: str):
    """
    Process a PDF and store its embeddings.
    """

    filename = os.path.basename(file_path)

    # Extract text
    text = load_pdf(file_path)

    if not text.strip():
        raise ValueError(
            "This PDF appears to contain no searchable text. Please upload a searchable PDF."
        )

    # Split into chunks
    chunks = chunk_text(text)

    if len(chunks) == 0:
        raise ValueError(
            "Unable to extract meaningful text from this PDF."
        )

    # Generate embeddings
    embeddings = generate_embeddings(chunks)

    if len(embeddings) == 0:
        raise ValueError(
            "Unable to generate embeddings for this document."
        )

    # Store in ChromaDB
    store_documents(
        filename=filename,
        chunks=chunks,
        embeddings=embeddings
    )

    return {
        "status": "success",
        "message": "Document processed successfully.",
        "total_chunks": len(chunks)
    }


def ask_question(question: str, history: list[dict] | None = None):
    from agent.graph import get_graph

    state = {
        "question": question,
        "retrieval_attempts": 0
    }

    # Only seeded when given, so calls without history are exactly as before.
    # History is for interpreting the question (understand_query); it is never
    # evidence.
    if history:
        state["history"] = [dict(turn) for turn in history]

    result = get_graph().invoke(state)

    return {
        "question": question,
        "answer": result["answer"],
        "context": result["context"]
    }