import json
import logging

from app.core import tracing


def test_trace_id_is_stamped_on_log_records():
    tracing.trace_id_var.set("abc12345")
    record = logging.LogRecord("x", logging.INFO, "f", 1, "msg", None, None)
    assert tracing.TraceFilter().filter(record) is True
    assert record.trace_id == "abc12345"


def test_stats_accumulate_across_calls():
    stats = tracing.start_run("o/r", 5, "t1")
    stats.record_llm("m", 100, 20)
    stats.record_llm("m", 50, 10)
    stats.record_tool("find_usages")
    assert (stats.prompt_tokens, stats.completion_tokens) == (150, 30)
    assert stats.tool_calls == {"find_usages": 1}
    assert tracing.get_stats() is stats


def test_finish_run_writes_one_json_line_without_code(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "RUNS_FILE", tmp_path / "runs.jsonl")
    stats = tracing.start_run("o/r", 5, "t2")
    tracing.finish_run(stats, verdict="comment", comments=1, posted=False, degraded=False, error=False)
    record = json.loads((tmp_path / "runs.jsonl").read_text().splitlines()[0])
    assert record["trace_id"] == "t2" and record["pr"] == 5
    assert "diff" not in record and "message" not in record