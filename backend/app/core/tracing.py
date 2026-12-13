import contextvars
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
LOG_FILE = BACKEND_DIR / "agent.log"
RUNS_FILE = BACKEND_DIR / "runs.jsonl"
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] [%(trace_id)s] %(message)s"

trace_id_var = contextvars.ContextVar("trace_id", default="-")
stats_var = contextvars.ContextVar("run_stats", default=None)


class TraceFilter(logging.Filter):
    """Stamps the current trace ID onto every log record."""

    def filter(self, record):
        record.trace_id = trace_id_var.get()
        return True


def configure_logging():
    """Call once at startup. The filter sits on the handlers (not the loggers)
    so it also covers records from httpx, groq and uvicorn."""
    handlers = [logging.StreamHandler(), logging.FileHandler(LOG_FILE, encoding="utf-8")]
    formatter = logging.Formatter(LOG_FORMAT)
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(TraceFilter())
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def new_trace_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class RunStats:
    trace_id: str
    repo: str = ""
    pr: int = 0
    started: float = field(default_factory=time.perf_counter)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    models: list = field(default_factory=list)
    tool_calls: dict = field(default_factory=dict)
    duplicates_blocked: int = 0
    lines_dropped: int = 0
    model_switches: int = 0

    def record_llm(self, model: str, prompt_tokens: int, completion_tokens: int):
        self.llm_calls += 1
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        if model not in self.models:
            self.models.append(model)

    def record_tool(self, name: str):
        self.tool_calls[name] = self.tool_calls.get(name, 0) + 1


def start_run(repo: str, pr: int, trace_id: str | None = None) -> RunStats:
    stats = RunStats(trace_id=trace_id or new_trace_id(), repo=repo, pr=pr)
    trace_id_var.set(stats.trace_id)
    stats_var.set(stats)
    return stats


def get_stats() -> RunStats:
    """The current run's stats, or a throwaway object when no run is active
    (so tests and stray code paths never crash)."""
    stats = stats_var.get()
    return stats if stats is not None else RunStats(trace_id="-")


def finish_run(stats: RunStats, verdict, comments: int, posted: bool, degraded: bool, error: bool):
    record = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trace_id": stats.trace_id,
        "repo": stats.repo,
        "pr": stats.pr,
        "verdict": verdict,
        "comments": comments,
        "posted": posted,
        "degraded": degraded,
        "error": error,
        "seconds": round(time.perf_counter() - stats.started, 2),
        "llm_calls": stats.llm_calls,
        "prompt_tokens": stats.prompt_tokens,
        "completion_tokens": stats.completion_tokens,
        "models": stats.models,
        "tool_calls": stats.tool_calls,
        "duplicates_blocked": stats.duplicates_blocked,
        "lines_dropped": stats.lines_dropped,
        "model_switches": stats.model_switches,
    }
    logging.getLogger("summary").info("Run summary: %s", json.dumps(record))
    with open(RUNS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return record