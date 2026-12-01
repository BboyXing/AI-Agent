from __future__ import annotations

import subprocess
from pathlib import Path

from guarded_harness.harness import GuardedHarness
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.types import (
    HarnessConfig,
    HarnessStatus,
    RunState,
    TaskContract,
    TaskKind,
    operation_digest,
)
from tests.conftest import ScriptedModel, final_message, tool_call_message


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=workspace,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=workspace,
        check=True,
    )
    (workspace / "value.txt").write_text("bad\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=workspace, check=True)
    return workspace


def test_approved_call_is_replayed_before_the_model_runs_again(tmp_path: Path):
    workspace = _workspace(tmp_path)
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    original_call = tool_call_message(
        "write_file",
        {"path": "approved.txt", "content": "approved-once"},
        call_id="write-original",
    )
    harness = GuardedHarness(ScriptedModel([original_call]), config)
    result = harness.run(
        "Create the approved file.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="approval-replay-run",
    )
    assert result.status is HarnessStatus.WAITING_APPROVAL
    assert not (workspace / "approved.txt").exists()

    state = harness.store.load("approval-replay-run")
    operation_id = state.pending_operation["operation_id"]
    tool_calls_before_replay = state.budget_usage.tool_calls_used
    harness.approve(operation_id, "approve original call", run_id="approval-replay-run")

    resumed_model = ScriptedModel([final_message("Created approved.txt")])
    resumed = GuardedHarness(resumed_model, config)
    result = resumed.resume("approval-replay-run")
    state = resumed.store.load("approval-replay-run")

    assert result.status is HarnessStatus.COMPLETED
    assert resumed_model.calls == 1
    assert (workspace / "approved.txt").read_text(encoding="utf-8") == "approved-once"
    assert state.budget_usage.tool_calls_used == tool_calls_before_replay + 1
    writes = [
        effect
        for effect in state.effects.values()
        if effect.tool_name == "write_file"
    ]
    assert len(writes) == 1
    assert writes[0].tool_call_id == "write-original"
    assert writes[0].status == "COMMITTED"
    assert len(state.approvals) == 1

    replay_step = next(
        item
        for item in state.steps
        if any(call["id"] == "write-original" for call in item["tool_calls"])
    )
    assert replay_step["approval_replay"]["result"]["code"] == "OK"
    assert '"code": "OK"' in replay_step["observations"]


def test_accept_current_workspace_invalidates_stale_effects_and_memory(tmp_path: Path):
    workspace = _workspace(tmp_path)
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    harness = GuardedHarness(
        ScriptedModel(
            [
                tool_call_message(
                    "write_file",
                    {"path": "accepted.txt", "content": "temporary"},
                    call_id="write-before-reconcile",
                ),
                final_message("Created accepted.txt"),
            ]
        ),
        config,
    )
    result = harness.run(
        "Create a temporary file.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="reconcile-invalidates-run",
    )
    assert result.status is HarnessStatus.WAITING_APPROVAL

    state = harness.store.load("reconcile-invalidates-run")
    operation_id = state.pending_operation["operation_id"]
    harness.approve(operation_id, "approve", run_id="reconcile-invalidates-run")
    result = harness.resume("reconcile-invalidates-run")
    assert result.status is HarnessStatus.COMPLETED

    (workspace / "accepted.txt").unlink()
    result = harness.reconcile(
        "reconcile-invalidates-run",
        "accept_current_workspace",
        "workspace was restored externally",
    )
    assert result.status is HarnessStatus.RUNNING

    state = harness.store.load("reconcile-invalidates-run")
    assert state.memory == []
    assert state.evidence == []
    assert state.last_call_key is None
    assert state.consecutive_call_count == 0
    assert state.effects
    assert all(effect.status == "INVALIDATED" for effect in state.effects.values())
    assert all(
        effect.code == "WORKSPACE_RECONCILED"
        for effect in state.effects.values()
    )


def test_cancel_initializes_audit_when_worker_starts_from_waiting_state(tmp_path: Path):
    workspace = _workspace(tmp_path)
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    state = RunState(
        "cancel-without-run-call",
        "waiting",
        TaskContract(kind=TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
        workspace_revision=workspace_revision(workspace),
    )
    store = StateStore(config.state_dir)
    store.save(state)

    harness = GuardedHarness(ScriptedModel([]), config)
    harness.cancel(state.run_id)

    cancelled = store.load(state.run_id)
    assert cancelled.status is HarnessStatus.INTERRUPTED
    assert cancelled.stop_reason.value == "USER_CANCELLED"
    assert (store.run_dir(state.run_id) / "audit.jsonl").exists()


def test_approval_digest_uses_defaulted_and_validated_arguments(tmp_path: Path):
    workspace = _workspace(tmp_path)
    (workspace / "package.json").write_text(
        '{\n  "scripts": {\n    "build": "tsc"\n  }\n}\n',
        encoding="utf-8",
    )
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    original_call = tool_call_message(
        "replace_text",
        {
            "path": "package.json",
            "old": '"build": "tsc"',
            "new": '"build": "tsc",\n    "test:token": "npm run test:token"',
        },
        call_id="replace-with-default",
    )
    harness = GuardedHarness(ScriptedModel([original_call]), config)
    result = harness.run(
        "Add the test script.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="defaulted-digest-run",
    )
    assert result.status is HarnessStatus.WAITING_APPROVAL

    state = harness.store.load("defaulted-digest-run")
    operation_id = state.pending_operation["operation_id"]
    approval = state.approvals[operation_id]
    assert approval.arguments["expected_occurrences"] == 1
    assert approval.digest == operation_digest(
        approval.tool_name,
        approval.arguments,
    )
    harness.approve(operation_id, "approve", run_id="defaulted-digest-run")

    resumed = GuardedHarness(
        ScriptedModel([final_message("Added the script")]),
        config,
    )
    result = resumed.resume("defaulted-digest-run")
    assert result.status is HarnessStatus.COMPLETED
    assert "test:token" in (workspace / "package.json").read_text(encoding="utf-8")
