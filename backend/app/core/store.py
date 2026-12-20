import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import Counter

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    create_engine,
    func,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[2]
STALE_RUNNING_MINUTES = 10   # a "running" review older than this is assumed to belong to a crashed process

_engine = None
_Session = None


def utcnow() -> datetime:
    """Naive UTC time. SQLite drops timezone info, so everything is stored as UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class ReviewRecord(Base):
    """One row per (repo, PR, commit). The unique constraint is what makes
    'review each commit once' safe even when two webhooks arrive together."""

    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("repo", "pr_number", "head_sha", name="uq_review_commit"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo: Mapped[str] = mapped_column(String(200))
    pr_number: Mapped[int] = mapped_column(Integer)
    head_sha: Mapped[str] = mapped_column(String(64))
    installation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delivery_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(16))          # running | done | degraded | failed
    verdict: Mapped[str | None] = mapped_column(String(20), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    comments_json: Mapped[str] = mapped_column(Text, default="[]")
    suspicious: Mapped[bool] = mapped_column(Boolean, default=False)
    posted: Mapped[bool] = mapped_column(Boolean, default=False)
    github_review_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    llm_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    models_json: Mapped[str] = mapped_column(Text, default="[]")
    error_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


def init_db(url: str | None = None):
    """Create the engine and tables. The URL comes from DATABASE_URL, so the
    same code runs on local SQLite and on a hosted Postgres."""
    global _engine, _Session
    url = url or os.environ.get("DATABASE_URL") or f"sqlite:///{BACKEND_DIR / 'reviews.db'}"
    options = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    _engine = create_engine(url, **options)
    Base.metadata.create_all(_engine)
    _Session = sessionmaker(_engine, expire_on_commit=False)
    logging.getLogger("startup").info("Database ready: %s", _engine.url.render_as_string(hide_password=True))
    return _engine


def _session() -> Session:
    if _Session is None:
        init_db()
    return _Session()


def claim_review(repo, pr_number, head_sha, delivery_id, trace_id, want_post: bool, force: bool = False, installation_id: int | None = None):
    """Try to take ownership of reviewing this commit.

    Returns the row id if the caller should review, or None if this commit was
    already handled (or is being handled right now by someone else).

    Step 1: INSERT. The unique constraint lets exactly one of several
            simultaneous callers win.
    Step 2: if a row already exists, take it over only when it is retryable,
            using one atomic UPDATE ... WHERE (a compare-and-set), so two
            callers cannot both take over the same row.
    """
    with _session() as s:
        s.add(ReviewRecord(
            repo=repo, pr_number=pr_number, head_sha=head_sha, delivery_id=delivery_id, installation_id=installation_id,
            trace_id=trace_id, status="running", started_at=utcnow(),
        ))
        try:
            s.commit()
        except IntegrityError:
            s.rollback()
        else:
            return s.scalar(select(ReviewRecord.id).where(
                ReviewRecord.repo == repo, ReviewRecord.pr_number == pr_number,
                ReviewRecord.head_sha == head_sha))

        if force:
            retryable = true()
        else:
            cutoff = utcnow() - timedelta(minutes=STALE_RUNNING_MINUTES)
            conditions = [
                ReviewRecord.status.in_(("failed", "degraded")),
                and_(ReviewRecord.status == "running", ReviewRecord.started_at < cutoff),
            ]
            if want_post:
                # Reviewed earlier in dry-run mode, now posting is on: do it again
                conditions.append(and_(ReviewRecord.status == "done", ReviewRecord.posted.is_(False)))
            retryable = or_(*conditions)

        result = s.execute(
            update(ReviewRecord)
            .where(ReviewRecord.repo == repo, ReviewRecord.pr_number == pr_number,
                   ReviewRecord.head_sha == head_sha, retryable)
            .values(status="running", delivery_id=delivery_id, installation_id=installation_id, trace_id=trace_id,
                    started_at=utcnow(), finished_at=None, error_text=None)
        )
        s.commit()
        if result.rowcount != 1:
            return None
        return s.scalar(select(ReviewRecord.id).where(
            ReviewRecord.repo == repo, ReviewRecord.pr_number == pr_number,
            ReviewRecord.head_sha == head_sha))


def finish_review(review_id, status, review: dict | None = None, run: dict | None = None,
                  posted: bool = False, github_review_id: int | None = None, error_text: str | None = None):
    """Save the outcome. `review` is Review.model_dump(); `run` is the run summary."""
    review = review or {}
    run = run or {}
    with _session() as s:
        row = s.get(ReviewRecord, review_id)
        if row is None:
            return
        row.status = status
        row.verdict = review.get("verdict")
        row.summary = review.get("summary")
        row.comments_json = json.dumps(review.get("comments", []))
        row.suspicious = bool(review.get("suspicious_content", False))
        row.posted = posted
        row.github_review_id = github_review_id
        row.seconds = run.get("seconds")
        row.llm_calls = run.get("llm_calls")
        row.prompt_tokens = run.get("prompt_tokens")
        row.completion_tokens = run.get("completion_tokens")
        row.models_json = json.dumps(run.get("models", []))
        row.error_text = error_text
        row.finished_at = utcnow()
        s.commit()


def _to_dict(r: ReviewRecord) -> dict:
    return {
        "id": r.id, "repo": r.repo, "pr_number": r.pr_number, "head_sha": r.head_sha, "installation_id": r.installation_id,
        "status": r.status, "verdict": r.verdict, "summary": r.summary,
        "comments": json.loads(r.comments_json or "[]"), 
        "suspicious": r.suspicious, "posted": r.posted, "github_review_id": r.github_review_id,
        "seconds": r.seconds, "llm_calls": r.llm_calls,
        "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
        "models": json.loads(r.models_json or "[]"), "trace_id": r.trace_id,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


# def list_reviews(limit: int = 50) -> list[dict]:
#     with _session() as s:
#         rows = s.scalars(select(ReviewRecord).order_by(ReviewRecord.started_at.desc()).limit(limit)).all()    #latest review commit 
#         return [_to_dict(r) for r in rows]

def list_reviews(limit: int = 50, installation_id: int | None = None, repos=None) -> list[dict]:
    """Newest first. Optionally limited to one installation and/or a set of repos."""
    query = select(ReviewRecord).order_by(ReviewRecord.started_at.desc()).limit(limit)
    if installation_id is not None:
        query = query.where(ReviewRecord.installation_id == installation_id)
    if repos is not None:
        query = query.where(ReviewRecord.repo.in_(list(repos)))
    with _session() as s:
        return [_to_dict(r) for r in s.scalars(query).all()]


def usage_since(since: datetime, installation_id: int | None = None) -> dict:
    """How many reviews were started, and how many tokens were used, since a moment in time."""
    tokens = func.coalesce(ReviewRecord.prompt_tokens, 0) + func.coalesce(ReviewRecord.completion_tokens, 0)
    query = select(func.count(ReviewRecord.id), func.coalesce(func.sum(tokens), 0)).where(
        ReviewRecord.started_at >= since)
    if installation_id is not None:
        query = query.where(ReviewRecord.installation_id == installation_id)
    with _session() as s:
        count, total_tokens = s.execute(query).one()
    return {"reviews": int(count), "tokens": int(total_tokens)}


def metrics(installation_id: int | None = None, repos=None) -> dict:
    """Simple numbers for the dashboard, computed over the latest 1000 reviews."""
    rows = list_reviews(limit=1000, installation_id=installation_id, repos=repos)
    finished = [r for r in rows if r["status"] == "done"]

    def average(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 2) if values else None

    return {
        "total": len(rows),
        "by_status": dict(Counter(r["status"] for r in rows)),
        "by_verdict": dict(Counter(r["verdict"] for r in finished if r["verdict"])),
        "posted": sum(1 for r in rows if r["posted"]),
        "suspicious": sum(1 for r in rows if r["suspicious"]),
        "avg_seconds": average(r["seconds"] for r in finished),
        "avg_prompt_tokens": average(r["prompt_tokens"] for r in finished),
        "avg_completion_tokens": average(r["completion_tokens"] for r in finished),
    }


def get_review(review_id: int) -> dict | None:
    with _session() as s:
        row = s.get(ReviewRecord, review_id)
        return _to_dict(row) if row else None