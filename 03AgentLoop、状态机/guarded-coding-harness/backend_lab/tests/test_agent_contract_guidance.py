from __future__ import annotations

import subprocess
from pathlib import Path

from smolagents.models import ChatMessageToolCall, ChatMessageToolCallFunction

from guarded_harness.audit import AuditLog
from guarded_harness.harness import GuardedHarness
from guarded_harness.types import (
    HarnessConfig,
    HarnessStatus,
    RunState,
    TaskContract,
    TaskKind,
)
from tests.conftest import ScriptedModel, tool_call_message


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


def test_approval_stops_later_calls_in_the_same_model_step(tmp_path: Path):
    workspace = _workspace(tmp_path)
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    message = tool_call_message(
        "write_file",
        {"path": "first.txt", "content": "first"},
        call_id="first-write",
    )
    message.tool_calls.append(
        ChatMessageToolCall(
            id="second-write",
            type="function",
            function=ChatMessageToolCallFunction(
                name="write_file",
                arguments={"path": "second.txt", "content": "second"},
            ),
        )
    )
    harness = GuardedHarness(ScriptedModel([message]), config)
    result = harness.run(
        "Write two files.",
        TaskContract(kind=TaskKind.REPAIR),
        run_id="multi-call-approval-run",
    )

    assert result.status is HarnessStatus.WAITING_APPROVAL
    state = harness.store.load("multi-call-approval-run")
    assert state.pending_operation["arguments"]["path"] == "first.txt"
    assert len(state.approvals) == 1
    assert not (workspace / "first.txt").exists()
    assert not (workspace / "second.txt").exists()


def test_run_test_tool_exposes_configured_profile_names(tmp_path: Path):
    workspace = _workspace(tmp_path)
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={
            "build": ("npm", "run", "build"),
            "token_test": ("npm", "run", "test:token"),
        },
        acceptance_profiles=("build", "token_test"),
    )
    harness = GuardedHarness(ScriptedModel([]), config)
    state = RunState(
        "profile-guidance-run",
        "test profile guidance",
        contract,
        config,
    )
    harness.audit = AuditLog(
        harness.store.run_dir(state.run_id) / "audit.jsonl"
    )
    agent = harness._build_agent(state)
    run_test_tool = next(tool for tool in agent.tools.values() if tool.name == "run_test")

    assert "build, token_test" in run_test_tool.description
    assert run_test_tool.inputs["profile"]["enum"] == ["build", "token_test"]
