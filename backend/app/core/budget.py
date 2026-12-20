import os
from datetime import timedelta

from app.core import store


def _limit(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def check_budget(installation_id: int | None) -> tuple[bool, str]:
    """Is there room in the last 24 hours for one more review?

    A soft limit: tokens are only known after a review finishes, and two
    reviews starting together can both pass. That is fine for a cost guard.
    Set the limits below your provider's real allowance, so ours trips first.
    """
    since = store.utcnow() - timedelta(hours=24)

    total = store.usage_since(since)
    if total["reviews"] >= _limit("DAILY_REVIEW_LIMIT", 40):
        return False, "global review limit reached for the last 24 hours"
    if total["tokens"] >= _limit("DAILY_TOKEN_LIMIT", 400000):
        return False, "global token limit reached for the last 24 hours"

    mine = store.usage_since(since, installation_id)
    if mine["reviews"] >= _limit("INSTALLATION_DAILY_REVIEW_LIMIT", 20):
        return False, f"installation {installation_id} reached its review limit for the last 24 hours"
    return True, "ok"