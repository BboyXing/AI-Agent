from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.harness import GuardedHarness
from guarded_harness.revalidation import (
    RevalidationManager,
    run_revalidation as execute_revalidation,
)
from guarded_harness.server.worker import (
    complete_commands,
    pending_command_paths,
    recover_processing_commands,
)
from guarded_harness.state_store import StateStore, atomic_write_json, workspace_revision
from guarded_harness.types import (
    HarnessConfig,
    HarnessStatus,
    RunState,
    StopReason,
    TaskContract,
    TaskKind,
)
from guarded_harness.worker_lock import RunWorkerLock, WorkerLockedError
from scripts.evidence_support import ScriptedModel, create_fixture_workspace


RESILIENCE_SCENARIOS = (
    "checkpoint-recovery",
    "worker-lock",
    "cancel-recovery",
    "revalidation",
    "audit-verify",
)


def _directory(lab_root: Path, scenario: str) -> Path:
    directory = lab_root / "resilience" / scenario
    if directory.exists():
        trash = lab_root / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        directory.replace(trash / f"resilience-{scenario}-{stamp}")
    directory.mkdir(parents=True)
    return directory


def _config(directory: Path) -> HarnessConfig:
    workspace = directory / "workspace"
    create_fixture_workspace(workspace)
    return HarnessConfig(
        workspace_root=workspace,
        state_dir=directory / "state",
    )


def _save_result(
    directory: Path,
    result: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    atomic_write_json(directory / "metrics.json", metrics)
    atomic_write_json(
        directory / "experiment.json",
        {"scenario": directory.name, "result": result, "metrics": metrics},
    )
    return result


def run_checkpoint_recovery(lab_root: Path) -> dict[str, Any]:
    directory = _directory(lab_root, "checkpoint-recovery")
    config = _config(directory)
    store = StateStore(config.state_dir)
    checkpoints = CheckpointManager(store)
    state = RunState(
        "resilience-checkpoint-run",
        "checkpoint recovery",
        TaskContract(TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    state.step = 3
    store.save(state)
    first = checkpoints.save(state)
    state.step = 4
    store.save(state)
    second = checkpoints.save(state)
    second.write_text("{broken checkpoint", encoding="utf-8")
    store.state_path(state.run_id).write_text("{broken state", encoding="utf-8")

    recovered, recovery = store.load_recoverable(state.run_id)
    metrics = {
        "first_checkpoint": str(first),
        "corrupt_checkpoint": str(second),
        "recovery": recovery,
    }
    result = {
        "recovered_run_id": recovered.run_id,
        "recovered_step": recovered.step,
        "source": recovery["source"],
        "quarantine_created": bool(recovery["quarantined_state_path"]),
    }
    return _save_result(directory, result, metrics)


def run_worker_lock(lab_root: Path) -> dict[str, Any]:
    directory = _directory(lab_root, "worker-lock")
    run_dir = directory / "run"
    first = RunWorkerLock(run_dir)
    second = RunWorkerLock(run_dir)
    first.acquire("lock-run")
    blocked = False
    try:
        try:
            second.acquire("lock-run")
        except WorkerLockedError:
            blocked = True
    finally:
        first.release()
    second.acquire("lock-run")
    second.release()
    result = {
        "second_worker_blocked_while_first_held": blocked,
        "lock_reusable_after_release": True,
    }
    return _save_result(directory, result, {"lock_path": str(run_dir / "worker.lock")})


def run_cancel_recovery(lab_root: Path) -> dict[str, Any]:
    directory = _directory(lab_root, "cancel-recovery")
    config = _config(directory)
    store = StateStore(config.state_dir)
    state = RunState(
        "resilience-cancel-run",
        "cancel recovery",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store.save(state)
    command_dir = store.run_dir(state.run_id) / "commands"
    command_dir.mkdir(parents=True, exist_ok=True)
    command = command_dir / "cmd_cancel.json"
    resume = command_dir / "cmd_resume.json"
    atomic_write_json(command, {"action": "cancel", "command_id": "cmd_cancel"})
    atomic_write_json(resume, {"action": "resume", "command_id": "cmd_resume"})
    command.replace(command.with_suffix(".processing"))

    recover_processing_commands(command_dir)
    harness = GuardedHarness(ScriptedModel([]), config)
    harness.cancel(state.run_id)
    complete_commands(command_dir, "cancel")
    current = store.load(state.run_id)
    result = {
        "status": current.status.value,
        "stop_reason": current.stop_reason.value if current.stop_reason else None,
        "cancel_done": command.with_suffix(".done").exists(),
        "resume_still_pending": resume.exists(),
    }
    return _save_result(
        directory,
        result,
        {"pending": [path.name for path in pending_command_paths(command_dir)]},
    )


def run_revalidation(lab_root: Path) -> dict[str, Any]:
    directory = _directory(lab_root, "revalidation")
    config = _config(directory)
    store = StateStore(config.state_dir)
    state = RunState(
        "resilience-revalidation-source",
        "revalidation source",
        TaskContract(
            kind=TaskKind.REPAIR,
            test_profiles={"unit": (sys.executable, "-c", "print('validation ok')")},
            acceptance_profiles=("unit",),
        ),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store.save(state)
    original_version = state.state_version
    manager = RevalidationManager(store)
    record, _ = manager.create(state, "lab-revalidation")
    execute_revalidation(manager.request_path(state.run_id, record["revalidation_id"]))
    result = manager.load(state.run_id, record["revalidation_id"])
    current = store.load(state.run_id)
    return _save_result(
        directory,
        {
            "revalidation_status": result["status"],
            "validation_ok": result["validation_ok"],
            "source_state_version_unchanged": current.state_version == original_version,
            "artifacts": result["artifacts"],
        },
        {"revalidation_id": record["revalidation_id"]},
    )


def run_audit_verify(lab_root: Path) -> dict[str, Any]:
    directory = _directory(lab_root, "audit-verify")
    audit_path = directory / "audit.jsonl"
    log = AuditLog(audit_path)
    log.append(run_id="audit-lab", event="run.started", state_version=1)
    log.append(run_id="audit-lab", event="run.completed", state_version=2)
    valid = log.verify_details()
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[0])
    event["event"] = "tampered"
    tampered_path = directory / "audit-tampered.jsonl"
    tampered_path.write_text(
        "\n".join([json.dumps(event, ensure_ascii=False, sort_keys=True), *lines[1:]]) + "\n",
        encoding="utf-8",
    )
    tampered = AuditLog(tampered_path).verify_details()
    return _save_result(
        directory,
        {
            "valid": valid.to_dict(),
            "tampered": tampered.to_dict(),
        },
        {
            "valid_chain": str(audit_path),
            "tampered_chain": str(tampered_path),
        },
    )


RUNNERS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "checkpoint-recovery": run_checkpoint_recovery,
    "worker-lock": run_worker_lock,
    "cancel-recovery": run_cancel_recovery,
    "revalidation": run_revalidation,
    "audit-verify": run_audit_verify,
}


def run_resilience_scenario(lab_root: Path, scenario: str) -> dict[str, Any]:
    runner = RUNNERS.get(scenario)
    if runner is None:
        raise ValueError(f"Unknown resilience scenario: {scenario}")
    return runner(lab_root)
