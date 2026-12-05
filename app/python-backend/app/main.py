import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.blocking import READ_EXECUTOR, shutdown_executors
from app.core.config import settings
from app.db.mongodb import close_mongodb, init_db_indexes

from app.api.v1.routes import router
from app.api.v1.agent_chat import router as agent_chat_router
from app.api.v1.billing_routes import billing_router
from app.api.v1.ai_provider_routes import ai_manager_router
from app.api.v1.connections import router as connections_router
from app.api.v1.shopify_oauth import router as shopify_oauth_router


_BACKGROUND_TASKS: set[asyncio.Task] = set()


def track_background_task(task: asyncio.Task) -> asyncio.Task:
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


@asynccontextmanager
async def lifespan(_app: FastAPI):
    loop = asyncio.get_running_loop()
    loop.set_default_executor(READ_EXECUTOR)
    try:
        init_db_indexes()
    except Exception:
        pass
    try:
        yield
    finally:
        for task in list(_BACKGROUND_TASKS):
            if not task.done():
                task.cancel()
        if _BACKGROUND_TASKS:
            await asyncio.gather(*list(_BACKGROUND_TASKS), return_exceptions=True)
        shutdown_executors()
        try:
            close_mongodb()
        except Exception:
            pass


app = FastAPI(
    title="ProductRank AI – Autonomous Product SEO Management Agent",
    description=(
        "Audits Shopify product catalog data, identifies missing "
        "information, and prepares AI-generated description "
        "and SEO improvements for merchant approval."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# Cross-origin access: allow configured production origins and any local dev origin on localhost/127.0.0.1
configured_origins = [
    origin.strip().rstrip("/")
    for origin in settings.CORS_ORIGINS.split(",")
    if origin.strip()
]
# Ensure default Vite and dev origins are included
default_dev_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
allowed_origins = list(dict.fromkeys(configured_origins + default_dev_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["*"],
)

# External application connection APIs
app.include_router(
    connections_router,
    prefix="/api/v1",
)
# Commerce readiness API
app.include_router(
    router,
    prefix="/api/v1",
)

# New natural-language agent API
app.include_router(
    agent_chat_router,
    prefix="/api/v1",
)

# Shopify merchant connection & OAuth APIs
app.include_router(
    shopify_oauth_router,
    prefix="/api/v1",
)

# Billing, credits & BYOK APIs
app.include_router(
    billing_router,
    prefix="/api/v1",
)

# PRO-exclusive Universal AI Provider Manager APIs
app.include_router(
    ai_manager_router,
    prefix="/api/v1",
)


@app.get("/")
async def root():
    return {
        "status": "running",
        "message": "Shopify AI Commerce Readiness Agent is running.",
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        timeout_graceful_shutdown=5,
    )