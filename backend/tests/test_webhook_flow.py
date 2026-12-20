import asyncio

import pytest

from app.api import webhooks
from app.core import store, tracing
from app.models.review import Review


@pytest.fixture
def flow(tmp_path, monkeypatch):
    store.init_db(f"sqlite:///{tmp_path / 'flow.db'}")
    monkeypatch.setattr(tracing, "RUNS_FILE", tmp_path / "runs.jsonl")
    monkeypatch.setenv("REVIEW_POST_MODE", "comment")
    monkeypatch.setenv("REVIEW_ALLOWED_REPOS", "o/r")
    for name in ("REVIEW_DEDUPE", "DAILY_REVIEW_LIMIT"):
        monkeypatch.delenv(name, raising=False)

    state = {"analyze": 0, "post": 0, "head": "sha1", "fail": False}

    async def fake_diff(*args):
        return "diff"

    async def fake_analyze(*args):
        state["analyze"] += 1
        if state["fail"]:
            raise RuntimeError("model exploded")
        return Review(summary="s", verdict="comment", comments=[])

    async def fake_post(*args):
        state["post"] += 1
        return {"id": 99}

    async def fake_head(*args):
        return state["head"]

    monkeypatch.setattr(webhooks, "fetch_pr_diff", fake_diff)
    monkeypatch.setattr(webhooks, "analyze_pr", fake_analyze)
    monkeypatch.setattr(webhooks, "post_review", fake_post)
    monkeypatch.setattr(webhooks, "current_head_sha", fake_head)
    return state


def run_pr(sha="sha1", delivery="d1"):
    asyncio.run(webhooks.process_pr(1, "o/r", 5, "branch", sha, "trace", delivery))


def test_review_is_posted_once_and_saved(flow):
    run_pr()
    row = store.list_reviews()[0]
    assert flow["post"] == 1
    assert row["status"] == "done" and row["posted"] is True and row["github_review_id"] == 99
    assert row["installation_id"] == 1


def test_second_delivery_for_the_same_commit_is_skipped(flow):
    run_pr(delivery="d1")
    run_pr(delivery="d2")
    assert flow["analyze"] == 1 and flow["post"] == 1


def test_a_new_commit_is_reviewed_again(flow):
    run_pr(sha="sha1")
    flow["head"] = "sha2"
    run_pr(sha="sha2")
    assert flow["analyze"] == 2 and flow["post"] == 2


def test_over_budget_skips_without_doing_any_work(flow, monkeypatch):
    monkeypatch.setenv("DAILY_REVIEW_LIMIT", "0")
    run_pr()
    assert flow["analyze"] == 0 and store.list_reviews() == []


def test_stale_review_is_saved_but_not_posted(flow):
    flow["head"] = "sha2"          # the PR moved on while we were reviewing sha1
    run_pr(sha="sha1")
    row = store.list_reviews()[0]
    assert flow["post"] == 0
    assert row["status"] == "done" and row["posted"] is False


def test_failed_review_is_recorded_as_failed_and_can_be_retried(flow):
    flow["fail"] = True
    run_pr()
    assert store.list_reviews()[0]["status"] == "failed"
    flow["fail"] = False
    run_pr(delivery="d2")
    assert store.list_reviews()[0]["status"] == "done" and flow["post"] == 1