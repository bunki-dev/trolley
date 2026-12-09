"""Tests for trolley.agent.metrics: recording, Prometheus rendering, OTLP export."""

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from trolley.agent.metrics import LATENCY_BUCKETS, Metrics
from trolley.agent.types import ToolCall, Usage


@dataclass
class FakeEvent:
    name: str
    ok: bool = True
    duration_ms: float = 1.0


@dataclass
class FakeTurn:
    tool_events: list = field(default_factory=list)
    usage: Usage = field(default_factory=lambda: Usage(10, 5))
    latency_ms: float = 12.0
    flags: list = field(default_factory=list)
    retried: bool = False


def test_record_turn_counts_outcome_tools_tokens_and_flags():
    m = Metrics()
    turn = FakeTurn(tool_events=[FakeEvent("search_products"), FakeEvent("view_basket", ok=False)])
    assert m.record_turn(turn) == "ok"
    assert m.record_turn(FakeTurn(flags=["prompt_injection"])) == "blocked"
    assert m.record_turn(FakeTurn(flags=["grounding_failed_after_retry"], retried=True)) == "grounding_failed"
    assert m.record_turn(FakeTurn(retried=True)) == "retried"
    s = m.summary()
    assert s["turns_total"] == 4
    assert s["turns_by_outcome"] == {"blocked": 1, "grounding_failed": 1, "ok": 1, "retried": 1}
    assert s["tool_calls_total"] == 2
    assert s["tool_calls_by_tool"] == {"search_products": 1, "view_basket": 1}
    assert s["tool_errors"] == 1
    assert s["tokens"] == {"input": 40, "output": 20}
    assert s["guardrail_flags"] == {"grounding_failed_after_retry": 1, "prompt_injection": 1}
    assert s["turn_latency_ms"]["count"] == 4


def test_max_steps_outcome_beats_retried():
    m = Metrics()
    assert m.record_turn(FakeTurn(flags=["max_steps_reached"], retried=True)) == "max_steps"


def test_record_turn_never_raises_on_a_broken_turn():
    m = Metrics()
    assert m.record_turn(object()) in ("ok", "unknown")
    assert m.turns in (0, 1)


def test_histogram_buckets_are_cumulative_in_prometheus_output():
    m = Metrics()
    m.record_turn(FakeTurn(latency_ms=3.0))
    m.record_turn(FakeTurn(latency_ms=300.0))
    out = m.render_prometheus()
    assert 'trolley_turn_duration_ms_bucket{le="5"} 1' in out
    assert 'trolley_turn_duration_ms_bucket{le="250"} 1' in out
    assert 'trolley_turn_duration_ms_bucket{le="500"} 2' in out
    assert 'trolley_turn_duration_ms_bucket{le="+Inf"} 2' in out
    assert "trolley_turn_duration_ms_count 2" in out
    assert "trolley_turn_duration_ms_sum 303.0" in out


def test_prometheus_output_has_all_four_counters():
    m = Metrics()
    m.record_turn(FakeTurn(tool_events=[FakeEvent("search_products")], flags=["prompt_injection"]))
    out = m.render_prometheus()
    assert 'trolley_turns_total{outcome="blocked"} 1' in out
    assert 'trolley_tool_calls_total{tool="search_products",status="ok"} 1' in out
    assert 'trolley_llm_tokens_total{kind="input"} 10' in out
    assert 'trolley_guardrail_flags_total{flag="prompt_injection"} 1' in out
    assert "# TYPE trolley_turns_total counter" in out
    assert "# TYPE trolley_turn_duration_ms histogram" in out


def test_prometheus_output_is_empty_but_valid_with_no_turns():
    out = Metrics().render_prometheus()
    assert "trolley_turns_total 0" in out
    assert 'trolley_turn_duration_ms_bucket{le="+Inf"} 0' in out


def test_otlp_payload_shape():
    m = Metrics()
    m.record_turn(FakeTurn(tool_events=[FakeEvent("search_products")], latency_ms=12.0))
    payload = m.to_otlp()
    metrics = payload["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    by_name = {metric["name"]: metric for metric in metrics}
    assert by_name["trolley.turns"]["sum"]["dataPoints"][0]["asInt"] == "1"
    assert by_name["trolley.turns"]["sum"]["dataPoints"][0]["attributes"] == [
        {"key": "outcome", "value": {"stringValue": "ok"}}
    ]
    assert by_name["trolley.tool_calls"]["sum"]["isMonotonic"] is True
    hist = by_name["trolley.turn_duration"]["histogram"]["dataPoints"][0]
    assert hist["count"] == "1"
    assert hist["bucketCounts"] == [str(c) for c in [0, 0, 1, *[0] * (len(LATENCY_BUCKETS) - 2)]]
    assert hist["explicitBounds"] == [float(b) for b in LATENCY_BUCKETS]
    assert payload["resourceMetrics"][0]["resource"]["attributes"][0]["value"]["stringValue"] == "trolley"


def test_otlp_export_is_a_noop_without_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert Metrics().export_otlp() is False


def test_otlp_export_never_raises_on_unreachable_endpoint(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    assert Metrics().export_otlp() is False


def test_otlp_export_posts_metrics_to_a_collector(monkeypatch):
    seen: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{server.server_port}")
        m = Metrics()
        m.record_turn(FakeTurn(tool_events=[FakeEvent("search_products")]))
        assert m.export_otlp() is True
    finally:
        server.shutdown()
    body = json.loads(seen[0])
    metrics = body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    assert {metric["name"] for metric in metrics} >= {
        "trolley.turns",
        "trolley.tool_calls",
        "trolley.llm_tokens",
        "trolley.guardrail_flags",
        "trolley.turn_duration",
        "trolley.tool_duration",
    }


def test_label_values_are_sanitised():
    m = Metrics()
    m.record_turn(FakeTurn(flags=['weird flag"name\n']))
    assert "weird_flag_name_" in m.summary()["guardrail_flags"]


def test_real_turns_record_end_to_end(catalogue):
    """A turn through the real agent (offline provider) records real tool calls."""
    from trolley.agent.agent import Session, TrolleyAgent
    from trolley.agent.providers.offline import OfflineProvider
    from trolley.search import SearchIndex

    session = Session(catalogue, SearchIndex(catalogue))
    agent = TrolleyAgent(OfflineProvider())
    m = Metrics()
    turn = agent.run(session, "find peanut butter")
    assert m.record_turn(turn) == "ok"
    assert m.summary()["tool_calls_total"] >= 1
    assert m.summary()["tokens"]["input"] > 0
    assert m.summary()["turn_latency_ms"]["count"] == 1


def test_tool_event_type_still_imports():
    # Guard against a stale import: ToolCall is the LLM-side type, not a tool event.
    assert ToolCall("c1", "search_products", {"query": "chips"}).name == "search_products"
