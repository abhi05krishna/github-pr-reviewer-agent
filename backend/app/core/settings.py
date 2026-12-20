import os


def settings_for(installation_id: int | None, repo_full_name: str) -> dict:
    """The one place that answers "what are the rules for this installation and repo?"

    Today every installation shares one configuration from environment variables.
    To go multi-tenant later, only this function changes: look up a row per
    installation instead of reading the environment.
    """
    allowed = {r.strip() for r in os.environ.get("REVIEW_ALLOWED_REPOS", "").split(",") if r.strip()}
    return {
        "mode": os.environ.get("REVIEW_POST_MODE", "dry_run"),
        "allowed_repos": allowed,
    }