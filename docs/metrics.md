# Metrics: what the agent did, in numbers Grafana can read

Traces (PR #1, `src/trolley/agent/tracing.py`) show *what happened in one turn*.
Metrics show *how the agent is doing over time*: how many turns succeed, which tools
get called, how many tokens each turn burns, how often guardrails fire, and how slow
turns are. That is the half of observability Grafana is built for — Prometheus scrapes
numbers, Grafana charts them and alerts on them.

## What was added

| File | What it is |
|---|---|
| [src/trolley/agent/metrics.py](../src/trolley/agent/metrics.py) | `Metrics`: counters + histograms, stdlib only. Records a turn from the `Turn` the agent already returns. Renders Prometheus text exposition and an OTLP/JSON metrics payload. |
| [tests/test_metrics.py](../tests/test_metrics.py) | 13 tests: recording, outcome classification, Prometheus rendering, OTLP shape, export to a local collector, never-raises behaviour. |
| [scripts/run_metrics_demo.py](../scripts/run_metrics_demo.py) | Deterministic demo: six fixed offline turns, prints the exposition, writes [evals/results/metrics-demo.md](../evals/results/metrics-demo.md). |
| [evals/results/metrics-demo.md](../evals/results/metrics-demo.md) | The numbers from a real run of that script (6 turns, 5 ok / 1 blocked, 5 tool calls, 0 errors). |

No new dependencies, no new packages. The OTLP export mirrors `tracing.py`: off
unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set, best-effort, never fails a turn.

## The metrics

| Metric | Type | What it tells you |
|---|---|---|
| `trolley_turns_total{outcome}` | counter | Turns by outcome: `ok`, `retried`, `grounding_failed`, `max_steps`, `blocked`. The headline reliability number. |
| `trolley_tool_calls_total{tool,status}` | counter | Which tools run, and how many error. A spike in `status="error"` is the first thing to alert on. |
| `trolley_llm_tokens_total{kind}` | counter | Input/output tokens. Cost, per turn, without a billing API. |
| `trolley_guardrail_flags_total{flag}` | counter | Guardrail firings by flag (`prompt_injection`, `ungrounded_product`, …). Abuse and grounding health in one chart. |
| `trolley_turn_duration_ms` | histogram | End-to-end turn latency. Buckets 5 ms–10 s, so offline turns and live-model turns fit the same histogram. |
| `trolley_tool_duration_ms{tool}` | histogram | Per-tool latency. Finds the slow tool, not just the slow turn. |

In Grafana terms: `trolley_turns_total` is the RED-style request count (with
`outcome="blocked"` as the rejection signal), the latency histograms give p50/p95
without any extra instrumentation, and the flag counter is the abuse/grounding
dashboard. Point Prometheus at the exposition (or an OTLP collector at the
`/v1/metrics` endpoint) and these are chartable as-is.

## Try it

```bash
python -m pytest tests/test_metrics.py -q
python scripts/run_metrics_demo.py --write-report   # prints exposition, rewrites evals/results/metrics-demo.md
```

To also POST the metrics to a collector (for example a local Grafana Alloy or
OpenTelemetry Collector on `:4318`):

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 python scripts/run_metrics_demo.py
```

## Wiring it into the agent (follow-up, not in this PR)

Recording is deliberately not wired into `agent.py` here: `main` and PR #1's branch
differ in that file, so this PR stays self-contained and mergeable on its own. Once
PR #1 is merged, the wiring is three lines in `TrolleyAgent._finish`:

```python
from .metrics import Metrics

METRICS = Metrics()  # module level, next to the agent

# in _finish, next to trace.export(...):
METRICS.record_turn(turn)
METRICS.export_otlp()
```

`record_turn` is defensive (`getattr` with defaults, never raises), so it works
against both the current `Turn` shape and PR #1's.

## Demo vs live

| | Demo (this PR) | Live |
|---|---|---|
| Model | Offline keyword router, no API key | Anthropic / Azure Foundry provider |
| Catalogue | 8 fixed products in the script | Real Open Food Facts snapshot |
| Latencies | Milliseconds (router, not a model) | Model latency dominates; same buckets apply |
| Backend | None — printed exposition + optional OTLP POST | Prometheus scrape / OTLP collector → Grafana |
| Numbers in the repo | From a real run of the demo script, counts deterministic | Would come from real traffic, not committed |

Nothing here claims production numbers. Every number in
[evals/results/metrics-demo.md](../evals/results/metrics-demo.md) was produced by running
the demo script, and the script fails loudly if the demo stops behaving as designed
(expected outcomes, at least 5 tool calls including a basket add).
