"""Minimal tracing: one trace per agent turn, with spans for each model call and tool call.

Traces are returned to the UI (so you can see what the agent did) and optionally written
as JSONL to TROLLEY_TRACE_DIR for offline analysis and evals.

They can also be exported as OpenTelemetry spans: set OTEL_EXPORTER_OTLP_ENDPOINT to an
OTLP/HTTP collector (for example http://localhost:4318) and each turn's spans are POSTed
to <endpoint>/v1/traces. Off by default, no collector dependency, no new packages
(stdlib urllib only), and a failed export never fails a turn.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Span:
    name: str
    kind: str  # "llm" | "tool" | "guardrail"
    start_ms: float
    duration_ms: float = 0.0
    attributes: dict = field(default_factory=dict)
    error: str | None = None


@dataclass
class Trace:
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    started_at: float = field(default_factory=time.time)
    spans: list[Span] = field(default_factory=list)
    _t0: float = field(default_factory=time.perf_counter, repr=False)

    @contextmanager
    def span(self, name: str, kind: str, **attributes):
        s = Span(
            name=name,
            kind=kind,
            start_ms=round((time.perf_counter() - self._t0) * 1000, 1),
            attributes=dict(attributes),
        )
        self.spans.append(s)
        t = time.perf_counter()
        try:
            yield s
        except Exception as e:
            s.error = f"{type(e).__name__}: {e}"
            raise
        finally:
            s.duration_ms = round((time.perf_counter() - t) * 1000, 1)

    @property
    def duration_ms(self) -> float:
        return round((time.perf_counter() - self._t0) * 1000, 1)

    def to_dict(self) -> dict:
        return {"trace_id": self.trace_id, "started_at": self.started_at, "spans": [asdict(s) for s in self.spans]}

    def export(self, extra: dict | None = None) -> None:
        directory = os.getenv("TROLLEY_TRACE_DIR")
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            with (path / "traces.jsonl").open("a") as f:
                f.write(json.dumps({**self.to_dict(), **(extra or {})}, default=str) + "\n")
        export_otlp(self, extra)


def _otlp_value(value: object) -> dict:
    """One OTLP AnyValue: bool / int / float / list / everything else as a string."""
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_otlp_value(v) for v in value]}}
    return {"stringValue": "" if value is None else str(value)}


def _otlp_payload(trace: Trace) -> dict:
    """One OTLP/JSON ExportTraceServiceRequest for this trace."""
    service = os.getenv("OTEL_SERVICE_NAME") or "trolley"
    base_ns = int(trace.started_at * 1_000_000_000)
    spans = []
    for i, s in enumerate(trace.spans):
        start_ns = base_ns + int(s.start_ms * 1_000_000)
        spans.append(
            {
                "traceId": trace.trace_id.ljust(32, "0"),
                "spanId": f"{i + 1:016x}",
                "name": f"trolley.{s.kind}.{s.name}",
                "kind": 1,  # internal
                "startTimeUnixNano": str(start_ns),
                "endTimeUnixNano": str(start_ns + int(s.duration_ms * 1_000_000)),
                "attributes": [{"key": k, "value": _otlp_value(v)} for k, v in s.attributes.items()],
                "status": {"code": 2 if s.error else 1, "message": s.error or ""},
            }
        )
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
                "scopeSpans": [{"scope": {"name": "trolley"}, "spans": spans}],
            }
        ]
    }


def export_otlp(trace: Trace, extra: dict | None = None) -> bool:
    """Best-effort OTLP/HTTP export. Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set; never raises."""
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return False
    try:
        import urllib.request

        request = urllib.request.Request(
            endpoint.rstrip("/") + "/v1/traces",
            data=json.dumps(_otlp_payload(trace)).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            response.read()
        return True
    except Exception:
        return False
