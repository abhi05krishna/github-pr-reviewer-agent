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

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.webhooks import router as webhook_router







app = FastAPI(title="PR Review Agent API")

# CORS: only your dashboard (once built) should be allowed to call this API.
# Locked down even in dev so the habit is already correct before deployment.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",   # your Next.js dashboard, later
    ],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

app.include_router(webhook_router, prefix="/api")


@app.get("/health")
def health():
    """Simple liveness check — hosting platforms and you will both use this."""
    return {"status": "ok"}