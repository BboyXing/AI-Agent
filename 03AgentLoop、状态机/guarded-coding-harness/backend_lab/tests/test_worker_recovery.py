from __future__ import annotations

import json
import os
from pathlib import Path

from guarded_harness.server.app import HarnessBackend
from guarded_harness.server.worker import pending_command_paths
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.types import (
    HarnessConfig,
    HarnessStatus,
    RunState,
    TaskContract,
    TaskKind,
)


def test_backend_restores_waiting_run_worker_once(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    spawned: list[Path] = []
    backend = HarnessBackend(config, spawn_worker=spawned.append)
    state = RunState(
        "orphaned-waiting-run",
        "wait for approval",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
        workspace_revision=workspace_revision(workspace),
    )
    backend.store.save(state)
    request_path = backend.requests_dir() / f"{state.run_id}.json"
    request_path.write_text(
        json.dumps(
            {
                "run_id": state.run_id,
                "task": state.task,
                "contract": state.contract.to_dict(),
                "config": config.to_dict(),
            }
        ),
        encoding="utf-8",
    )

    backend.restore_active_workers()
    assert spawned == [request_path]

    marker = backend.store.run_dir(state.run_id) / "worker.json"
    marker.write_text(
        json.dumps({"pid": os.getpid(), "request_path": str(request_path)}),
        encoding="utf-8",
    )
    backend.restore_active_workers()
    assert spawned == [request_path]


def test_backend_does_not_restore_interrupted_run_automatically(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )
    spawned: list[Path] = []
    backend = HarnessBackend(config, spawn_worker=spawned.append)
    StateStore(config.state_dir).save(
        RunState(
            "interrupted-run",
            "interrupted",
            TaskContract(TaskKind.REPAIR),
            config,
            status=HarnessStatus.INTERRUPTED,
            workspace_revision=workspace_revision(workspace),
        )
    )

    backend.restore_active_workers()
    assert spawned == []


def test_worker_does_not_reprocess_command_error_files(tmp_path: Path):
    command_dir = tmp_path / "commands"
    command_dir.mkdir()
    valid = command_dir / "cmd_valid.json"
    error = command_dir / "cmd_failed.error.json"
    valid.write_text('{"action": "cancel"}', encoding="utf-8")
    error.write_text('{"error": "previous failure"}', encoding="utf-8")

    assert pending_command_paths(command_dir) == [valid]
