# System Architecture

## Components

```mermaid
flowchart LR
    U([User]) --> FE["Next.js frontend<br/>React 19 / TypeScript"]
    FE -- "REST (axios)" --> API["FastAPI backend"]

    subgraph Backend
        API --> ING["Ingestion<br/>PyPDF, paragraph-aware chunker"]
        API --> AG["LangGraph agent"]
        API --> CS["Conversation service"]
    end

    ING --> EMB["Sentence Transformers<br/>all-MiniLM-L6-v2"]
    EMB --> CH[("ChromaDB<br/>document chunks")]
    AG --> EMB
    AG -- "retrieve" --> CH
    AG -- "structured JSON + text" --> GEM["Gemini 2.5 Flash"]
    CS --> SQL[("SQLite, WAL<br/>conversations")]
    CS -- "bounded history" --> AG
    FE -. "active conversation id only" .-> LS[("browser localStorage")]
```

## Document ingestion

```mermaid
flowchart LR
    A[PDF upload] --> B[PyPDF text extraction]
    B --> C["Clean + chunk<br/>800 chars, 150 overlap"]
    C --> D["Embed chunks<br/>all-MiniLM-L6-v2"]
    D --> E[("ChromaDB<br/>collection enterprise_documents")]
```

## Question answering (LangGraph)

Conversation history reaches only `understand_query`. Grading, generation and
verification see retrieved document chunks only.

```mermaid
flowchart TD
    S((START)) --> UQ["understand_query<br/>history + question -> standalone query"]
    UQ --> R["retrieve<br/>top 5 chunks from ChromaDB"]
    R --> G["grade_documents<br/>keep relevant chunks"]
    G -->|"relevant chunks found"| GEN["generate<br/>answer from relevant chunks only"]
    G -->|"none relevant,<br/>attempt 1 of 2"| RW["rewrite_query"]
    G -->|"none relevant,<br/>attempts used up"| NA["no_answer<br/>fixed message, no citations"]
    RW --> R
    GEN --> V["verify_answer<br/>is every claim supported by the chunks?"]
    V -->|"grounded"| F["finalize<br/>citations = source + text"]
    V -->|"not grounded"| NA
    NA --> F
    F --> E((END))
```

## Conversation persistence

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as POST /chat/
    participant DB as SQLite
    participant AG as LangGraph agent

    FE->>API: question (+ conversation_id)
    API->>DB: validate id, load recent turns
    DB-->>API: bounded history
    API->>AG: question + history
    AG-->>API: answer + citations
    API->>DB: one BEGIN IMMEDIATE transaction:<br/>user message + assistant message + sources
    API-->>FE: answer, context, conversation_id
```

Nothing is written if generation fails, and the 100-turn limit is checked
inside the same transaction.
