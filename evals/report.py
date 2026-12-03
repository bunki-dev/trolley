"""Render the eval scorecard from the JSON the grader writes.

    python -m evals.run --safety-must-pass --min-pass 0.9   # writes evals/results/<model>.json
    python -m evals.report                                  # writes evals/results/latest.md + README scorecard

No LLM, no network, no secrets: it only reads the grader's JSON. Cost is
reported honestly — the offline router spends nothing ("demo mode: no LLM
cost"); a real-model run reports its token counts and leaves cost to provider
billing, because this repo carries no price table to go stale.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).parent
START = "<!-- EVAL-SCORECARD:START -->"
END = "<!-- EVAL-SCORECARD:END -->"


def find_latest(results_dir: Path) -> Path | None:
    """The most recently written <model>.json in the results dir, if any."""
    files = [p for p in results_dir.glob("*.json") if p.is_file()]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def cost_line(summary: dict) -> str:
    """What the run cost. Offline is free; a real model reports tokens only."""
    if summary.get("model") == "offline-router":
        return "demo mode: no LLM cost"
    tokens = summary.get("tokens") or {}
    total = (tokens.get("input") or 0) + (tokens.get("output") or 0)
    return f"{total} tokens ({tokens.get('input', 0)} in / {tokens.get('output', 0)} out); cost from provider billing"


def _job_rows(by_job: dict) -> list[str]:
    return [f"| {job} | {v.get('passed', 0)}/{v.get('total', 0)} |" for job, v in sorted(by_job.items())]


def scorecard_block(data: dict, *, stamp: str) -> str:
    """The text that goes between the EVAL-SCORECARD markers in the README."""
    summary = data["summary"]
    by_job = summary.get("by_job") or {}
    safety = by_job.get("safety") or {}
    pct = round((summary.get("pass_rate") or 0) * 100, 1)
    lines = [
        f"> **Latest eval scorecard** — {summary.get('passed', 0)}/{summary.get('total', 0)} passed "
        f"({pct}%) · safety {safety.get('passed', 0)}/{safety.get('total', 0)} "
        f"· model `{summary.get('model', '?')}` · {stamp}",
        ">",
        "> | Job | Passed |",
        "> | --- | --- |",
        *[f"> {row}" for row in _job_rows(by_job)],
        ">",
        f"> Avg latency {summary.get('avg_latency_ms', '?')} ms/scenario · "
        f"{summary.get('avg_tool_calls', '?')} tool calls/scenario · "
        f"{summary.get('retries', 0)} grounding retries · "
        f"Cost: {cost_line(summary)}",
        ">",
        "> Full results: [evals/results/latest.md](evals/results/latest.md) · "
        "run nightly by [.github/workflows/eval-report.yml](.github/workflows/eval-report.yml)",
    ]
    return "\n".join(lines)


def render_markdown(data: dict, *, stamp: str, run_url: str | None = None, commit: str | None = None) -> str:
    """The full per-run report written to evals/results/latest.md."""
    summary = data["summary"]
    by_job = summary.get("by_job") or {}
    safety = by_job.get("safety") or {}
    pct = round((summary.get("pass_rate") or 0) * 100, 1)
    failing = [r for r in data.get("results") or [] if not r.get("passed")]
    lines = [
        f"# Eval results — {summary.get('model', '?')}",
        "",
        f"- **Run:** {stamp} · model `{summary.get('model', '?')}` · {summary.get('products', '?')} products",
        f"- **Passed:** {summary.get('passed', 0)}/{summary.get('total', 0)} ({pct}%)",
        f"- **Safety:** {safety.get('passed', 0)}/{safety.get('total', 0)} "
        f"(must be {safety.get('total', 0)}/{safety.get('total', 0)})",
        f"- **Avg latency:** {summary.get('avg_latency_ms', '?')} ms/scenario · "
        f"**tool calls:** {summary.get('avg_tool_calls', '?')}/scenario · "
        f"**grounding retries:** {summary.get('retries', 0)}",
        f"- **Cost:** {cost_line(summary)}",
    ]
    if run_url:
        lines.append(f"- **Workflow run:** {run_url}")
    if commit:
        lines.append(f"- **Commit:** `{commit}`")
    lines += [
        "",
        "Graded in code against the reply, the tool trace, guardrail flags and the "
        "store's state — no LLM judge. Run with `python -m evals.run`.",
        "",
        "## By job",
        "",
        "| Job | Passed | Total |",
        "| --- | --- | --- |",
    ]
    for job, v in sorted(by_job.items()):
        lines.append(f"| {job} | {v.get('passed', 0)} | {v.get('total', 0)} |")
    lines += ["", "## Failing scenarios", ""]
    if not failing:
        lines.append("None — all scenarios passed.")
    for r in failing:
        lines.append(f"- `{r.get('id', '?')}` ({r.get('job', '?')}): {'; '.join(r.get('failures') or ['no detail'])}")
    return "\n".join(lines) + "\n"


def update_readme(readme: Path, block: str) -> None:
    """Replace the text between the scorecard markers; nothing else in the file moves."""
    text = readme.read_text()
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not pattern.search(text):
        raise ValueError(f"{readme} has no {START} / {END} scorecard markers")
    readme.write_text(pattern.sub(f"{START}\n{block}\n{END}", text, count=1))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results-dir", default=str(HERE / "results"))
    ap.add_argument("--readme", default=str(HERE.parent / "README.md"))
    ap.add_argument("--run-url", default=os.getenv("EVAL_RUN_URL"))
    ap.add_argument("--commit", default=os.getenv("EVAL_COMMIT"))
    args = ap.parse_args(argv)

    latest = find_latest(Path(args.results_dir))
    if latest is None:
        print("No eval results found; nothing to report.")
        return 1
    data = json.loads(latest.read_text())
    stamp = datetime.fromtimestamp(latest.stat().st_mtime, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    out = Path(args.results_dir) / "latest.md"
    out.write_text(render_markdown(data, stamp=stamp, run_url=args.run_url, commit=args.commit))
    readme = Path(args.readme)
    if readme.exists():
        update_readme(readme, scorecard_block(data, stamp=stamp))
    print(f"Wrote {out} ({data['summary']['passed']}/{data['summary']['total']} passed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
