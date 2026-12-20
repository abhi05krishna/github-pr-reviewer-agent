import json
import logging
import os
import httpx
from fastapi import APIRouter, Request, HTTPException, BackgroundTasks
from app.core import budget, store
from app.core.settings import settings_for
from app.core.github_auth import verify_webhook_signature
from app.core.github_client import get_installation_token
from app.core.tracing import start_run, finish_run, new_trace_id, trace_id_var
from app.agents.pr_review_agent import analyze_pr
from app.tools.review_poster import post_review

router = APIRouter()
logger = logging.getLogger("webhooks")


def posting_status(installation_id: int | None, repo_full_name: str) -> tuple[bool, str]:
    """Fail closed: posting needs an explicit mode AND an allowlisted repo."""
    cfg = settings_for(installation_id, repo_full_name)
    if cfg["mode"] != "comment":
        return False, f"mode is '{cfg['mode']}', not 'comment'"
    if repo_full_name not in cfg["allowed_repos"]:
        return False, f"{repo_full_name} is not in REVIEW_ALLOWED_REPOS"
    return True, "ok"


def dedupe_enabled() -> bool:
    """On by default. Set REVIEW_DEDUPE=off in .env while developing, so you can
    re-run the same commit as often as you like."""
    return os.environ.get("REVIEW_DEDUPE", "on").strip().lower() != "off"


async def fetch_pr_diff(installation_id: int, repo_full_name: str, pr_number: int) -> str:
    token = await get_installation_token(installation_id)
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3.diff",
            },
        )
        resp.raise_for_status()
        return resp.text


async def current_head_sha(installation_id: int, repo_full_name: str, pr_number: int) -> str:
    """The commit the PR points at right now."""
    token = await get_installation_token(installation_id)
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(
            f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        resp.raise_for_status()
        return resp.json()["head"]["sha"]


async def process_pr(installation_id: int, repo_full_name: str, pr_number: int,
                     head_ref: str, head_sha: str, trace_id: str, delivery_id: str):
    """Runs after the 200 response has already gone back to GitHub."""
    stats = start_run(repo_full_name, pr_number, trace_id)
    can_post, post_reason = posting_status(installation_id, repo_full_name)

    # Check the budget, then take ownership of this commit, before doing any
    # work. If the database is down we cannot promise "no duplicate reviews",
    # so we skip (fail closed); GitHub's redelivery can pick it up later.
    try:
        within_budget, budget_reason = budget.check_budget(installation_id)
        if not within_budget:
            logger.warning(f"Skipped: {budget_reason}")
            return
        review_id = store.claim_review(
            repo_full_name, pr_number, head_sha, delivery_id, trace_id,
            want_post=can_post, force=not dedupe_enabled(), installation_id=installation_id,
        )
    except Exception:
        logger.exception("Budget check or database failed; skipping review (fail closed)")
        return
    if review_id is None:
        logger.info("Skipped: this commit was already reviewed or is being reviewed "
                    "(set REVIEW_DEDUPE=off to force a re-run)")
        return

    review = None
    verdict, comment_count, posted, degraded, error = None, 0, False, False, False
    github_review_id = None
    try:
        diff = await fetch_pr_diff(installation_id, repo_full_name, pr_number)
        logger.info(f"Fetched diff, {len(diff)} characters")

        review = await analyze_pr(installation_id, repo_full_name, pr_number, diff, head_ref)
        verdict, comment_count, degraded = review.verdict, len(review.comments), review.degraded
        logger.info("Review:\n%s", review.model_dump_json(indent=2))

        if review.degraded:
            logger.warning("Review unavailable (agent failed); not posting to GitHub")
        elif can_post:
            latest_sha = await current_head_sha(installation_id, repo_full_name, pr_number)
            if latest_sha != head_sha:
                logger.warning("PR has newer commits since this review started; not posting a stale review")
            else:
                result = await post_review(installation_id, repo_full_name, pr_number, head_sha, review)
                posted = True
                github_review_id = result.get("id")
        else:
            logger.info(f"Posting disabled ({post_reason}): review was not sent to GitHub")
    except Exception:
        error = True
        logger.exception("PR processing failed")
    finally:
        run = finish_run(stats, verdict, comment_count, posted, degraded, error)
        status = "failed" if error else "degraded" if degraded else "done"
        try:
            store.finish_review(
                review_id, status,
                review=review.model_dump() if review else None,
                run=run, posted=posted, github_review_id=github_review_id,
                error_text="processing error, see agent.log" if error else None,
            )
        except Exception:
            logger.exception("Could not save the review to the database")


@router.post("/webhook/github")
async def github_webhook(request: Request, background_tasks: BackgroundTasks):
    body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_webhook_signature(body, signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    event_type = request.headers.get("X-GitHub-Event")
    delivery_id = request.headers.get("X-GitHub-Delivery", "")
    payload = json.loads(body)

    if event_type == "pull_request" and payload.get("action") in ("opened", "synchronize", "reopened"):
        installation_id = payload["installation"]["id"]
        repo_full_name = payload["repository"]["full_name"]
        pr_number = payload["pull_request"]["number"]
        head_ref = payload["pull_request"]["head"]["ref"]
        head_sha = payload["pull_request"]["head"]["sha"]
        trace_id = new_trace_id()
        trace_id_var.set(trace_id)
        logger.info(f"PR event: {repo_full_name}#{pr_number} ({payload['action']})")
        background_tasks.add_task(process_pr, installation_id, repo_full_name, pr_number,
                                  head_ref, head_sha, trace_id, delivery_id)
    else:
        logger.info(f"Ignored event: {event_type} / {payload.get('action')}")

    return {"status": "received"}