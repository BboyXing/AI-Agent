from __future__ import annotations

import subprocess
from pathlib import Path

from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.completion import CompletionChecker
from guarded_harness.sandbox import WorkspaceSandbox
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.types import (
    EffectKind,
    Evidence,
    HarnessConfig,
    RunState,
    TaskContract,
    TaskKind,
)


def test_completion_handles_workspace_nested_in_parent_git_repo(tmp_path: Path):
    repo_root = tmp_path / "parent-repo"
    workspace = repo_root / "nested" / "workspace"
    workspace.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_root,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo_root,
        check=True,
    )
    source = workspace / "source.ts"
    source.write_text("export const value = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repo_root, check=True)

    source.write_text("export const value = 2;\n", encoding="utf-8")
    untracked = workspace / "source.test.ts"
    untracked.write_text("export const tested = true;\n", encoding="utf-8")
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    store = StateStore(config.state_dir)
    checkpoints = CheckpointManager(store)
    audit = AuditLog(store.run_dir("nested-repo-run") / "audit.jsonl")
    sandbox = WorkspaceSandbox(workspace, config.protected_paths)
    state = RunState(
        "nested-repo-run",
        "verify nested repo diff",
        TaskContract(kind=TaskKind.REPAIR),
        config,
        workspace_revision=workspace_revision(workspace),
    )
    state.evidence.append(
        Evidence(
            evidence_id="ev_000001",
            kind=EffectKind.WRITE.value,
            tool_call_id="write",
            workspace_revision=state.workspace_revision,
            path="source.ts",
            summary="write_file",
        )
    )
    store.save(state)

    checker = CompletionChecker(
        sandbox=sandbox,
        store=store,
        checkpoints=checkpoints,
        audit=audit,
    )
    result = checker.validate(state, "Updated the source and added a test")

    assert result["ok"] is True
    assert any(
        check["name"] == "workspace_diff" and check["ok"]
        for check in result["checks"]
    )
