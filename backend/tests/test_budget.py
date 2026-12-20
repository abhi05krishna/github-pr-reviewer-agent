from datetime import timedelta

import pytest

from app.core import budget, store


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    store.init_db(f"sqlite:///{tmp_path / 'budget.db'}")
    for name in ("DAILY_REVIEW_LIMIT", "DAILY_TOKEN_LIMIT", "INSTALLATION_DAILY_REVIEW_LIMIT"):
        monkeypatch.delenv(name, raising=False)


def add_review(sha, installation_id=1, tokens=100):
    rid = store.claim_review("o/r", 5, sha, "d", "t", want_post=False, installation_id=installation_id)
    store.finish_review(rid, "done", run={"prompt_tokens": tokens, "completion_tokens": 0})
    return rid


def test_empty_database_is_within_budget():
    assert budget.check_budget(1) == (True, "ok")


def test_global_review_limit(monkeypatch):
    monkeypatch.setenv("DAILY_REVIEW_LIMIT", "2")
    add_review("a")
    add_review("b")
    ok, reason = budget.check_budget(1)
    assert not ok and "global review limit" in reason


def test_token_limit(monkeypatch):
    monkeypatch.setenv("DAILY_TOKEN_LIMIT", "150")
    add_review("a", tokens=100)
    add_review("b", tokens=100)
    ok, reason = budget.check_budget(1)
    assert not ok and "token limit" in reason


def test_installation_limit_only_blocks_that_installation(monkeypatch):
    monkeypatch.setenv("INSTALLATION_DAILY_REVIEW_LIMIT", "1")
    add_review("a", installation_id=1)
    assert budget.check_budget(1)[0] is False
    assert budget.check_budget(2)[0] is True


def test_reviews_older_than_a_day_do_not_count(monkeypatch):
    monkeypatch.setenv("DAILY_REVIEW_LIMIT", "1")
    rid = add_review("a")
    with store._session() as s:
        s.get(store.ReviewRecord, rid).started_at = store.utcnow() - timedelta(days=2)
        s.commit()
    assert budget.check_budget(1)[0] is True


def test_invalid_limit_value_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("DAILY_REVIEW_LIMIT", "not-a-number")
    assert budget.check_budget(1)[0] is True