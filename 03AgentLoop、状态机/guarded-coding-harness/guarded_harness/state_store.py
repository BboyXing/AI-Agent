from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .types import canonical_json


def atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    try:
        directory_fd = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, canonical_json(value).encode("utf-8"))


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


class StateStore:
    def __init__(self, root: Path):
        self.root = root
        self.runs_root = root / "runs"
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def run_dir(self, run_id: str) -> Path:
        if not run_id or "/" in run_id or "\\" in run_id:
            raise ValueError("Invalid run_id")
        path = self.runs_root / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def state_path(self, run_id: str) -> Path:
        return self.run_dir(run_id) / "state.json"

    def load(self, run_id: str):
        from .types import RunState

        return RunState.from_dict(read_json(self.state_path(run_id)))

    def load_recoverable(self, run_id: str):
        from .checkpoint import CheckpointManager
        from .types import RunState

        state_path = self.state_path(run_id)
        if state_path.exists():
            try:
                state = RunState.from_dict(read_json(state_path))
                if state.run_id != run_id:
                    raise ValueError("State run_id does not match requested run")
                return state, {"source": "state"}
            except (OSError, TypeError, ValueError, KeyError) as error:
                quarantine = self.run_dir(run_id) / "quarantine"
                quarantine.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                destination = quarantine / f"state-{stamp}.json"
                try:
                    state_path.replace(destination)
                except OSError:
                    destination = state_path
                state_error = f"{type(error).__name__}: {error}"
            else:
                destination = None
                state_error = None
        else:
            destination = None
            state_error = "state.json does not exist"

        checkpoints = CheckpointManager(self)
        state, checkpoint_path = checkpoints.load_latest_valid(run_id)
        atomic_write_json(state_path, state.to_dict())
        recovery = {
            "source": "checkpoint",
            "checkpoint_path": str(checkpoint_path),
            "quarantined_state_path": str(destination) if destination else None,
            "state_error": state_error,
        }
        report_path = self.run_dir(run_id) / "recovery-report.json"
        atomic_write_json(
            report_path,
            {
                **recovery,
                "run_id": run_id,
                "recovered_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        recovery["report_path"] = str(report_path)
        return state, recovery

    def save(self, state) -> Path:
        with self._lock:
            state.state_version += 1
            now = datetime.now(timezone.utc).isoformat()
            state.updated_at = now
            if not state.created_at:
                state.created_at = now
            path = self.state_path(state.run_id)
            atomic_write_json(path, state.to_dict())
            return path

    def list_runs(self) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for path in sorted(self.runs_root.glob("*/state.json")):
            try:
                data = read_json(path)
                runs.append(
                    {
                        "run_id": data["run_id"],
                        "task": data["task"],
                        "status": data["status"],
                        "state_version": data["state_version"],
                        "stop_reason": data.get("stop_reason"),
                        "created_at": data.get("created_at")
                        or datetime.fromtimestamp(path.stat().st_ctime, timezone.utc).isoformat(),
                        "updated_at": data.get("updated_at")
                        or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
                    }
                )
            except (OSError, ValueError, KeyError):
                continue
        return runs

    def archive_run(self, run_id: str) -> Path:
        with self._lock:
            source = self.run_dir(run_id)
            if not (source / "state.json").exists():
                raise FileNotFoundError(run_id)
            trash = self.root / "trash"
            trash.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            destination = trash / f"{stamp}-{run_id}"
            source.replace(destination)
            return destination

    def write_artifact(
        self,
        run_id: str,
        artifact_id: str,
        content: str,
        suffix: str = ".txt",
    ) -> Path:
        if "/" in artifact_id or "\\" in artifact_id:
            raise ValueError("Invalid artifact_id")
        path = self.run_dir(run_id) / "artifacts" / f"{artifact_id}{suffix}"
        atomic_write_bytes(path, content.encode("utf-8"))
        return path

    def read_artifact(self, run_id: str, artifact_id: str) -> tuple[Path, str]:
        directory = self.run_dir(run_id) / "artifacts"
        for suffix in (".json", ".log", ".diff", ".txt"):
            path = directory / f"{artifact_id}{suffix}"
            if path.exists():
                return path, path.read_text(encoding="utf-8")
        raise FileNotFoundError(artifact_id)

    def enqueue_command(self, run_id: str, command: dict[str, Any]) -> Path:
        command_id = str(command["command_id"])
        path = self.run_dir(run_id) / "commands" / f"{command_id}.json"
        atomic_write_json(path, command)
        return path

    def list_commands(self, run_id: str) -> list[dict[str, Any]]:
        directory = self.run_dir(run_id) / "commands"
        directory.mkdir(parents=True, exist_ok=True)
        return [read_json(path) for path in sorted(directory.glob("*.json"))]

    def claim_command(self, run_id: str, command_id: str) -> Path | None:
        source = self.run_dir(run_id) / "commands" / f"{command_id}.json"
        if not source.exists():
            return None
        target = source.with_suffix(".processing")
        source.replace(target)
        return target

    def finish_command(self, processing_path: Path) -> None:
        target = processing_path.with_suffix(".done")
        processing_path.replace(target)


def workspace_revision(root: Path, ignored_names: set[str] | None = None) -> str:
    ignored = ignored_names or {
        ".git",
        ".harness-state",
        ".harness-runtime",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        "dist",
    }
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if any(part in ignored for part in path.relative_to(root).parts):
            continue
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\0")
    return digest.hexdigest()
