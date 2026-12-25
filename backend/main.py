import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from routes.chat import router as chat_router
from routes.upload import router as upload_router
from routes.documents import router as documents_router
from routes.conversations import router as conversations_router

from api_errors import install_exception_handlers
from database import conversation_store
from models.schemas import HealthResponse

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create/validate the conversation database (path, WAL, schema version)
    # before serving anything, so a broken setup stops the application here
    # instead of surfacing as a 503 after a paid model call. This is the same
    # init_db() the store uses lazily; it records the path as initialized, so
    # no second initialization happens. The path comes from the usual
    # resolution (CONVERSATION_DB_PATH, else the per-user data directory).
    try:
        db_path = conversation_store.init_db()

    except Exception as exc:
        logger.critical("Conversation database could not be initialized: %s",
                        exc, exc_info=True)
        raise RuntimeError(
            "Startup aborted: the conversation database could not be "
            f"initialized ({type(exc).__name__}: {exc}). Check "
            f"{conversation_store.DB_PATH_ENV} and the storage location."
        ) from exc

    logger.info("Conversation database ready at %s", db_path)

    yield


app = FastAPI(
    title="Enterprise Knowledge Assistant",
    description="AI-powered document intelligence platform using RAG and Gemini",
    version="1.0.0",
    lifespan=lifespan
)

install_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    # Exact origins for local development (the README's `npm run dev`), plus
    # a pattern for Vercel deployments and previews. No wildcard.
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_origin_regex=r"https://enterprise-knowledge-assistant.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", tags=["Home"])
def home():
    return {
        "message": "Enterprise Knowledge Assistant API"
    }


@app.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"]
)
def health():
    return HealthResponse(status="healthy")


app.include_router(upload_router)
app.include_router(chat_router)
app.include_router(documents_router)
app.include_router(conversations_router)