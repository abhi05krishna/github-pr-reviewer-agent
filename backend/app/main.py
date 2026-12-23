from dotenv import load_dotenv

# Must run before any import that reads environment variables.
load_dotenv()

import logging
import os

from app.core.tracing import configure_logging

configure_logging()
logging.getLogger("startup").info(
    "Settings: post_mode=%s, allowed_repos=%s, models=%s",
    os.environ.get("REVIEW_POST_MODE", "dry_run"),
    os.environ.get("REVIEW_ALLOWED_REPOS", "(none)"),
    os.environ.get("LLM_MODELS", "(default chain)"),
)

from app.core import store

store.init_db()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.webhooks import router as webhook_router
from app.api.reviews import router as reviews_router
from app.dashboard import mount_dashboard

app = FastAPI(title="PR Review Agent API")

# CORS: only your own pages should be allowed to call this API from a browser.
# The dashboard is served by this same app, so it needs no CORS entry.
# Add any other site's address to ALLOWED_ORIGINS in .env (comma-separated).
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000").split(",") if o.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

app.include_router(webhook_router, prefix="/api")
app.include_router(reviews_router, prefix="/api")
mount_dashboard(app)


@app.get("/health")
def health():
    """Simple liveness check, for hosting platforms and for you."""
    return {"status": "ok"}
