from __future__ import annotations

from pathlib import Path

from guarded_harness.harness import GuardedHarness
from guarded_harness.types import HarnessStatus, TaskContract, TaskKind
from tests.conftest import ScriptedModel, final_message, tool_call_message


def test_tool_calling_agent_loop_reads_evidence_then_completes(config):
    model = ScriptedModel(
        [
            tool_call_message("read_file", {"path": "value.txt"}),
            final_message("The file stores a test value."),
        ]
    )
    harness = GuardedHarness(model, config)
    result = harness.run(
        "Explain the value file.",
        TaskContract.understand("value.txt"),
        run_id="understand-run",
    )
    assert result.status is HarnessStatus.COMPLETED
    assert result.answer == "The file stores a test value."
    assert len(result.steps) == 2
    assert (config.state_dir / "runs" / "understand-run" / "audit.jsonl").exists()


def test_waiting_approval_does_not_execute_write(config, workspace: Path):
    model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "new.txt", "content": "new"},
                call_id="write-1",
            )
        ]
    )
    harness = GuardedHarness(model, config)
    result = harness.run(
        "Create a file.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="approval-run",
    )
    assert result.status is HarnessStatus.WAITING_APPROVAL
    assert not (workspace / "new.txt").exists()
    state = harness.store.load("approval-run")
    operation_id = state.pending_operation["operation_id"]
    harness.approve(operation_id, "approved", run_id="approval-run")
    resumed_model = ScriptedModel(
        [
            tool_call_message(
                "write_file",
                {"path": "new.txt", "content": "new"},
                call_id="write-2",
            ),
            final_message("Created new.txt"),
        ]
    )
    resumed = GuardedHarness(
        resumed_model,
        config,
        cancel_event=harness.cancel_event,
    )
    result = resumed.resume("approval-run")
    assert (workspace / "new.txt").read_text() == "new"
    assert result.status is HarnessStatus.COMPLETED
    assert result.stop_reason.value == "COMPLETED"


def test_budget_stop_reason_is_explicit(config):
    config.budget.max_steps = 1
    model = ScriptedModel([tool_call_message("list_files", {"path": "."})])
    harness = GuardedHarness(model, config)
    result = harness.run(
        "Inspect files.",
        TaskContract.understand(),
        run_id="budget-run",
    )
    assert result.status is HarnessStatus.STOPPED
    assert result.stop_reason.value == "MAX_STEPS"
