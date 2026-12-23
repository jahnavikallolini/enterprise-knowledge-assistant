from .vector_store import get_collection
from .embedding_service import model


def retrieve_context(
    query: str,
    k: int = 3,
    source: str | None = None
):

    collection = get_collection()

    query_embedding = model.encode(
        query
    ).tolist()

    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=k,
        where={"source": source} if source else None,
        include=[
            "documents",
            "metadatas",
            "distances"
        ]
    )

    retrieved = []

    documents = results["documents"][0]
    metadatas = results["metadatas"][0]
    distances = results["distances"][0]

    for document, metadata, distance in zip(
        documents,
        metadatas,
        distances
    ):

        retrieved.append(
            {
                "text": document,
                "source": metadata.get(
                    "source",
                    "Unknown Document"
                ),
                "distance": distance
            }
        )

    return retrieved