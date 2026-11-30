from __future__ import annotations

from pathlib import Path

from guarded_harness.harness import GuardedHarness
from guarded_harness.state_store import StateStore
from guarded_harness.types import (
    EffectKind,
    EffectRecord,
    HarnessStatus,
    RunState,
    StopReason,
    TaskContract,
    TaskKind,
)
from tests.conftest import ScriptedModel, tool_call_message


def test_c1_checkpoint_contains_complete_business_state(config):
    model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "pending.txt", "content": "pending"},
                call_id="pending-write",
            )
        ]
    )
    harness = GuardedHarness(model, config)
    harness.run(
        "Wait for approval.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="checkpoint-run",
    )
    checkpoint, path = harness.checkpoints.load("checkpoint-run")
    assert path.exists()
    assert checkpoint.run_id == "checkpoint-run"
    assert checkpoint.step == 1
    assert checkpoint.pending_operation is not None
    assert checkpoint.current_plan is None or isinstance(checkpoint.current_plan, str)
    assert checkpoint.evidence == []
    assert checkpoint.budget_usage.steps_used == 1
    assert checkpoint.workspace_revision


def test_c2_uncommitted_effect_requires_reconciliation(config):
    store = StateStore(config.state_dir)
    state = RunState(
        "unknown-run",
        "Unknown result",
        TaskContract(kind=TaskKind.REPAIR),
        config,
        status=HarnessStatus.RUNNING,
    )
    from guarded_harness.state_store import workspace_revision

    state.workspace_revision = workspace_revision(config.workspace_root)
    state.effects["digest"] = EffectRecord(
        digest="digest",
        tool_name="write_file",
        arguments={"path": "value.txt", "content": "maybe"},
        tool_call_id="call-unknown",
        status="EXECUTING",
        workspace_revision_before=state.workspace_revision,
    )
    store.save(state)
    harness = GuardedHarness(ScriptedModel([]), config)
    result = harness.resume("unknown-run")
    assert result.status is HarnessStatus.RECONCILIATION_REQUIRED
    assert result.stop_reason is StopReason.UNKNOWN_RESULT


def test_c3_resume_continues_counts_and_does_not_repeat_committed_write(
    config, workspace: Path
):
    config.budget.max_steps = 2
    first_model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "resume.txt", "content": "once"},
                call_id="write-before-resume",
            )
        ]
    )
    first = GuardedHarness(first_model, config)
    result = first.run(
        "Write once.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="resume-run",
    )
    operation_id = first.store.load("resume-run").pending_operation["operation_id"]
    first.approve(operation_id, "approve", run_id="resume-run")

    resumed_model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "resume.txt", "content": "once"},
                call_id="write-after-resume",
            )
        ]
    )
    resumed = GuardedHarness(resumed_model, config)
    result = resumed.resume("resume-run")
    state = resumed.store.load("resume-run")
    assert result.status is HarnessStatus.STOPPED
    assert result.stop_reason is StopReason.MAX_STEPS
    assert state.budget_usage.steps_used == 2
    effect = next(
        item for item in state.effects.values() if item.tool_name == "write_file"
    )
    assert effect.status == "COMMITTED"
    assert (workspace / "resume.txt").read_text() == "once"

    third = GuardedHarness(ScriptedModel([]), config)
    result = third.resume("resume-run")
    assert result.status is HarnessStatus.STOPPED
    assert (workspace / "resume.txt").read_text() == "once"
    assert len(
        [item for item in third.store.load("resume-run").effects.values() if item.tool_name == "write_file"]
    ) == 1


def test_c4_external_workspace_change_requires_reconcile(config, workspace: Path):
    model = ScriptedModel([])
    harness = GuardedHarness(model, config)
    first_model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "needs-approval.txt", "content": "x"},
                call_id="external-change",
            )
        ]
    )
    harness.model = first_model
    harness.run(
        "Prepare write.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="changed-run",
    )
    (workspace / "value.txt").write_text("externally changed\n", encoding="utf-8")
    resumed = GuardedHarness(ScriptedModel([]), config)
    result = resumed.resume("changed-run")
    assert result.status is HarnessStatus.RECONCILIATION_REQUIRED
    assert result.stop_reason is StopReason.WORKSPACE_CHANGED
