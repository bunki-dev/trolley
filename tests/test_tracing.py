import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from trolley.agent.tracing import Trace, _otlp_payload, export_otlp


def test_export_is_a_noop_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("TROLLEY_TRACE_DIR", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    trace = Trace()
    with trace.span("search_products", "tool"):
        pass
    trace.export()  # must not raise and must not write anything
    assert not list(tmp_path.iterdir())


def test_otlp_payload_shape():
    trace = Trace()
    with trace.span("input_guardrail", "guardrail") as s:
        s.attributes["flags"] = ["prompt_injection"]
    payload = _otlp_payload(trace)
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1
    assert len(spans[0]["traceId"]) == 32
    assert len(spans[0]["spanId"]) == 16
    assert spans[0]["name"] == "trolley.guardrail.input_guardrail"
    assert {
        "key": "flags",
        "value": {"arrayValue": {"values": [{"stringValue": "prompt_injection"}]}},
    } in spans[0]["attributes"]


def test_otlp_export_never_raises_on_unreachable_endpoint(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    assert export_otlp(Trace()) is False


def test_otlp_export_posts_to_a_collector(monkeypatch):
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
        trace = Trace()
        with trace.span("llm", "llm", model="offline-router"):
            pass
        assert export_otlp(trace) is True
    finally:
        server.shutdown()
    body = json.loads(seen[0])
    assert body["resourceSpans"][0]["resource"]["attributes"][0]["value"]["stringValue"] == "trolley"
