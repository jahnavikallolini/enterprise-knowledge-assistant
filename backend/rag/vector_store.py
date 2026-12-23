import chromadb
import uuid

client = chromadb.PersistentClient(
    path="database/chroma_db"
)

collection = client.get_or_create_collection(
    name="enterprise_documents"
)


def store_documents(
    filename: str,
    chunks: list[str],
    embeddings: list[list[float]]
):
    ids = [
        str(uuid.uuid4())
        for _ in chunks
    ]

    metadatas = [
        {
            "source": filename
        }
        for _ in chunks
    ]

    collection.add(
        ids=ids,
        documents=chunks,
        embeddings=embeddings,
        metadatas=metadatas
    )


def delete_document(
    filename: str
):
    collection.delete(
        where={
            "source": filename
        }
    )


def list_sources() -> list[str]:
    """
    Return the sorted, distinct document filenames stored in the collection.
    """
    metadatas = collection.get(include=["metadatas"])["metadatas"]

    return sorted({
        metadata["source"]
        for metadata in metadatas
        if metadata and "source" in metadata
    })


def get_chunks_by_source(
    filename: str,
    limit: int | None = None
) -> list[dict]:
    """
    Return stored chunks for one document as [{text, source}].
    """
    results = collection.get(
        where={"source": filename},
        limit=limit,
        include=["documents"]
    )

    return [
        {"text": document, "source": filename}
        for document in results["documents"]
    ]


def get_collection():
    return collection