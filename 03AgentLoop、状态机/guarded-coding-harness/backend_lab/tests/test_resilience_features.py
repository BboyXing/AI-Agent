from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.harness import GuardedHarness
from guarded_harness.revalidation import RevalidationManager, run_revalidation
from guarded_harness.server.app import command_id_for, create_app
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
from tests.conftest import ScriptedModel
from backend_lab.resilience import RESILIENCE_SCENARIOS, run_resilience_scenario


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
    (workspace / "value.txt").write_text("value\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=workspace, check=True)
    return workspace


def _config(tmp_path: Path) -> HarnessConfig:
    return HarnessConfig(
        workspace_root=_workspace(tmp_path),
        state_dir=tmp_path / "state",
    )


def _completed_state(config: HarnessConfig, run_id: str = "completed-run") -> RunState:
    return RunState(
        run_id,
        "completed",
        TaskContract(kind=TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )


def test_corrupt_state_recovers_latest_valid_checkpoint(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    checkpoints = CheckpointManager(store)
    state = _completed_state(config, "checkpoint-recovery-run")
    state.step = 3
    state.budget_usage.steps_used = 3
    store.save(state)
    first = checkpoints.save(state)
    state.step = 4
    state.budget_usage.steps_used = 4
    second = checkpoints.save(state)

    second.write_text("{broken checkpoint", encoding="utf-8")
    store.state_path(state.run_id).write_text("{broken state", encoding="utf-8")

    recovered, info = store.load_recoverable(state.run_id)
    assert info["source"] == "checkpoint"
    assert info["checkpoint_path"] == str(first)
    assert recovered.run_id == state.run_id
    assert recovered.step == 3
    assert list((store.run_dir(state.run_id) / "quarantine").glob("state-*.json"))


def test_missing_state_and_legacy_checkpoint_are_supported(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = _completed_state(config, "legacy-checkpoint-run")
    state.step = 2
    run_dir = store.run_dir(state.run_id)
    checkpoint_dir = run_dir / "checkpoints"
    checkpoint_dir.mkdir(parents=True)
    atomic_write_json(checkpoint_dir / "000001.json", state.to_dict())

    recovered, info = store.load_recoverable(state.run_id)
    assert info["source"] == "checkpoint"
    assert recovered.step == 2
    assert info["report_path"].endswith("recovery-report.json")


def test_resume_fails_closed_when_audit_chain_is_corrupt(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = _completed_state(config, "audit-corrupt-run")
    store.save(state)
    CheckpointManager(store).save(state)
    audit_path = store.run_dir(state.run_id) / "audit.jsonl"
    audit_path.write_text('{"seq": 1, "event": "tampered"}\n', encoding="utf-8")

    harness = GuardedHarness(ScriptedModel([]), config)
    with pytest.raises(RuntimeError, match="AUDIT_CORRUPT"):
        harness.resume(state.run_id)


def test_resume_recovers_checkpoint_and_records_audit_event(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = _completed_state(config, "checkpoint-resume-run")
    store.save(state)
    CheckpointManager(store).save(state)
    store.state_path(state.run_id).write_text("{broken state", encoding="utf-8")

    result = GuardedHarness(ScriptedModel([]), config).resume(state.run_id)
    assert result.status is HarnessStatus.COMPLETED
    events = AuditLog(store.run_dir(state.run_id) / "audit.jsonl").read()
    assert any(item.event == "state.recovered_from_checkpoint" for item in events)


def test_worker_lock_allows_only_one_owner(tmp_path: Path):
    run_dir = tmp_path / "run"
    first = RunWorkerLock(run_dir)
    second = RunWorkerLock(run_dir)
    first.acquire("run")
    try:
        with pytest.raises(WorkerLockedError):
            second.acquire("run")
    finally:
        first.release()
    second.acquire("run")
    second.release()


def test_processing_commands_are_recovered_and_only_cancel_is_completed(tmp_path: Path):
    command_dir = tmp_path / "commands"
    command_dir.mkdir()
    cancel = command_dir / "cmd_cancel.json"
    resume = command_dir / "cmd_resume.json"
    cancel.write_text('{"action": "cancel"}', encoding="utf-8")
    resume.write_text('{"action": "resume"}', encoding="utf-8")
    cancel.replace(cancel.with_suffix(".processing"))

    recover_processing_commands(command_dir)
    assert cancel.exists()
    complete_commands(command_dir, "cancel")
    assert cancel.with_suffix(".done").exists()
    assert resume.exists()
    assert pending_command_paths(command_dir) == [resume]


def test_cancel_is_idempotent_and_writes_one_interruption_event(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = RunState(
        "idempotent-cancel-run",
        "wait",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store.save(state)
    harness = GuardedHarness(ScriptedModel([]), config)
    harness.cancel(state.run_id)
    harness.cancel(state.run_id)

    interrupted = store.load(state.run_id)
    events = AuditLog(store.run_dir(state.run_id) / "audit.jsonl").read()
    assert interrupted.status is HarnessStatus.INTERRUPTED
    assert [item.event for item in events].count("run.interrupted") == 1


def test_idempotency_key_is_hashed_and_duplicate_commands_reuse_id(tmp_path: Path):
    config = _config(tmp_path)
    spawned: list[Path] = []
    app = create_app(config, spawn_worker=spawned.append)
    client = TestClient(app)
    store = StateStore(config.state_dir)
    state = RunState(
        "idempotency-run",
        "wait",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store.save(state)
    request_path = config.state_dir / "requests" / f"{state.run_id}.json"
    atomic_write_json(
        request_path,
        {
            "run_id": state.run_id,
            "task": state.task,
            "contract": state.contract.to_dict(),
            "config": config.to_dict(),
        },
    )
    key = "../../unsafe key/with spaces"
    first = client.post(
        f"/api/runs/{state.run_id}/commands",
        json={
            "action": "cancel",
            "expected_state_version": state.state_version,
        },
        headers={"Idempotency-Key": key},
    )
    second = client.post(
        f"/api/runs/{state.run_id}/commands",
        json={
            "action": "cancel",
            "expected_state_version": state.state_version,
        },
        headers={"Idempotency-Key": key},
    )

    assert first.status_code == 202
    assert first.json() == second.json()
    expected_id = command_id_for(state.run_id, key)
    assert first.json()["command_id"] == expected_id
    assert "/" not in expected_id
    assert (store.run_dir(state.run_id) / "commands" / f"{expected_id}.json").exists()
    too_long = client.post(
        f"/api/runs/{state.run_id}/commands",
        json={
            "action": "cancel",
            "expected_state_version": state.state_version,
        },
        headers={"Idempotency-Key": "x" * 257},
    )
    assert too_long.status_code == 422


def test_revalidation_runs_without_mutating_completed_run(tmp_path: Path):
    config = _config(tmp_path)
    profile = (
        sys.executable,
        "-c",
        "from pathlib import Path; assert Path('value.txt').read_text() == 'value\\n'",
    )
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={"unit": profile},
        acceptance_profiles=("unit",),
    )
    state = RunState(
        "revalidation-run",
        "verify",
        contract,
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store = StateStore(config.state_dir)
    store.save(state)
    original = (state.state_version, state.status)

    manager = RevalidationManager(store)
    record, created = manager.create(state, "manual-check")
    assert created is True
    run_revalidation(manager.request_path(state.run_id, record["revalidation_id"]))

    final_record = manager.load(state.run_id, record["revalidation_id"])
    unchanged = store.load(state.run_id)
    assert final_record["status"] == "COMPLETED"
    assert final_record["validation_ok"] is True
    assert Path(final_record["artifacts"]["acceptance_log"]).exists()
    assert (unchanged.state_version, unchanged.status) == original
    assert AuditLog(store.run_dir(state.run_id) / "audit.jsonl").verify()


def test_revalidation_fails_when_workspace_changes_during_acceptance(tmp_path: Path):
    config = _config(tmp_path)
    profile = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('new.txt').write_text('changed\\n')",
    )
    state = RunState(
        "revalidation-revision-run",
        "verify",
        TaskContract(
            kind=TaskKind.REPAIR,
            test_profiles={"unit": profile},
            acceptance_profiles=("unit",),
        ),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store = StateStore(config.state_dir)
    store.save(state)
    manager = RevalidationManager(store)
    record, _ = manager.create(state, "revision-check")
    run_revalidation(manager.request_path(state.run_id, record["revalidation_id"]))

    result = manager.load(state.run_id, record["revalidation_id"])
    assert result["status"] == "COMPLETED"
    assert result["validation_ok"] is False
    assert result["current_revision"] != result["final_revision"]


def test_revalidation_api_is_async_and_idempotent(tmp_path: Path):
    config = _config(tmp_path)
    profile = (sys.executable, "-c", "print('ok')")
    state = RunState(
        "revalidation-api-run",
        "verify",
        TaskContract(
            kind=TaskKind.REPAIR,
            test_profiles={"unit": profile},
            acceptance_profiles=("unit",),
        ),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store = StateStore(config.state_dir)
    store.save(state)
    spawned: list[Path] = []
    client = TestClient(
        create_app(
            config,
            spawn_worker=lambda _path: None,
            spawn_revalidation=spawned.append,
        )
    )

    first = client.post(
        f"/api/runs/{state.run_id}/revalidations",
        headers={"Idempotency-Key": "same-revalidation"},
    )
    second = client.post(
        f"/api/runs/{state.run_id}/revalidations",
        headers={"Idempotency-Key": "same-revalidation"},
    )
    assert first.status_code == 202
    assert first.json() == second.json()
    assert len(spawned) == 1
    conflict = client.post(
        f"/api/runs/{state.run_id}/revalidations",
        headers={"Idempotency-Key": "different-revalidation"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "REVALIDATION_IN_PROGRESS"

    revalidation_id = first.json()["revalidation_id"]
    run_revalidation(spawned[0])
    result = client.get(
        f"/api/runs/{state.run_id}/revalidations/{revalidation_id}"
    )
    assert result.status_code == 200
    assert result.json()["status"] == "COMPLETED"
    assert result.json()["validation_ok"] is True
    assert store.load(state.run_id).state_version == state.state_version


def test_revalidation_rejects_unfinished_source_run_and_long_key(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = RunState(
        "unfinished-revalidation-run",
        "wait",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.INTERRUPTED,
        workspace_revision=workspace_revision(config.workspace_root),
    )
    store.save(state)
    client = TestClient(create_app(config, spawn_worker=lambda _path: None))
    response = client.post(
        f"/api/runs/{state.run_id}/revalidations",
        headers={"Idempotency-Key": "check"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "SOURCE_RUN_NOT_COMPLETED"

    state.status = HarnessStatus.COMPLETED
    store.save(state)
    too_long = client.post(
        f"/api/runs/{state.run_id}/revalidations",
        headers={"Idempotency-Key": "x" * 257},
    )
    assert too_long.status_code == 422


def test_audit_verify_api_reports_tampering(tmp_path: Path):
    config = _config(tmp_path)
    store = StateStore(config.state_dir)
    state = _completed_state(config, "audit-api-run")
    store.save(state)
    audit_path = store.run_dir(state.run_id) / "audit.jsonl"
    log = AuditLog(audit_path)
    log.append(
        run_id=state.run_id,
        event="run.completed",
        state_version=state.state_version,
    )
    client = TestClient(create_app(config, spawn_worker=lambda _path: None))
    valid = client.get(f"/api/runs/{state.run_id}/audit/verify")
    assert valid.status_code == 200
    assert valid.json()["valid"] is True

    lines = audit_path.read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[0])
    event["event"] = "tampered"
    audit_path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    invalid = client.get(f"/api/runs/{state.run_id}/audit/verify")
    assert invalid.status_code == 200
    assert invalid.json()["valid"] is False
    assert invalid.json()["first_invalid_seq"] == 1


@pytest.mark.parametrize("scenario", RESILIENCE_SCENARIOS)
def test_resilience_lab_scenarios_complete(tmp_path: Path, scenario: str):
    result = run_resilience_scenario(tmp_path, scenario)
    assert result
    assert (
        tmp_path / "resilience" / scenario / "experiment.json"
    ).exists()
