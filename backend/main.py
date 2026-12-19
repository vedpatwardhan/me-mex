"""FastAPI application entrypoint for the Me-Mex backend graph and agent engine."""

from app.services.app_logging import configure_memex_logging

configure_memex_logging()

from app.api.routes import router as api_router
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Me-Mex Backend", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/")
def read_root():
    """Expose a minimal GET / health payload for uptime probes and local dev checks.

    Returns:
        dict: ``status`` (online) and ``system`` (Me-Mex Engine identifier).
    """
    return {"status": "online", "system": "Me-Mex Engine"}
