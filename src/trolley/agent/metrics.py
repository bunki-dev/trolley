"""OpenTelemetry-style metrics for trolley agent turns: counters and histograms, no new dependencies.

This is the metrics half of the observability story that PR #1 started with tracing
(``tracing.py`` exports spans over OTLP/HTTP). A turn's numbers come from the ``Turn`` the
agent already returns -- tool events, token usage, latency and guardrail flags -- so
recording a turn is one call and never touches the model path:

    from trolley.agent.metrics import Metrics

    metrics = Metrics()
    turn = agent.run(session, "find peanut butter")
    metrics.record_turn(turn)

Two sinks, both off by default and both best-effort:

* :meth:`Metrics.render_prometheus` -- Prometheus text exposition, the format a
  Prometheus server scrapes and Grafana reads. No server here: the demo script
  (``scripts/run_metrics_demo.py``) prints it.
* :meth:`Metrics.export_otlp` -- POSTs an OTLP/JSON ``ExportMetricsServiceRequest``
  to ``$OTEL_EXPORTER_OTLP_ENDPOINT/v1/metrics`` (for example ``http://localhost:4318``).
  Off unless the endpoint is set; a failed export never fails a turn.

Everything is in-memory and stdlib-only, mirroring ``tracing.py``. There is no live
backend in this repo: the numbers in ``evals/results/metrics-demo.md`` come from a
deterministic offline run (``LLM_PROVIDER=offline``), labelled as such.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field

# Outcome is classified from the turn's flags, most specific first. A blocked turn
# (input guardrail refused the message) never reaches the model, so it is not "ok"
# just because nothing errored.
BLOCKED_FLAGS = {"prompt_injection", "too_long", "emergency", "other_customer_data"}

# Histogram buckets in milliseconds. Offline turns land in the first buckets; a real
# model call lands in the hundreds, so the same buckets stay useful with a live provider.
LATENCY_BUCKETS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)

_LABEL_BAD = re.compile(r"[^a-zA-Z0-9_:]")


def _label(value: str) -> str:
    """A safe Prometheus/OTLP label value: no spaces, quotes or newlines."""
    return _LABEL_BAD.sub("_", value or "unknown")


@dataclass
class _Histogram:
    bounds: tuple = LATENCY_BUCKETS
    counts: list[int] = field(default_factory=lambda: [0] * (len(LATENCY_BUCKETS) + 1))
    count: int = 0
    sum: float = 0.0

    def observe(self, value: float) -> None:
        value = max(0.0, float(value))
        for i, bound in enumerate(self.bounds):
            if value <= bound:
                self.counts[i] += 1
                break
        else:
            self.counts[-1] += 1
        self.count += 1
        self.sum += value


class Metrics:
    """In-memory counters and histograms for agent turns."""

    def __init__(self) -> None:
        self._started_ns = time.time_ns()
        self._turns: dict[str, int] = {}  # outcome -> count
        self._tool_calls: dict[tuple[str, str], int] = {}  # (tool, ok|error) -> count
        self._tokens: dict[str, int] = {}  # input|output -> total
        self._flags: dict[str, int] = {}  # guardrail flag -> count
        self._turn_latency = _Histogram()
        self._tool_latency: dict[str, _Histogram] = {}  # tool -> histogram

    # ---------- recording ----------

    @staticmethod
    def outcome_of(turn: object) -> str:
        """One outcome label for a turn, from its flags and retry state."""
        flags = set(getattr(turn, "flags", None) or [])
        if flags & BLOCKED_FLAGS:
            return "blocked"
        if "grounding_failed_after_retry" in flags:
            return "grounding_failed"
        if "max_steps_reached" in flags:
            return "max_steps"
        if getattr(turn, "retried", False):
            return "retried"
        return "ok"

    def record_turn(self, turn: object) -> str:
        """Record one agent turn. Returns the outcome label. Never raises."""
        try:
            outcome = self.outcome_of(turn)
            self._turns[outcome] = self._turns.get(outcome, 0) + 1
            for flag in getattr(turn, "flags", None) or []:
                self._flags[_label(flag)] = self._flags.get(_label(flag), 0) + 1
            usage = getattr(turn, "usage", None)
            if usage is not None:
                self._tokens["input"] = self._tokens.get("input", 0) + int(getattr(usage, "input_tokens", 0) or 0)
                self._tokens["output"] = self._tokens.get("output", 0) + int(getattr(usage, "output_tokens", 0) or 0)
            self._turn_latency.observe(getattr(turn, "latency_ms", 0.0) or 0.0)
            for event in getattr(turn, "tool_events", None) or []:
                name = _label(getattr(event, "name", "") or "unknown")
                status = "ok" if getattr(event, "ok", False) else "error"
                key = (name, status)
                self._tool_calls[key] = self._tool_calls.get(key, 0) + 1
                self._tool_latency.setdefault(name, _Histogram()).observe(
                    getattr(event, "duration_ms", 0.0) or 0.0
                )
            return outcome
        except Exception:
            # Metrics must never break a turn.
            return "unknown"

    @property
    def turns(self) -> int:
        return sum(self._turns.values())

    # ---------- plain summary (for reports) ----------

    def summary(self) -> dict:
        """Plain numbers for a report: counts only, no Prometheus formatting."""
        return {
            "turns_total": self.turns,
            "turns_by_outcome": dict(sorted(self._turns.items())),
            "tool_calls_total": sum(self._tool_calls.values()),
            "tool_calls_by_tool": {
                tool: sum(n for (t, _), n in self._tool_calls.items() if t == tool)
                for tool in sorted({t for t, _ in self._tool_calls})
            },
            "tool_errors": sum(n for (_, status), n in self._tool_calls.items() if status == "error"),
            "tokens": dict(sorted(self._tokens.items())),
            "guardrail_flags": dict(sorted(self._flags.items())),
            "turn_latency_ms": {
                "count": self._turn_latency.count,
                "sum": round(self._turn_latency.sum, 1),
                "buckets": {
                    str(b): c for b, c in zip([*LATENCY_BUCKETS, "+Inf"], self._turn_latency.counts, strict=True)
                },
            },
        }

    # ---------- Prometheus text exposition ----------

    def render_prometheus(self) -> str:
        """The metrics in Prometheus text format -- what a scraper (and Grafana) reads."""
        lines: list[str] = []
        service = _label(os.getenv("OTEL_SERVICE_NAME") or "trolley")

        def counter(name: str, help_text: str, values: dict[tuple, int], label_names: tuple[str, ...]) -> None:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} counter")
            for labels, value in sorted(values.items()):
                rendered = ",".join(f'{k}="{v}"' for k, v in zip(label_names, labels, strict=True))
                lines.append(f"{name}{{{rendered}}} {value}")
            if not values:
                lines.append(f"{name} 0")

        def histogram(name: str, help_text: str, hist: _Histogram, labels: str = "") -> None:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} histogram")
            suffix = f"{{{labels}}}" if labels else ""
            # Prometheus buckets are cumulative; _Histogram keeps per-bucket counts.
            running = 0
            for bound, count in zip([*LATENCY_BUCKETS, "+Inf"], hist.counts, strict=True):
                running += count
                le = f'le="{bound}"'
                all_labels = f"{le},{labels}" if labels else le
                lines.append(f"{name}_bucket{{{all_labels}}} {running}")
            lines.append(f"{name}_sum{suffix} {hist.sum:.1f}")
            lines.append(f"{name}_count{suffix} {hist.count}")

        lines.append(f"# service {service} -- demo/offline run, see docs/metrics.md")
        counter(
            "trolley_turns_total",
            "Agent turns by outcome.",
            {(outcome,): n for outcome, n in self._turns.items()},
            ("outcome",),
        )
        counter(
            "trolley_tool_calls_total",
            "Tool calls by tool and status.",
            self._tool_calls,
            ("tool", "status"),
        )
        counter(
            "trolley_llm_tokens_total",
            "LLM tokens by direction.",
            {(kind,): n for kind, n in self._tokens.items()},
            ("kind",),
        )
        counter(
            "trolley_guardrail_flags_total",
            "Guardrail flags raised, by flag.",
            {(flag,): n for flag, n in self._flags.items()},
            ("flag",),
        )
        histogram("trolley_turn_duration_ms", "End-to-end turn latency in milliseconds.", self._turn_latency)
        for tool in sorted(self._tool_latency):
            histogram(
                "trolley_tool_duration_ms",
                "Tool call latency in milliseconds.",
                self._tool_latency[tool],
                f'tool="{tool}"',
            )
        return "\n".join(lines) + "\n"

    # ---------- OTLP/JSON export ----------

    def _otlp_attributes(self, labels: dict[str, str]) -> list[dict]:
        return [{"key": k, "value": {"stringValue": v}} for k, v in labels.items()]

    def to_otlp(self) -> dict:
        """One OTLP/JSON ExportMetricsServiceRequest for everything recorded so far."""
        service = os.getenv("OTEL_SERVICE_NAME") or "trolley"
        now_ns = str(time.time_ns())
        start_ns = str(self._started_ns)
        metrics: list[dict] = []

        def sum_metric(name: str, description: str, points: list[tuple[dict[str, str], int]]) -> None:
            metrics.append(
                {
                    "name": name,
                    "description": description,
                    "sum": {
                        "aggregationTemporality": 2,  # cumulative
                        "isMonotonic": True,
                        "dataPoints": [
                            {
                                "attributes": self._otlp_attributes(labels),
                                "startTimeUnixNano": start_ns,
                                "timeUnixNano": now_ns,
                                "asInt": str(value),
                            }
                            for labels, value in points
                        ],
                    },
                }
            )

        sum_metric(
            "trolley.turns",
            "Agent turns by outcome.",
            [({"outcome": o}, n) for o, n in sorted(self._turns.items())],
        )
        sum_metric(
            "trolley.tool_calls",
            "Tool calls by tool and status.",
            [({"tool": t, "status": s}, n) for (t, s), n in sorted(self._tool_calls.items())],
        )
        sum_metric(
            "trolley.llm_tokens",
            "LLM tokens by direction.",
            [({"kind": k}, n) for k, n in sorted(self._tokens.items())],
        )
        sum_metric(
            "trolley.guardrail_flags",
            "Guardrail flags raised, by flag.",
            [({"flag": f}, n) for f, n in sorted(self._flags.items())],
        )
        histograms: list[tuple[str, str, dict[str, str], _Histogram]] = [
            ("trolley.turn_duration", "End-to-end turn latency in milliseconds.", {}, self._turn_latency),
            *[
                ("trolley.tool_duration", "Tool call latency in milliseconds.", {"tool": t}, h)
                for t, h in sorted(self._tool_latency.items())
            ],
        ]
        for name, description, labels, hist in histograms:
            metrics.append(
                {
                    "name": name,
                    "description": description,
                    "histogram": {
                        "aggregationTemporality": 2,
                        "dataPoints": [
                            {
                                "attributes": self._otlp_attributes(labels),
                                "startTimeUnixNano": start_ns,
                                "timeUnixNano": now_ns,
                                "count": str(hist.count),
                                "sum": hist.sum,
                                "bucketCounts": [str(c) for c in hist.counts],
                                "explicitBounds": [float(b) for b in LATENCY_BUCKETS],
                            }
                        ],
                    },
                }
            )
        return {
            "resourceMetrics": [
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
                    "scopeMetrics": [{"scope": {"name": "trolley"}, "metrics": metrics}],
                }
            ]
        }

    def export_otlp(self) -> bool:
        """Best-effort OTLP/HTTP export. Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set; never raises."""
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        if not endpoint:
            return False
        try:
            request = urllib.request.Request(
                endpoint.rstrip("/") + "/v1/metrics",
                data=json.dumps(self.to_otlp()).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                response.read()
            return True
        except Exception:
            return False
