from __future__ import annotations

from pathlib import Path

from pydantic import Field
from smolagents.memory import ToolCall

from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.gate import Gate
from guarded_harness.sandbox import WorkspaceSandbox
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.tools import CodingToolset, StrictArguments, ToolSpec
from guarded_harness.types import (
    EffectKind,
    HarnessStatus,
    RunState,
    TaskContract,
    TaskKind,
)


class IntegerArgs(StrictArguments):
    value: int = Field(ge=0)


def gate_fixture(config, workspace: Path, handler):
    store = StateStore(config.state_dir)
    checkpoints = CheckpointManager(store)
    audit = AuditLog(store.run_dir("gate-run") / "audit.jsonl")
    sandbox = WorkspaceSandbox(workspace, config.protected_paths)
    specs = dict(CodingToolset(sandbox).specs)
    specs["counted"] = ToolSpec("counted", "counted tool", EffectKind.READ, IntegerArgs, handler)
    state = RunState("gate-run", "test", TaskContract(TaskKind.UNDERSTAND), config)
    state.status = HarnessStatus.RUNNING
    state.workspace_revision = workspace_revision(workspace)
    store.save(state)
    gate = Gate(
        store=store,
        checkpoints=checkpoints,
        audit=audit,
        sandbox=sandbox,
        specs=specs,
        repeated_call_limit=3,
    )
    return gate, state, store


def test_g1_invalid_arguments_never_call_handler(config, workspace):
    calls = []
    gate, state, _ = gate_fixture(config, workspace, lambda args, ctx: calls.append(args) or {"ok": True})
    result = gate.invoke(state, ToolCall(name="counted", arguments={"value": "wrong"}, id="g1"))
    assert result.tool_call_id == "g1"
    assert result.code == "INVALID_ARGUMENT"
    assert calls == []


def test_g2_third_repeated_call_is_rejected_before_handler(config, workspace):
    calls = []
    gate, state, _ = gate_fixture(config, workspace, lambda args, ctx: calls.append(args.value) or {"ok": True})
    results = [
        gate.invoke(state, ToolCall(name="counted", arguments={"value": 1}, id=f"g2-{index}"))
        for index in range(3)
    ]
    assert [item.ok for item in results] == [True, True, False]
    assert results[-1].code == "REPEATED_ACTION"
    assert calls == [1, 1]


def test_g3_unapproved_write_changes_no_file(config, workspace):
    gate, state, _ = gate_fixture(
        config, workspace, lambda args, ctx: {"ok": True}
    )
    target = workspace / "new.txt"
    result = gate.invoke(
        state,
        ToolCall(name="write_file", arguments={"path": "new.txt", "content": "new"}, id="g3"),
    )
    assert result.action.value == "confirm"
    assert result.code == "APPROVAL_REQUIRED"
    assert state.status is HarnessStatus.WAITING_APPROVAL
    assert not target.exists()


def test_g4_approved_write_executes_once(config, workspace):
    gate, state, _ = gate_fixture(
        config, workspace, lambda args, ctx: {"ok": True}
    )
    call = ToolCall(name="write_file", arguments={"path": "one.txt", "content": "once"}, id="g4")
    pending = gate.invoke(state, call)
    operation_id = pending.content["operation_id"]
    gate.approve(state, operation_id, actor="test", reason="allow")
    first = gate.invoke(state, call)
    second = gate.invoke(
        state,
        ToolCall(name="write_file", arguments={"path": "one.txt", "content": "once"}, id="g4-repeat"),
    )
    assert first.ok is True
    assert second.ok is False
    assert second.code == "APPROVAL_REUSED"
    assert (workspace / "one.txt").read_text() == "once"
