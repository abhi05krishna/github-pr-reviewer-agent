import re
from app.models.review import Review
import logging
from app.core.tracing import get_stats

SEVERITY_ORDER = {"blocking": 0, "warning": 1, "suggestion": 2, "nit": 3}
MAX_COMMENTS = 15
MAX_LOW_SEVERITY = 3
MAX_MESSAGE_CHARS = 1200
MAX_SUMMARY_CHARS = 1500

LINK_RE = re.compile(r"https?://\S+")
MENTION_RE = re.compile(r"@(?=\w)")


def clean_text(text: str, limit: int) -> str:
    """Anything the model writes may have been influenced by attacker text,
    so strip links (phishing) and neutralize @mentions (notification spam)."""
    text = LINK_RE.sub("[link removed]", text)
    text = MENTION_RE.sub("@\u200b", text)
    return text[:limit]


def enforce_review_rules(review: Review, diff_lines: dict[str, set[int]]) -> Review:
    """Deterministic checks applied after the model. The model proposes,
    this code decides what is allowed to stand."""
    # 1. Most serious first
    ordered = sorted(review.comments, key=lambda c: SEVERITY_ORDER[c.severity])

    # 2. Keep every blocking/warning comment, but at most MAX_LOW_SEVERITY
    #    nits/suggestions in total
    selected = []
    low_count = 0
    for c in ordered:
        if c.severity in ("nit", "suggestion"):
            low_count += 1
            if low_count > MAX_LOW_SEVERITY:
                continue
        selected.append(c)
    selected = selected[:MAX_COMMENTS]

    # 3. Clean the text and recompute in_diff (never trust the model's value)
    comments = []
    for c in selected:
        in_diff = c.line is not None and c.line in diff_lines.get(c.file, set())
        comments.append(c.model_copy(update={
            "message": clean_text(c.message, MAX_MESSAGE_CHARS),
            "in_diff": in_diff,
        }))

    # 4. Verdict rules
    severities = {c.severity for c in comments}
    verdict = review.verdict
    if "blocking" in severities:
        verdict = "request_changes"
    elif "warning" in severities and verdict == "approve":
        verdict = "comment"
    if review.suspicious_content and verdict == "approve":
        verdict = "comment"  # a human must look at anything that tried to steer the bot

    note = clean_text(review.suspicious_note, 300) if review.suspicious_note else None

    return review.model_copy(update={
        "summary": clean_text(review.summary, MAX_SUMMARY_CHARS),
        "verdict": verdict,
        "comments": comments,
        "suspicious_note": note,
    })

logger = logging.getLogger("review")


def verify_outside_lines(review: Review, evidence) -> Review:
    """For comments on files the PR didn't change, keep the line number only
    if a tool actually showed that line. Otherwise drop it and keep the finding."""
    fixed = []
    for c in review.comments:
        if not c.in_diff and c.line is not None and not evidence.shows(c.file, c.line):
            logger.warning(f"Dropped unverified line number {c.file}:{c.line}")
            get_stats().lines_dropped += 1
            c = c.model_copy(update={"line": None})
        fixed.append(c)
    return review.model_copy(update={"comments": fixed})