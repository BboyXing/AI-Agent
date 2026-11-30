from __future__ import annotations

import json
from pathlib import Path

from guarded_harness.audit import AuditLog


def test_a1_rejected_call_audit_fields(tmp_path: Path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(
        run_id="run-a",
        event="gate.rejected",
        state_version=2,
        tool_call_id="call-7",
        actor="agent",
        rule="sandbox",
        decision="deny",
        code="PATH_ESCAPE",
        payload={"path": "../.env"},
    )
    record = log.read()[0].to_dict()
    assert record["rule"] == "sandbox"
    assert record["decision"] == "deny"
    assert record["actor"] == "agent"
    assert record["tool_call_id"] == "call-7"


def test_a2_complete_chain_and_hash_verification(tmp_path: Path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for event, code in [
        ("gate.decided", "APPROVAL_REQUIRED"),
        ("approval.approved", "APPROVED"),
        ("tool.executing", "EXECUTING"),
        ("tool.completed", "OK"),
        ("validation.completed", "OK"),
    ]:
        log.append(
            run_id="run-a",
            event=event,
            state_version=1,
            tool_call_id="call-1",
            actor="agent" if event.startswith(("gate", "tool")) else "user",
            rule="test",
            decision="allow",
            code=code,
        )
    assert log.verify() is True
    records = log.read()
    assert [item.event for item in records] == [
        "gate.decided",
        "approval.approved",
        "tool.executing",
        "tool.completed",
        "validation.completed",
    ]
    assert all(item.tool_call_id is None or item.tool_call_id == "call-1" for item in records)


def test_audit_tampering_is_detected(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append(run_id="run-a", event="run.started", state_version=1)
    log.append(run_id="run-a", event="run.completed", state_version=2)
    lines = path.read_text(encoding="utf-8").splitlines()
    item = json.loads(lines[1])
    item["code"] = "TAMPERED"
    lines[1] = json.dumps(item)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert log.verify() is False
