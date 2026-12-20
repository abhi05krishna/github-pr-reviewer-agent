import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.reviews import router
from app.core import store

AUTH = {"Authorization": "Bearer secret-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    store.init_db(f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("DASHBOARD_TOKEN", "secret-token")
    monkeypatch.setenv("PUBLIC_DEMO_REPOS", "demo/public")
    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


def add(repo, sha, installation_id=7):
    rid = store.claim_review(repo, 1, sha, "delivery-x", "trace-x", want_post=False, installation_id=installation_id)
    store.finish_review(
        rid, "done",
        review={"verdict": "comment", "summary": "s", "comments": []},
        run={"seconds": 2.0, "prompt_tokens": 10, "completion_tokens": 5, "models": ["m"]},
    )
    return rid


def test_private_api_requires_the_token(client):
    add("demo/public", "aaa1111")
    assert client.get("/api/reviews").status_code == 401
    assert client.get("/api/reviews", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/reviews", headers=AUTH).status_code == 200


def test_private_api_is_off_when_no_token_is_configured(client, monkeypatch):
    monkeypatch.delenv("DASHBOARD_TOKEN")
    assert client.get("/api/reviews", headers=AUTH).status_code == 503


def test_one_review_and_a_missing_review(client):
    rid = add("demo/public", "aaa1111")
    assert client.get(f"/api/reviews/{rid}", headers=AUTH).json()["repo"] == "demo/public"
    assert client.get("/api/reviews/999", headers=AUTH).status_code == 404


def test_private_list_can_filter_by_installation(client):
    add("demo/public", "aaa1111", installation_id=7)
    add("other/repo", "bbb2222", installation_id=8)
    rows = client.get("/api/reviews?installation_id=8", headers=AUTH).json()["reviews"]
    assert [r["repo"] for r in rows] == ["other/repo"]


def test_public_api_shows_only_demo_repos_and_hides_internal_ids(client):
    add("demo/public", "aaa1111")
    add("secret/private", "bbb2222")
    rows = client.get("/api/public/reviews").json()["reviews"]
    assert [r["repo"] for r in rows] == ["demo/public"]
    for hidden in ("installation_id", "trace_id", "delivery_id", "github_review_id"):
        assert hidden not in rows[0]


def test_public_api_is_empty_when_no_demo_repos_are_set(client, monkeypatch):
    add("demo/public", "aaa1111")
    monkeypatch.delenv("PUBLIC_DEMO_REPOS")
    assert client.get("/api/public/reviews").json() == {"reviews": []}
    assert client.get("/api/public/metrics").json()["total"] == 0


def test_metrics_counts(client):
    add("demo/public", "aaa1111")
    metrics = client.get("/api/metrics", headers=AUTH).json()
    assert metrics["total"] == 1
    assert metrics["by_verdict"] == {"comment": 1}
    assert metrics["avg_seconds"] == 2.0