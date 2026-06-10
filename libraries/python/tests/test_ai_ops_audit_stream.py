"""Regression tests: the ai_ops_audit stream is registered and writable.

Background (2026-06-09): ai-ops-consulting's audit pipeline writes its
operator event stream via ``Writer(stream="ai_ops_audit", ...)``. The
pipeline deliberately swallows append failures into ``result.warnings``,
so if this stream is ever missing from the bundled schemas every event
raises StreamError and is silently dropped while the pipeline still
reports ``completed=True``. That exact failure shipped once: a consumer
machine ran a checkout that predated the stream registration (PR #1) and
wrote zero events for a month.

The conformance suite covers this stream, but CI's per-PR gate is
``pytest`` in libraries/python -- which never touched ai_ops_audit.
These tests close that gap: they fail loudly if the stream schema ever
drops out of the package or stops accepting the exact payload shapes
emitted by ai-ops-consulting/audits/pipeline.py.
"""

import json

import pytest

from events_ndjson import Reader, Writer, registry
from events_ndjson.types import StreamError

AUDIT_ID = "aoa_0123456789ab"

# All lifecycle phases emitted by ai-ops-consulting/audits/pipeline.py.
PIPELINE_PHASES = (
    "generated",
    "rendered",
    "delivered",
    "delivery_blocked",
    "delivery_error",
    "completed",
    "failed",
)


def test_ai_ops_audit_is_registered():
    assert registry.is_registered("ai_ops_audit")
    assert "ai_ops_audit" in registry.list_streams()


def test_ai_ops_audit_schema_covers_every_pipeline_phase():
    sch = registry.stream_schema("ai_ops_audit")
    assert sch["title"].startswith("ai_ops_audit")
    phase_enum = sch["properties"]["phase"]["enum"]
    for phase in PIPELINE_PHASES:
        assert phase in phase_enum, f"phase {phase!r} missing from schema enum"


def test_writer_appends_audit_lifecycle_without_streamerror(tmp_path):
    """The core regression: emitting the exact event sequence the audit
    pipeline produces must not raise StreamError and must actually land
    every event on disk.
    """
    p = tmp_path / "ai_ops_audit.ndjson"
    base = {"audit_id": AUDIT_ID, "tier": "tier_1"}

    with Writer(stream="ai_ops_audit", source="ai-ops-consulting", path=p) as w:
        w.append("generated", {
            **base,
            "phase": "generated",
            "client_business_name": "Halverson HVAC",
            "client_email_hash": "abcdef0123456789abcdef01",
            "industry": "HVAC",
            "price_usd": 3500,
        })
        w.append("rendered", {
            **base,
            "phase": "rendered",
            "deliverable_paths": {
                "pdf": "out/audit.pdf",
                "xlsx": "out/audit.xlsx",
                "html": "out/audit.html",
                "ir_json": "out/audit.ir.json",
            },
        })
        w.append("delivered", {
            **base,
            "phase": "delivered",
            "send_outcome": "sent",
            "send_block_label": None,
            "provider_message_id": "dry_run:" + AUDIT_ID,
            "dry_run": True,
        })
        w.append("completed", {
            **base,
            "phase": "completed",
            "duration_ms": 1234,
        })

    events = Reader(p).read_all()
    assert len(events) == 4
    phases = [e["payload"]["phase"] for e in events]
    assert phases == ["generated", "rendered", "delivered", "completed"]
    for e in events:
        assert e["stream"] == "ai_ops_audit"
        assert e["source"] == "ai-ops-consulting"
        assert e["payload"]["audit_id"] == AUDIT_ID

    # The file content is real NDJSON, one line per event.
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    for line in lines:
        json.loads(line)


def test_writer_validation_is_active_for_ai_ops_audit(tmp_path):
    """Payload validation must stay on -- an unknown phase is rejected.

    Guards against the schema being silently loosened or validation being
    disabled, which would let drifted events through unchecked.
    """
    p = tmp_path / "ai_ops_audit.ndjson"
    with Writer(stream="ai_ops_audit", source="test", path=p) as w:
        with pytest.raises(StreamError):
            w.append("bogus", {
                "audit_id": AUDIT_ID,
                "tier": "tier_1",
                "phase": "not_a_real_phase",
            })
