from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .sandbox import WorkspaceSandbox
from .state_store import (
    StateStore,
    atomic_write_bytes,
    atomic_write_json,
    read_json,
    workspace_revision,
)
from .types import HarnessConfig, TaskContract
from .worker_lock import RunWorkerLock, WorkerLockedError


REVALIDATION_SCHEMA_VERSION = 1
ACTIVE_STATUSES = {"QUEUED", "RUNNING"}


def revalidation_id_for(run_id: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(
        f"{run_id}\0revalidation\0{idempotency_key}".encode("utf-8")
    ).hexdigest()
    return f"val_{digest[:24]}"


class RevalidationManager:
    def __init__(self, store: StateStore):
        self.store = store

    def root(self, run_id: str) -> Path:
        path = self.store.run_dir(run_id) / "revalidations"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def directory(self, run_id: str, revalidation_id: str) -> Path:
        if not revalidation_id.startswith("val_") or any(
            char in revalidation_id for char in ("/", "\\", "\0")
        ):
            raise ValueError("Invalid revalidation_id")
        path = self.root(run_id) / revalidation_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def record_path(self, run_id: str, revalidation_id: str) -> Path:
        return self.directory(run_id, revalidation_id) / "record.json"

    def request_path(self, run_id: str, revalidation_id: str) -> Path:
        return self.directory(run_id, revalidation_id) / "request.json"

    def load(self, run_id: str, revalidation_id: str) -> dict[str, Any]:
        return read_json(self.record_path(run_id, revalidation_id))

    def list(self, run_id: str) -> list[dict[str, Any]]:
        records = []
        for path in sorted(self.root(run_id).glob("val_*/record.json")):
            try:
                records.append(read_json(path))
            except (OSError, ValueError):
                continue
        return records

    def create(
        self,
        state,
        idempotency_key: str,
    ) -> tuple[dict[str, Any], bool]:
        revalidation_id = revalidation_id_for(state.run_id, idempotency_key)
        path = self.record_path(state.run_id, revalidation_id)
        if path.exists():
            return read_json(path), False
        for active in self.list(state.run_id):
            if active.get("status") in ACTIVE_STATUSES:
                raise RuntimeError("REVALIDATION_IN_PROGRESS")
        now = datetime.now(timezone.utc).isoformat()
        record = {
            "schema_version": REVALIDATION_SCHEMA_VERSION,
            "revalidation_id": revalidation_id,
            "source_run_id": state.run_id,
            "source_state_version": state.state_version,
            "status": "QUEUED",
            "created_at": now,
            "updated_at": now,
            "source_revision": state.workspace_revision,
            "current_revision": None,
            "final_revision": None,
            "validation_ok": None,
            "profiles": [],
            "artifacts": {},
            "error": None,
        }
        request = {
            "revalidation_id": revalidation_id,
            "source_run_id": state.run_id,
            "source_state_version": state.state_version,
            "source_revision": state.workspace_revision,
            "config": state.config.to_dict(),
            "contract": state.contract.to_dict(),
        }
        atomic_write_json(self.request_path(state.run_id, revalidation_id), request)
        atomic_write_json(path, record)
        return record, True

    def update(
        self,
        run_id: str,
        revalidation_id: str,
        **changes: Any,
    ) -> dict[str, Any]:
        record = self.load(run_id, revalidation_id)
        record.update(changes)
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(self.record_path(run_id, revalidation_id), record)
        return record


def _collect_diff(
    sandbox: WorkspaceSandbox,
    output_path: Path,
) -> str:
    diff_result = sandbox.run_argv(
        ("git", "diff", "--no-ext-diff", "--"),
        profile="revalidation_diff",
    )
    diff_parts = [diff_result.stdout + diff_result.stderr]
    status = sandbox.run_argv(
        ("git", "status", "--porcelain", "--untracked-files=all"),
        profile="revalidation_status",
    )
    git_root_result = sandbox.run_argv(
        ("git", "rev-parse", "--show-toplevel"),
        profile="revalidation_git_root",
    )
    git_root = (
        Path(git_root_result.stdout.strip())
        if git_root_result.returncode == 0
        else sandbox.workspace_root
    )
    for line in status.stdout.splitlines():
        if not line.startswith("?? "):
            continue
        relative = line[3:]
        if not relative:
            continue
        if any(
            part in {"__pycache__", ".pytest_cache", "node_modules", "dist"}
            for part in Path(relative).parts
        ):
            continue
        candidate = (git_root / relative).resolve()
        resolved = sandbox.resolve_path(str(candidate), must_exist=True)
        item = sandbox.run_argv(
            ("git", "diff", "--no-index", "--", "/dev/null", str(resolved)),
            profile="revalidation_untracked_diff",
        )
        diff_parts.append(item.stdout + item.stderr)
    text = "".join(diff_parts)
    atomic_write_bytes(output_path, text.encode("utf-8"))
    return text


def run_revalidation(request_path: Path) -> None:
    request = read_json(request_path)
    run_id = request["source_run_id"]
    revalidation_id = request["revalidation_id"]
    config = HarnessConfig.from_dict(request["config"])
    store = StateStore(config.state_dir)
    run_dir = RevalidationManager(store).directory(run_id, revalidation_id)
    worker_lock = RunWorkerLock(run_dir)
    try:
        worker_lock.acquire(revalidation_id)
    except WorkerLockedError:
        return
    try:
        _run_revalidation_locked(request_path)
    finally:
        worker_lock.release()


def _run_revalidation_locked(request_path: Path) -> None:
    request = read_json(request_path)
    run_id = request["source_run_id"]
    revalidation_id = request["revalidation_id"]
    config = HarnessConfig.from_dict(request["config"])
    contract = TaskContract.from_dict(request["contract"])
    store = StateStore(config.state_dir)
    manager = RevalidationManager(store)
    source_audit = AuditLog(store.run_dir(run_id) / "audit.jsonl")
    run_dir = manager.directory(run_id, revalidation_id)
    sandbox = WorkspaceSandbox(
        config.workspace_root,
        config.protected_paths,
        timeout_seconds=config.budget.command_timeout_seconds,
        max_output_bytes=config.budget.max_output_bytes,
        allowed_env_names=config.allowed_env_names,
    )

    manager.update(run_id, revalidation_id, status="RUNNING")

    try:
        audit_check = source_audit.verify_details()
        if not audit_check.valid:
            raise RuntimeError(
                "AUDIT_CORRUPT: "
                + (audit_check.error or "audit verification failed")
            )
        source_audit.append(
            run_id=run_id,
            event="revalidation.started",
            state_version=int(request["source_state_version"]),
            actor="user",
            rule="revalidation",
            decision="allow",
            code="STARTED",
            workspace_revision=workspace_revision(config.workspace_root),
            payload={"revalidation_id": revalidation_id},
        )
        current_revision = workspace_revision(config.workspace_root)
        results = []
        for profile in contract.acceptance_profiles:
            result = sandbox.run_profile(profile, contract.test_profiles)
            results.append(
                {
                    "profile": profile,
                    "argv": list(result.argv),
                    "returncode": result.returncode,
                    "timed_out": result.timed_out,
                    "truncated": result.truncated,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "workspace_revision": workspace_revision(config.workspace_root),
                }
            )
        final_revision = workspace_revision(config.workspace_root)
        revision_ok = (
            final_revision == current_revision
            and all(item["workspace_revision"] == final_revision for item in results)
        )
        validation_ok = revision_ok and all(
            int(item["returncode"]) == 0 for item in results
        )

        acceptance_path = run_dir / "acceptance.log"
        acceptance_text = "\n\n".join(
            f"PROFILE {item['profile']} EXIT {item['returncode']}\n"
            f"STDOUT:\n{item['stdout']}\nSTDERR:\n{item['stderr']}"
            for item in results
        )
        atomic_write_bytes(acceptance_path, acceptance_text.encode("utf-8"))
        diff_path = run_dir / "changes.diff"
        _collect_diff(sandbox, diff_path)

        record = manager.update(
            run_id,
            revalidation_id,
            status="COMPLETED",
            current_revision=current_revision,
            final_revision=final_revision,
            validation_ok=validation_ok,
            profiles=[
                {key: value for key, value in item.items() if key not in {"stdout", "stderr"}}
                for item in results
            ],
            artifacts={
                "acceptance_log": str(acceptance_path),
                "diff": str(diff_path),
            },
        )
        source_audit.append(
            run_id=run_id,
            event="revalidation.completed",
            state_version=int(request["source_state_version"]),
            actor="harness",
            rule="revalidation",
            decision="allow" if validation_ok else "deny",
            code="OK" if validation_ok else "VALIDATION_FAILED",
            workspace_revision=final_revision,
            payload=record,
        )
    except Exception as error:
        record = manager.update(
            run_id,
            revalidation_id,
            status="FAILED",
            error=f"{type(error).__name__}: {error}",
            current_revision=workspace_revision(config.workspace_root),
        )
        try:
            source_audit.append(
                run_id=run_id,
                event="revalidation.failed",
                state_version=int(request["source_state_version"]),
                actor="harness",
                rule="revalidation",
                decision="deny",
                code="ERROR",
                workspace_revision=workspace_revision(config.workspace_root),
                payload=record,
            )
        except (OSError, ValueError, KeyError):
            pass
