import pytest
import threading

from app.core import store


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    store.init_db(f"sqlite:///{tmp_path / 'test.db'}")


def claim(**overrides):
    args = dict(repo="o/r", pr_number=5, head_sha="abc", delivery_id="d1",
                trace_id="t1", want_post=False, force=False)
    args.update(overrides)
    return store.claim_review(**args)


def test_first_claim_wins_and_the_second_is_skipped():
    assert claim() is not None
    assert claim(delivery_id="d2") is None


def test_a_different_commit_is_a_new_review():
    assert claim() is not None
    assert claim(head_sha="def") is not None


def test_failed_review_can_be_retried_on_the_same_row():
    rid = claim()
    store.finish_review(rid, "failed", error_text="boom")
    assert claim() == rid


def test_done_and_posted_is_never_repeated():
    rid = claim()
    store.finish_review(rid, "done", posted=True)
    assert claim(want_post=True) is None


def test_done_but_not_posted_is_retried_only_when_posting_is_enabled():
    rid = claim()
    store.finish_review(rid, "done", posted=False)
    assert claim(want_post=False) is None
    assert claim(want_post=True) == rid


def test_stale_running_review_can_be_taken_over(monkeypatch):
    rid = claim()
    monkeypatch.setattr(store, "STALE_RUNNING_MINUTES", -1)   # treat everything as stale
    assert claim() == rid


def test_a_fresh_running_review_is_not_taken_over():
    assert claim() is not None
    assert claim() is None


def test_force_always_takes_over():
    rid = claim()
    store.finish_review(rid, "done", posted=True)
    assert claim(force=True) == rid


def test_review_is_saved_and_listed():
    rid = claim()
    store.finish_review(
        rid, "done",
        review={"verdict": "comment", "summary": "s", "comments": [{"file": "a.py"}], "suspicious_content": True},
        run={"seconds": 1.5, "llm_calls": 2, "prompt_tokens": 100, "completion_tokens": 10, "models": ["m"]},
    )
    row = store.list_reviews()[0]
    assert row["verdict"] == "comment" and row["comments"] == [{"file": "a.py"}]
    assert row["suspicious"] is True and row["models"] == ["m"] and row["seconds"] == 1.5
    assert store.get_review(rid)["id"] == rid

def test_parallel_claims_have_exactly_one_winner():
    barrier = threading.Barrier(12)
    results = []

    def worker(i):
        barrier.wait()          # all threads start at the same instant
        results.append(claim(delivery_id=f"d{i}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len([r for r in results if r is not None]) == 1