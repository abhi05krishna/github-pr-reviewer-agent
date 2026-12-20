import hmac
import os

from fastapi import APIRouter, Header, HTTPException, Query

from app.core import store

router = APIRouter()

# Fields that are safe to show to anyone. Internal IDs (installation, delivery,
# trace) are left out on purpose.
PUBLIC_FIELDS = (
    "id", "repo", "pr_number", "status", "verdict", "summary", "comments",
    "suspicious", "seconds", "llm_calls", "prompt_tokens", "completion_tokens",
    "models", "started_at", "finished_at",
)


def require_token(authorization: str | None):
    """Fail closed: no configured token means the private API stays off."""
    expected = os.environ.get("DASHBOARD_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Dashboard token is not configured")
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    # compare_digest avoids leaking the token through response timing
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing token")


def demo_repos() -> set[str]:
    return {r.strip() for r in os.environ.get("PUBLIC_DEMO_REPOS", "").split(",") if r.strip()}


def public_view(review: dict) -> dict:
    view = {key: review[key] for key in PUBLIC_FIELDS}
    view["head_sha"] = (review["head_sha"] or "")[:7]
    return view


# ---- private: needs the token ----

@router.get("/reviews")
def list_all(limit: int = Query(50, ge=1, le=200), installation_id: int | None = None,
             authorization: str | None = Header(default=None)):
    require_token(authorization)
    return {"reviews": store.list_reviews(limit, installation_id=installation_id)}


@router.get("/reviews/{review_id}")
def get_one(review_id: int, authorization: str | None = Header(default=None)):
    require_token(authorization)
    review = store.get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    return review


@router.get("/metrics")
def private_metrics(installation_id: int | None = None, authorization: str | None = Header(default=None)):
    require_token(authorization)
    return store.metrics(installation_id=installation_id)


# ---- public: only repos listed in PUBLIC_DEMO_REPOS ----

@router.get("/public/reviews")
def public_reviews(limit: int = Query(20, ge=1, le=100)):
    repos = demo_repos()
    if not repos:
        return {"reviews": []}
    return {"reviews": [public_view(r) for r in store.list_reviews(limit, repos=repos)]}


@router.get("/public/metrics")
def public_metrics():
    return store.metrics(repos=demo_repos())