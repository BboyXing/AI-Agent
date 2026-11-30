from __future__ import annotations

from fastapi.testclient import TestClient

from guarded_harness.audit import AuditLog
from guarded_harness.server.app import create_app
from guarded_harness.state_store import StateStore


def test_sse_replays_after_last_event_id(config):
    store = StateStore(config.state_dir)
    directory = store.run_dir("sse-run")
    log = AuditLog(directory / "audit.jsonl")
    for index in range(3):
        log.append(
            run_id="sse-run",
            event="test.event",
            state_version=index + 1,
            payload={"index": index},
        )
    client = TestClient(create_app(config, spawn_worker=lambda path: None))
    response = client.get(
        "/api/runs/sse-run/events",
        params={"follow": "false", "after_seq": "1"},
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert "id: 2" in response.text
    assert "id: 3" in response.text
    assert "id: 1\n" not in response.text
    response = client.get(
        "/api/runs/sse-run/events",
        params={"follow": "false"},
        headers={"Last-Event-ID": "2"},
    )
    assert "id: 3" in response.text
    assert "id: 2" not in response.text
