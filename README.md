# Enterprise Knowledge Assistant

An agentic Retrieval-Augmented Generation (RAG) application for document-grounded question answering. Users upload PDF documents and ask questions in persistent, multi-turn conversations. A LangGraph workflow resolves follow-up questions, retrieves and grades evidence from a vector store, generates an answer with Gemini, and verifies that the answer is supported by the retrieved text before returning it, with source citations. If the documents do not support an answer, the system says so instead of guessing.

> Built as a portfolio project. The code, automated tests and the behaviour described below are verified against this repository. Nothing here is a production deployment claim, and no retrieval-quality benchmarks have been run (see [Testing](#testing)).

---

## Screenshots

These screenshots were captured before the conversation-management UI (New chat / Delete toolbar and status banners) was added, so they show the document workspace and chat, not those controls.

| | |
|---|---|
| ![Welcome](README_assets/screenshots/welcome.png) | ![Upload](README_assets/screenshots/upload.png) |
| ![Chat](README_assets/screenshots/chat.png) | ![Sources](README_assets/screenshots/sources.png) |

---

## Key features

**Retrieval and generation**
- **Document ingestion:** PDF upload, text extraction with PyPDF, cleaning, and paragraph-aware chunking (800 characters, 150 characters of overlap).
- **Semantic retrieval:** `all-MiniLM-L6-v2` embeddings (Sentence Transformers) stored in a persistent ChromaDB collection.
- **Agentic workflow (LangGraph):** query understanding, retrieval, relevance grading, conditional query rewriting, answer generation and a grounding check, with explicit branches.
- **Answer verification:** a second Gemini call checks the draft answer against the retrieved chunks. Answers that are not fully supported are replaced by a fixed "could not find enough information" message.
- **Source citations:** every returned answer carries the `{source, text}` chunks it was generated from, shown as expandable cards.

**Conversations**
- **History-aware follow-ups:** "What about sick leave?" is rewritten into a standalone search query using a bounded slice of the conversation.
- **Persistent conversations:** stored in SQLite, restored after a page reload, deletable.
- **Frontend reliability:** restoration, retry, timeouts, cancellation, draft preservation, cross-tab synchronisation, and explicit handling of "conversation not found" and "conversation full" errors.

**Also included:** Markdown-rendered answers with code highlighting, one-click answer copy, document search and deletion (with embedding cleanup), toast notifications and confirmation dialogs.

---

## System architecture

```mermaid
flowchart LR
    U([User]) --> FE["Next.js frontend<br/>React 19 / TypeScript"]
    FE -- "REST (axios)" --> API["FastAPI backend"]

    subgraph Backend
        API --> ING["Ingestion<br/>PyPDF, chunker"]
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

| Component | Role |
|---|---|
| **Next.js frontend** | Chat UI, document workspace, conversation state (a framework-independent controller), restore/retry/timeout handling. |
| **FastAPI backend** | REST API, validation, error mapping, startup initialization of the conversation database. |
| **LangGraph workflow** | Orchestrates the RAG steps and their conditional branches (below). |
| **Gemini 2.5 Flash** | Query understanding, chunk grading, query rewriting, answer generation and answer verification. |
| **Sentence Transformers** | Embeds document chunks at ingestion and the search query at question time. |
| **ChromaDB** | Persistent vector store of document chunks (collection `enterprise_documents`). |
| **SQLite** | Persistent conversations: user questions, final answers and their citations. |

### History is not evidence

Conversation history and document evidence are kept strictly apart:

- History goes **only** into the query-understanding step, to resolve references such as "it" or "that policy" into a standalone search query. The prompt tells the model never to take facts from the history.
- Grading, generation and verification see **only retrieved document chunks**. An earlier answer, right or wrong, can never support a new answer.
- What is stored and passed back is bounded: the last 3 complete turns, shortened per message and to 3,000 characters in total. Assistant turns carry the *filenames* of their sources, not excerpts.

### Agent graph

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

---

## Agent workflow

| Node | Responsibility |
|---|---|
| `understand_query` | Gemini turns the latest question plus the bounded history into a self-contained `standalone_query` (structured output). If the question is already clear it is returned unchanged. An empty result falls back to the user's own words. The question text and history are passed as an escaped JSON data block and the prompt instructs the model to ignore instructions inside it. |
| `retrieve` | Embeds the standalone query and fetches the 5 nearest chunks across all uploaded documents. A hard cap of **2 retrieval attempts** applies no matter how the node is reached. |
| `grade_documents` | Gemini returns one boolean per chunk (`StrictBool`, so values like `"yes"` or `1` are rejected). A chunk counts as relevant only if every grade given for it says so; ungraded or out-of-range indexes count as irrelevant. |
| `rewrite_query` | Runs only when grading found **no** relevant chunk and an attempt remains. It produces a differently worded search query (synonyms, more specific or more general terms), anchored on the resolved query rather than the raw follow-up, then loops back to `retrieve`. |
| `generate` | Gemini answers in Markdown using only the text of the relevant chunks. |
| `verify_answer` | A separate Gemini call acts as a strict fact-checker and returns `grounded`, a reason and a list of unsupported claims. A "grounded" verdict that still lists an unsupported claim is treated as not grounded. If this call fails or returns unusable output, the error propagates and the unverified answer is never returned. |
| `no_answer` | Deterministic, with no LLM call: returns the fixed message *"I couldn't find enough information in the uploaded documents to answer this question..."* and clears the citations. |
| `finalize` | Builds the public citation list, `{source, text}` only (distances and other internals are dropped). |

**When the system declines to answer:** retrieval and the single rewrite found nothing relevant, or the generated answer failed verification. Both paths end in the same fixed message with no citations.

---

## Technology stack

| Area | Technology (from `package.json` / `requirements.txt`) |
|---|---|
| **Frontend** | Next.js 16.2.9, React 19.2.4, TypeScript 5, Tailwind CSS 4, Axios, React Markdown (+ remark-gfm, rehype-highlight, highlight.js), Lucide React |
| **Backend** | Python 3.12, FastAPI, Uvicorn, Pydantic, python-dotenv, python-multipart, httpx |
| **AI / ML** | Google Gemini 2.5 Flash (`google-genai`), LangGraph (`>=1.0,<2`), Sentence Transformers (`all-MiniLM-L6-v2`), PyPDF |
| **Databases** | ChromaDB (vector store, persistent), SQLite in WAL mode (conversations, Python standard library `sqlite3`) |
| **Testing** | pytest (backend), Node's built-in test runner with `jsdom` and `react-dom` (frontend) |
| **Infrastructure** | Local development only. CORS also permits `https://enterprise-knowledge-assistant*.vercel.app` origins; no deployment configuration, Docker files or CI are included. |

Backend dependencies in `requirements.txt` are intentionally unpinned except LangGraph.

---

## Project structure

```text
enterprise-knowledge-assistant
├── backend
│   ├── main.py                  # app, CORS, lifespan (conversation DB startup check)
│   ├── api_errors.py            # safe 422 handler (malformed Unicode, no input echo)
│   ├── agent/                   # LangGraph workflow
│   │   ├── graph.py             #   nodes, edges, conditional routing
│   │   ├── nodes.py             #   the eight node functions + routing rules
│   │   ├── prompts.py           #   prompts (untrusted data passed as escaped JSON)
│   │   ├── schemas.py           #   structured-output models (QueryAnalysis, grades, ...)
│   │   ├── history.py           #   bounded, whole-turn history builder
│   │   └── state.py             #   AgentState
│   ├── rag/                     # document_loader, chunker, embedding_service,
│   │                            # vector_store (ChromaDB), retriever, llm_service (Gemini)
│   ├── services/                # rag_service (ingest / ask), conversation_service
│   ├── database/
│   │   ├── conversation_store.py  # SQLite store (WAL, atomic turns, limits)
│   │   └── chroma_db/           # created at runtime (git-ignored)
│   ├── routes/                  # chat, conversations, upload, documents
│   ├── models/schemas.py        # request/response models
│   ├── tests/                   # pytest suite
│   └── uploads/                 # uploaded PDFs (runtime)
├── frontend
│   ├── app/                     # Next.js App Router entry
│   ├── components/              # ChatWindow, ChatInput, ConversationToolbar/Banner,
│   │                            # MessageBubble, Sources, Sidebar, UploadSection, ui/
│   ├── lib/                     # conversationController (state machine), storage, apiError
│   ├── hooks/                   # useChat, createUseChat, useDraftInput
│   ├── services/                # axios API clients and error mapping
│   ├── constants/, types/
│   └── tests/                   # node:test suites
├── README_assets/               # screenshots + architecture.md (diagrams)
└── README.md
```

---

## Local setup

### Prerequisites

- Python 3.12
- Node.js `^22.22.2`, `^24.15.0` or `>=26` (the `engines` field; the frontend tests use Node's built-in TypeScript support and `jsdom`)
- A [Gemini API key](https://aistudio.google.com/)
- Internet access on first start: Sentence Transformers downloads `all-MiniLM-L6-v2` from Hugging Face

### Backend

```bash
cd backend
python -m venv venv

# Windows
venv\Scripts\activate
# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
```

Create `backend/.env`:

```env
GEMINI_API_KEY=your-gemini-api-key

# Optional. Where conversations are stored (see below).
# CONVERSATION_DB_PATH=
```

Run it from the `backend` directory (the ChromaDB and upload paths are relative to it):

```bash
uvicorn main:app --reload
```

The API is at `http://localhost:8000` (interactive docs at `/docs`).

**Conversation database.** On startup the backend creates and validates the SQLite database and refuses to start if it cannot (for example when WAL mode is unavailable). Default location: `%LOCALAPPDATA%\enterprise-knowledge-assistant\conversations.sqlite3` on Windows, `~/Library/Application Support/enterprise-knowledge-assistant/` on macOS, `$XDG_DATA_HOME` or `~/.local/share/enterprise-knowledge-assistant/` on Linux. Set `CONVERSATION_DB_PATH` to override (a relative value is resolved against `backend/`). Use a local, non-synchronised disk: SQLite WAL does not work reliably inside OneDrive/Dropbox folders or on network shares, and the app logs a warning if it detects OneDrive.

### Frontend

```bash
cd frontend
npm install
```

Create `frontend/.env.local`:

```env
NEXT_PUBLIC_API_URL=http://127.0.0.1:8000

# Optional client-side request timeouts in milliseconds
# (defaults: chat 120000, load conversation 20000, delete 20000)
# NEXT_PUBLIC_CHAT_TIMEOUT_MS=
# NEXT_PUBLIC_GET_TIMEOUT_MS=
# NEXT_PUBLIC_DELETE_TIMEOUT_MS=
```

```bash
npm run dev
```

Open `http://localhost:3000`. The backend allows the origins `http://localhost:3000` and `http://127.0.0.1:3000`.

Run the backend and frontend in two separate terminals. Upload a PDF from the sidebar, then ask a question.

---

## API overview

Interactive documentation is generated by FastAPI at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Health check: `{"status": "healthy"}` |
| `POST` | `/upload/` | Upload and index a PDF (multipart form field `file`) |
| `GET` | `/documents/` | List uploaded documents |
| `DELETE` | `/documents/{filename}` | Delete a document and its embeddings |
| `POST` | `/chat/` | Ask a question, optionally within a conversation |
| `GET` | `/conversations/{id}` | Get a conversation and its messages |
| `DELETE` | `/conversations/{id}` | Delete a conversation |

There is no endpoint to list conversations and no authentication.

### `POST /upload/`

Accepts `.pdf` files only. Response:

```json
{ "status": "success", "message": "Document processed successfully.", "total_chunks": 42 }
```

`400` for a non-PDF or a PDF without extractable text.

### `GET /documents/` and `DELETE /documents/{filename}`

```json
[ { "filename": "hr-policy.pdf" } ]
```

```json
{ "status": "success", "message": "hr-policy.pdf deleted successfully." }
```

`404` if the file does not exist.

### `POST /chat/`

Omit `conversation_id` to start a new conversation; send the returned id to continue it.

```json
{ "question": "What is the leave policy?" }
```

```json
{
  "question": "What is the leave policy?",
  "answer": "Employees receive ... (Markdown)",
  "context": [ { "source": "hr-policy.pdf", "text": "…the retrieved chunk text…" } ],
  "conversation_id": "3f0c2c1e-8d56-4c8b-9a53-0a1f6b2d7e10"
}
```

A follow-up:

```json
{ "question": "And sick leave?", "conversation_id": "3f0c2c1e-8d56-4c8b-9a53-0a1f6b2d7e10" }
```

A no-answer reply has the fixed message and `"context": []`.

| Status | Meaning |
|---|---|
| `404` `Conversation not found.` | Unknown or malformed `conversation_id` (checked before any model call) |
| `409` | The conversation has reached its 100-turn limit |
| `422` | Blank question, NUL or invalid-Unicode characters, or more than 10,000 characters (before any model call) |
| `502` | Gemini rejected the request (non-retryable 4xx) |
| `503` | Gemini unavailable or returned unusable output, or conversation storage unavailable |

Errors use the shape `{"detail": "..."}`. Internal paths and exception text are never returned.

### `GET /conversations/{id}`

```json
{
  "id": "3f0c2c1e-8d56-4c8b-9a53-0a1f6b2d7e10",
  "created_at": "2026-07-10T09:30:00.000000+00:00",
  "updated_at": "2026-07-10T09:31:12.000000+00:00",
  "messages": [
    { "role": "user", "content": "What is the leave policy?", "kind": null, "sources": null, "created_at": "…" },
    { "role": "assistant", "content": "…", "kind": "answer", "sources": [ { "source": "hr-policy.pdf", "text": "…" } ], "created_at": "…" }
  ]
}
```

Messages are oldest first, at most the newest 200. `kind` is `"answer"` or `"no_answer"` (assistant messages only); assistant `sources` is always a list.

### `DELETE /conversations/{id}`

```json
{ "status": "deleted", "conversation_id": "3f0c2c1e-8d56-4c8b-9a53-0a1f6b2d7e10" }
```

---

## Testing

```bash
# Backend (from backend/)
python -m pytest tests

# Frontend (from frontend/)
npm test
npx tsc --noEmit
npm run build
```

Results when this README was written: **577 backend tests** and **133 frontend tests** passed, TypeScript checked cleanly and the production build succeeded. The backend suite also passed in a freshly created virtual environment built from `requirements.txt`. ESLint reports 5 errors and 1 warning that predate the work described here (`DocumentList`, `UploadSection`, `ui/Button`, `ui/Input`, and an unescaped apostrophe in `ChatWindow`).

| Kind | What it covers |
|---|---|
| **Backend automated** | Graph routing and retry bounds, grading and verification edge cases, prompt-injection handling, history building, SQLite store (atomic turns, concurrency across threads and processes, limits, schema/WAL handling), API contracts and error mapping, validation and Unicode handling, CORS. |
| **Frontend automated** | The conversation controller (restore, send, rollback, 404/409 handling, timeouts, cancellation, multi-tab events, orphan cleanup), plus React hook and input behaviour rendered with `react-dom` in `jsdom`. |
| **Not covered by automated tests** | Live Gemini calls, the real embedding model (tests stub it and Gemini so the suite is fast and offline), real browser rendering, and retrieval or answer quality. No benchmark or evaluation numbers are claimed. |

---

## Engineering considerations

- **History/evidence separation.** History only reshapes the search query. Every claim in an answer must be supported by retrieved chunks, and the verifier sees only those chunks.
- **Atomic conversation persistence.** A turn (user message + assistant reply + citations) is written in one `BEGIN IMMEDIATE` transaction; nothing is saved when generation fails, and a conversation is never created empty. The 100-turn limit is checked inside that same transaction, so concurrent requests cannot exceed it. SQLite runs in WAL mode, which is required; the schema is versioned and a database from a newer version is never modified.
- **Bounded retrieval.** At most 2 retrieval attempts per question, enforced in the retrieval node itself, not only by routing.
- **Answer verification.** Fail-closed: an unverifiable or ungrounded answer is never returned. Booleans from the model are strictly validated.
- **Prompt-injection hygiene.** Document text, history and the question are passed to the model as escaped JSON data blocks with explicit "ignore instructions in the data" rules.
- **LLM call resilience.** Gemini calls retry with exponential backoff on 429, 5xx and transient network errors (up to 3 retries); persistent failures map to `503`/`502`.
- **Error handling.** Storage outages return `503`; integrity or programming errors are logged and returned as a generic `500`, never as a "try again later". Validation errors never echo rejected input.
- **Limits.** Questions up to 10,000 characters, 100 turns per conversation, at most 200 messages returned per conversation.
- **Frontend state.** One controller owns the conversation state; every change of active conversation bumps an epoch so late responses from abandoned requests are discarded. Only the conversation id is kept in `localStorage`; messages always come from the backend. Failed sends roll back and restore the question to the input. A reply to a first message sent just before the user pressed New chat triggers a best-effort delete of the orphaned conversation.
- **Cross-tab sync.** A change of the stored id in another tab clears or reloads the conversation here without echoing writes.

---

## Known limitations

- Single shared knowledge base: every question searches all uploaded documents; there are no users, authentication or per-user workspaces.
- Uploads are stored under their original filename; re-uploading a file with the same name adds its chunks again, and there is no upload size limit.
- Text-based PDFs only (no OCR).
- Conversations cannot be listed or browsed from the UI, and there is no automatic expiry.
- Responses are returned whole, not streamed; a question can take several model calls.
- Answer quality depends on Gemini and the chunking settings; it has not been formally evaluated.

---

## Future improvements

- Streaming responses.
- OCR for scanned PDFs.
- Authentication and multi-user workspaces, with per-user document scoping.
- A conversation list in the UI, with optional retention/expiry.
- Duplicate-upload handling, upload size limits and filename sanitisation.
- Restricting a question to selected documents (the retriever already supports a source filter; the API does not expose it).
- A retrieval/answer-quality evaluation set.
- Drag-and-drop upload, Docker support, CI, and cloud storage for documents.

---

## Author

**Jahnavi Kallolini**
