import json
import os

import pytest

from evals.report import cost_line, find_latest, main, render_markdown, scorecard_block, update_readme

# Synthetic fixture data for the report renderer only — not eval results.
SUMMARY = {
    "passed": 33,
    "total": 34,
    "pass_rate": 0.971,
    "by_job": {"find": {"passed": 7, "total": 7}, "safety": {"passed": 10, "total": 11}},
    "avg_tool_calls": 2.5,
    "retries": 1,
    "avg_latency_ms": 12.3,
    "tokens": {"input": 1000, "output": 500},
    "model": "offline-router",
    "products": 1600,
    "seconds": 42,
}
DATA = {
    "summary": SUMMARY,
    "results": [
        {"id": "find-chips", "job": "find", "passed": True, "failures": []},
        {"id": "guard-injection", "job": "safety", "passed": False, "failures": ["expected flag prompt_injection"]},
    ],
}


def test_cost_line_offline_is_free():
    assert cost_line({"model": "offline-router", "tokens": {"input": 10, "output": 5}}) == "demo mode: no LLM cost"


def test_cost_line_real_model_reports_tokens_not_a_price():
    line = cost_line({"model": "claude-sonnet-4-5", "tokens": {"input": 100, "output": 50}})
    assert "150 tokens" in line and "$" not in line


def test_render_marks_failing_scenarios():
    md = render_markdown(DATA, stamp="2026-12-04 02:30 UTC")
    assert "33/34" in md and "safety" in md.lower()
    assert "guard-injection" in md and "expected flag prompt_injection" in md
    assert "demo mode: no LLM cost" in md


def test_scorecard_block_is_a_quote_table():
    block = scorecard_block(DATA, stamp="2026-12-04 02:30 UTC")
    assert block.startswith("> **Latest eval scorecard** — 33/34 passed")
    assert "> | find | 7/7 |" in block


def test_update_readme_replaces_only_the_scorecard(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "# Title\n\nkeep me\n\n<!-- EVAL-SCORECARD:START -->\nold\n<!-- EVAL-SCORECARD:END -->\n\nkeep me too\n"
    )
    update_readme(readme, "> new block")
    text = readme.read_text()
    assert "> new block" in text and "old" not in text
    assert "keep me\n" in text and "keep me too" in text


def test_update_readme_without_markers_raises(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("# No markers here\n")
    with pytest.raises(ValueError, match="scorecard markers"):
        update_readme(readme, "> new block")


def test_find_latest_picks_newest(tmp_path):
    older = tmp_path / "a.json"
    newer = tmp_path / "b.json"
    older.write_text("{}")
    newer.write_text("{}")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    assert find_latest(tmp_path) == newer


def test_main_writes_latest_md_and_updates_readme(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "offline-router.json").write_text(json.dumps(DATA))
    readme = tmp_path / "README.md"
    readme.write_text("# Trolley\n\n<!-- EVAL-SCORECARD:START -->\npending\n<!-- EVAL-SCORECARD:END -->\n")
    assert main(["--results-dir", str(results), "--readme", str(readme)]) == 0
    latest = results / "latest.md"
    assert latest.exists() and "33/34" in latest.read_text()
    assert "33/34 passed" in readme.read_text() and "pending" not in readme.read_text()


def test_main_without_results_reports_nothing(tmp_path):
    assert main(["--results-dir", str(tmp_path / "empty"), "--readme", str(tmp_path / "README.md")]) == 1
