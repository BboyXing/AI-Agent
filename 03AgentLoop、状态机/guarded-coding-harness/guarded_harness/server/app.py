from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse

from guarded_harness.audit import AuditLog
from guarded_harness.revalidation import RevalidationManager
from guarded_harness.state_store import StateStore, atomic_write_json
from guarded_harness.types import HarnessConfig, HarnessStatus, TaskContract, TaskKind
from guarded_harness.worker_lock import worker_lock_is_held

from .events import stream_audit
from .schemas import CommandAccepted, RunCommand, RunCreate, RunSummary


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def command_id_for(run_id: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(
        f"{run_id}\0{idempotency_key}".encode("utf-8")
    ).hexdigest()
    return f"cmd_{digest[:24]}"


@dataclass
class HarnessBackend:
    config: HarnessConfig
    spawn_worker: Callable[[Path], None] | None = None
    spawn_revalidation: Callable[[Path], None] | None = None
    store: StateStore = field(init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self):
        self.store = StateStore(self.config.state_dir)

    def requests_dir(self) -> Path:
        path = self.config.state_dir / "requests"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _worker_marker(self, run_id: str) -> Path:
        return self.store.run_dir(run_id) / "worker.json"

    def _worker_is_alive(self, run_id: str) -> bool:
        return worker_lock_is_held(self.store.run_dir(run_id))

    def _launch_worker(self, request_path: Path) -> None:
        run_id = request_path.stem
        if self._worker_is_alive(run_id):
            return
        if self.spawn_worker:
            self.spawn_worker(request_path)
            return
        log_path = self.store.run_dir(run_id) / "worker.log"
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "guarded_harness.server.worker",
                    "--request",
                    str(request_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        atomic_write_json(
            self._worker_marker(run_id),
            {"pid": process.pid, "request_path": str(request_path)},
        )

    def restore_active_workers(self) -> None:
        active_statuses = {
            HarnessStatus.RUNNING.value,
            HarnessStatus.WAITING_APPROVAL.value,
        }
        for request_path in sorted(self.requests_dir().glob("*.json")):
            run_id = request_path.stem
            run_dir = self.store.runs_root / run_id
            if not run_dir.exists():
                continue
            try:
                state = self.store.load(run_id)
            except (OSError, TypeError, ValueError, KeyError):
                # Let the Worker perform Checkpoint recovery and audit fail-closed checks.
                self._launch_worker(request_path)
            else:
                if state.status.value not in active_statuses:
                    continue
                self._launch_worker(request_path)

        revalidations = RevalidationManager(self.store)
        for summary in self.store.list_runs():
            run_id = summary["run_id"]
            for record in revalidations.list(run_id):
                if record.get("status") not in {"QUEUED", "RUNNING"}:
                    continue
                request_path = revalidations.request_path(
                    run_id,
                    str(record["revalidation_id"]),
                )
                if request_path.exists():
                    self.launch_revalidation(request_path)

    def launch_revalidation(self, request_path: Path) -> None:
        if self.spawn_revalidation:
            self.spawn_revalidation(request_path)
            return
        run_dir = request_path.parents[2]
        log_path = run_dir / "revalidation-worker.log"
        with log_path.open("ab") as log:
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "guarded_harness.server.revalidation_worker",
                    "--request",
                    str(request_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def start_run(self, payload: RunCreate, run_id: str | None = None) -> str:
        actual = run_id or f"run_{uuid.uuid4().hex[:12]}"
        contract = TaskContract(
            kind=TaskKind(payload.contract.kind),
            test_profiles={
                key: tuple(value) for key, value in payload.contract.test_profiles.items()
            },
            acceptance_profiles=tuple(payload.contract.acceptance_profiles),
            required_evidence_paths=tuple(payload.contract.required_evidence_paths),
            require_workspace_change=payload.contract.require_workspace_change,
        )
        request_path = self.requests_dir() / f"{actual}.json"
        atomic_write_json(
            request_path,
            {
                "run_id": actual,
                "task": payload.task,
                "contract": contract.to_dict(),
                "config": self.config.to_dict(),
            },
        )
        self._launch_worker(request_path)
        return actual

    def enqueue_command(
        self,
        run_id: str,
        payload: RunCommand,
        idempotency_key: str,
    ) -> str:
        state = self.store.load(run_id)
        if payload.expected_state_version != state.state_version:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "STALE_STATE",
                    "expected": state.state_version,
                    "provided": payload.expected_state_version,
                },
            )
        if payload.action in {"approve", "reject"} and not payload.operation_id:
            raise HTTPException(status_code=422, detail="operation_id is required")
        if payload.action == "reconcile" and not payload.resolution:
            raise HTTPException(status_code=422, detail="resolution is required")
        allowed_status = {
            "approve": {"WAITING_APPROVAL"},
            "reject": {"WAITING_APPROVAL"},
            "cancel": {"RUNNING", "WAITING_APPROVAL", "INTERRUPTED"},
            "resume": {"INTERRUPTED"},
            "reconcile": {"RECONCILIATION_REQUIRED"},
        }[payload.action]
        if state.status.value not in allowed_status:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "INVALID_STATE",
                    "current": state.status.value,
                    "allowed": sorted(allowed_status),
                },
            )
        command_id = command_id_for(run_id, idempotency_key)
        command_dir = self.store.run_dir(run_id) / "commands"
        existing = [
            *command_dir.glob(f"{command_id}.json"),
            *command_dir.glob(f"{command_id}.processing"),
            *command_dir.glob(f"{command_id}.done"),
            *command_dir.glob(f"{command_id}.failed"),
            *command_dir.glob(f"{command_id}.error.json"),
        ]
        if existing:
            return command_id
        command = {
            "command_id": command_id,
            "action": payload.action,
            "expected_state_version": payload.expected_state_version,
            "operation_id": payload.operation_id,
            "reason": payload.reason,
            "resolution": payload.resolution,
            "actor": "user",
        }
        with self._lock:
            self.store.enqueue_command(run_id, command)
        request_path = self.requests_dir() / f"{run_id}.json"
        if request_path.exists():
            self._launch_worker(request_path)
        return command_id


def create_app(
    config: HarnessConfig | None = None,
    *,
    spawn_worker: Callable[[Path], None] | None = None,
    spawn_revalidation: Callable[[Path], None] | None = None,
) -> FastAPI:
    workspace_root = Path(os.getenv("GUARDED_WORKSPACE", Path.cwd() / "workspace"))
    state_dir = Path(os.getenv("GUARDED_STATE_DIR", Path.cwd() / ".harness-state"))
    backend = HarnessBackend(
        config or HarnessConfig(workspace_root=workspace_root, state_dir=state_dir),
        spawn_worker=spawn_worker,
        spawn_revalidation=spawn_revalidation,
    )
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        backend.restore_active_workers()
        yield

    app = FastAPI(
        title="Guarded Coding Harness",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.backend = backend

    @app.post("/api/runs", response_model=dict, status_code=202)
    def create_run(payload: RunCreate):
        run_id = backend.start_run(payload)
        return {"run_id": run_id, "status": "accepted"}

    @app.get("/api/runs", response_model=list[RunSummary])
    def list_runs():
        return backend.store.list_runs()

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        try:
            return backend.store.load(run_id).to_dict()
        except FileNotFoundError as error:
            raise HTTPException(status_code=404, detail="Run not found") from error

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: str):
        try:
            state = backend.store.load(run_id)
        except FileNotFoundError as error:
            raise HTTPException(status_code=404, detail="Run not found") from error
        if state.status.value in {"RUNNING", "WAITING_APPROVAL", "VALIDATING"}:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "RUN_ACTIVE",
                    "status": state.status.value,
                    "message": "Cancel or finish the run before deleting it",
                },
            )
        destination = backend.store.archive_run(run_id)
        return {"run_id": run_id, "status": "archived", "archive_path": str(destination)}

    @app.get("/api/runs/{run_id}/audit")
    def get_audit(
        run_id: str,
        tool_call_id: str | None = None,
        actor: str | None = None,
        decision: str | None = None,
        event: str | None = None,
        after_seq: int = Query(default=0, ge=0),
    ):
        path = backend.store.run_dir(run_id) / "audit.jsonl"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Audit not found")
        items = AuditLog(path).read(after_seq=after_seq)
        filters = {
            "tool_call_id": tool_call_id,
            "actor": actor,
            "decision": decision,
            "event": event,
        }
        return [
            item.to_dict()
            for item in items
            if all(value is None or getattr(item, key) == value for key, value in filters.items())
        ]

    @app.get("/api/runs/{run_id}/audit/export")
    def export_audit(run_id: str):
        path = backend.store.run_dir(run_id) / "audit.jsonl"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Audit not found")
        return FileResponse(path, media_type="application/x-ndjson", filename=f"{run_id}-audit.jsonl")

    @app.get("/api/runs/{run_id}/audit/verify")
    def verify_audit(run_id: str):
        path = backend.store.run_dir(run_id) / "audit.jsonl"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Audit not found")
        return AuditLog(path).verify_details().to_dict()

    @app.get("/api/runs/{run_id}/events")
    async def events(
        run_id: str,
        after_seq: int = Query(default=0, ge=0),
        follow: bool = True,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ):
        path = backend.store.run_dir(run_id) / "audit.jsonl"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Audit not found")
        cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else after_seq
        return StreamingResponse(
            stream_audit(path, after_seq=cursor, follow=follow),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/runs/{run_id}/artifacts/{artifact_id}")
    def artifact(run_id: str, artifact_id: str):
        try:
            path, _ = backend.store.read_artifact(run_id, artifact_id)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(status_code=404, detail="Artifact not found") from error
        return FileResponse(path)

    @app.post("/api/runs/{run_id}/revalidations", status_code=202)
    def create_revalidation(
        run_id: str,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ):
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="Idempotency-Key is required")
        if len(idempotency_key) > 256:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key must not exceed 256 characters",
            )
        try:
            state = backend.store.load(run_id)
        except FileNotFoundError as error:
            raise HTTPException(status_code=404, detail="Run not found") from error
        if state.status.value != "COMPLETED":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "SOURCE_RUN_NOT_COMPLETED",
                    "current": state.status.value,
                },
            )
        manager = RevalidationManager(backend.store)
        with backend._lock:
            try:
                record, created = manager.create(state, idempotency_key)
            except RuntimeError as error:
                if str(error) == "REVALIDATION_IN_PROGRESS":
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "REVALIDATION_IN_PROGRESS"},
                    ) from error
                raise
        if created:
            backend.launch_revalidation(
                manager.request_path(run_id, record["revalidation_id"])
            )
        return {
            "revalidation_id": record["revalidation_id"],
            "source_run_id": run_id,
            "status": record["status"],
        }

    @app.get("/api/runs/{run_id}/revalidations")
    def list_revalidations(run_id: str):
        try:
            backend.store.load(run_id)
        except FileNotFoundError as error:
            raise HTTPException(status_code=404, detail="Run not found") from error
        return RevalidationManager(backend.store).list(run_id)

    @app.get("/api/runs/{run_id}/revalidations/{revalidation_id}")
    def get_revalidation(run_id: str, revalidation_id: str):
        try:
            backend.store.load(run_id)
            return RevalidationManager(backend.store).load(run_id, revalidation_id)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(
                status_code=404,
                detail="Revalidation not found",
            ) from error

    @app.post("/api/runs/{run_id}/commands", response_model=CommandAccepted, status_code=202)
    def command(
        run_id: str,
        payload: RunCommand,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ):
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="Idempotency-Key is required")
        if len(idempotency_key) > 256:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key must not exceed 256 characters",
            )
        command_id = backend.enqueue_command(run_id, payload, idempotency_key)
        return CommandAccepted(command_id=command_id, run_id=run_id)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    return app


app = create_app()
