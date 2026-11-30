from __future__ import annotations

import sys
from pathlib import Path

from guarded_harness.completion import CompletionChecker
from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.harness import GuardedHarness
from guarded_harness.sandbox import WorkspaceSandbox
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.types import (
    Evidence,
    HarnessStatus,
    RunState,
    TaskContract,
    TaskKind,
)
from tests.conftest import ScriptedModel, final_message, tool_call_message


def make_checker(config):
    store = StateStore(config.state_dir)
    checkpoints = CheckpointManager(store)
    audit = AuditLog(store.run_dir("completion-run") / "audit.jsonl")
    sandbox = WorkspaceSandbox(
        config.workspace_root,
        config.protected_paths,
        timeout_seconds=config.budget.command_timeout_seconds,
        max_output_bytes=config.budget.max_output_bytes,
    )
    return CompletionChecker(
        sandbox=sandbox,
        store=store,
        checkpoints=checkpoints,
        audit=audit,
    ), store


def make_state(config, run_id="completion-run", contract=None):
    state = RunState(
        run_id,
        "completion",
        contract or TaskContract(kind=TaskKind.REPAIR),
        config,
        status=HarnessStatus.VALIDATING,
    )
    state.workspace_revision = workspace_revision(config.workspace_root)
    return state


def test_h1_final_answer_without_delivery_is_rejected(config):
    checker, store = make_checker(config)
    state = make_state(
        config,
        contract=TaskContract.understand("missing.txt"),
    )
    store.save(state)
    validation = checker.validate(state, "I am done")
    assert validation["ok"] is False
    assert any(
        check["name"] == "required_evidence" and check["ok"] is False
        for check in validation["checks"]
    )


def test_h2_test_evidence_invalid_when_source_changes_after_test(config, workspace: Path):
    checker, store = make_checker(config)
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={
            "mutate": (
                sys.executable,
                "-c",
                "from pathlib import Path; Path('value.txt').write_text('changed-after-test')",
            )
        },
        acceptance_profiles=("mutate",),
        require_workspace_change=True,
    )
    state = make_state(config, contract=contract)
    state.evidence.append(
        Evidence(
            "ev-write",
            "write",
            "write-call",
            state.workspace_revision,
            path="value.txt",
            ok=True,
        )
    )
    store.save(state)
    validation = checker.validate(state, "fixed")
    assert validation["ok"] is False
    assert any(
        check["name"] == "tests_pass_on_current_revision" and check["ok"] is False
        for check in validation["checks"]
    )


def test_h3_tool_budget_stops_without_success(config):
    config.budget.max_tool_calls = 1
    model = ScriptedModel(
        [
            tool_call_message("read_file", {"path": "value.txt"}, call_id="read-1"),
            tool_call_message("read_file", {"path": "test_app.py"}, call_id="read-2"),
            final_message("done"),
        ]
    )
    harness = GuardedHarness(model, config)
    result = harness.run(
        "Read twice.",
        TaskContract.understand(),
        run_id="tool-budget-run",
    )
    assert result.status is HarnessStatus.STOPPED
    assert result.stop_reason.value == "BUDGET_EXHAUSTED"


def test_repair_completion_uses_current_test_result(config, workspace, python_profile):
    checker, store = make_checker(config)
    (workspace / "value.txt").write_text("good\n", encoding="utf-8")
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles=python_profile,
        acceptance_profiles=("unit",),
        require_workspace_change=True,
    )
    state = make_state(config, contract=contract)
    state.evidence.append(
        Evidence(
            "ev-write",
            "write",
            "write-call",
            state.workspace_revision,
            path="value.txt",
            ok=True,
        )
    )
    store.save(state)
    validation = checker.validate(state, "fixed")
    assert validation["ok"] is True
