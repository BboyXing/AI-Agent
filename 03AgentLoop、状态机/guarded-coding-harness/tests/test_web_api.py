from __future__ import annotations

from fastapi.testclient import TestClient

from guarded_harness.audit import AuditLog
from guarded_harness.server.app import create_app
from guarded_harness.state_store import StateStore, workspace_revision
from guarded_harness.types import HarnessStatus, RunState, StopReason, TaskContract, TaskKind


def make_client(config):
    spawned = []
    app = create_app(config, spawn_worker=lambda path: spawned.append(path))
    return TestClient(app), spawned


def test_create_run_writes_durable_request(config):
    client, spawned = make_client(config)
    response = client.post(
        "/api/runs",
        json={
            "task": "Inspect the project",
            "contract": {
                "kind": "understand",
                "required_evidence_paths": ["value.txt"],
            },
        },
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert (config.state_dir / "requests" / f"{run_id}.json").exists()
    assert len(spawned) == 1


def test_command_version_conflict_and_idempotency(config):
    client, _ = make_client(config)
    store = StateStore(config.state_dir)
    state = RunState(
        "api-run",
        "task",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
    )
    state.workspace_revision = workspace_revision(config.workspace_root)
    store.save(state)
    payload = {
        "action": "cancel",
        "expected_state_version": state.state_version,
        "reason": "test",
    }
    stale = client.post(
        f"/api/runs/{state.run_id}/commands",
        json={**payload, "expected_state_version": state.state_version - 1},
        headers={"Idempotency-Key": "stale"},
    )
    assert stale.status_code == 409
    accepted = client.post(
        f"/api/runs/{state.run_id}/commands",
        json=payload,
        headers={"Idempotency-Key": "same-command"},
    )
    duplicate = client.post(
        f"/api/runs/{state.run_id}/commands",
        json=payload,
        headers={"Idempotency-Key": "same-command"},
    )
    assert accepted.status_code == 202
    assert duplicate.json() == accepted.json()
    assert len(list((config.state_dir / "runs" / state.run_id / "commands").glob("*.json"))) == 1


def test_audit_filter_export_and_snapshot(config):
    client, _ = make_client(config)
    store = StateStore(config.state_dir)
    state = RunState(
        "audit-api-run",
        "task",
        TaskContract(TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.RUNNING,
    )
    state.workspace_revision = workspace_revision(config.workspace_root)
    store.save(state)
    log = AuditLog(store.run_dir(state.run_id) / "audit.jsonl")
    log.append(
        run_id=state.run_id,
        event="gate.rejected",
        state_version=state.state_version,
        tool_call_id="call-1",
        actor="agent",
        rule="sandbox",
        decision="deny",
        code="PATH_ESCAPE",
    )
    log.append(
        run_id=state.run_id,
        event="run.completed",
        state_version=state.state_version,
        actor="harness",
        decision="allow",
        code="OK",
    )
    response = client.get(
        f"/api/runs/{state.run_id}/audit",
        params={"tool_call_id": "call-1"},
    )
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["rule"] == "sandbox"
    exported = client.get(f"/api/runs/{state.run_id}/audit/export")
    assert exported.status_code == 200
    assert b"gate.rejected" in exported.content
    snapshot = client.get(f"/api/runs/{state.run_id}")
    assert snapshot.json()["run_id"] == state.run_id


def test_delete_terminal_run_archives_complete_directory(config):
    client, _ = make_client(config)
    store = StateStore(config.state_dir)
    state = RunState(
        "delete-run",
        "finished",
        TaskContract(TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.COMPLETED,
        stop_reason=StopReason.COMPLETED,
    )
    state.workspace_revision = workspace_revision(config.workspace_root)
    store.save(state)
    run_dir = store.run_dir(state.run_id)
    assert (run_dir / "state.json").exists()

    response = client.delete(f"/api/runs/{state.run_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "archived"
    assert not run_dir.exists()
    archived = list((config.state_dir / "trash").glob(f"*-{state.run_id}"))
    assert len(archived) == 1
    assert (archived[0] / "state.json").exists()


def test_delete_active_run_is_rejected(config):
    client, _ = make_client(config)
    store = StateStore(config.state_dir)
    state = RunState(
        "active-delete-run",
        "active",
        TaskContract(TaskKind.REPAIR),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
    )
    state.workspace_revision = workspace_revision(config.workspace_root)
    store.save(state)

    response = client.delete(f"/api/runs/{state.run_id}")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "RUN_ACTIVE"
    assert (config.state_dir / "runs" / state.run_id / "state.json").exists()
