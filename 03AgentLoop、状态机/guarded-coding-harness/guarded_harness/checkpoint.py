from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .state_store import StateStore, atomic_write_json, read_json
from .types import canonical_json


CHECKPOINT_SCHEMA_VERSION = 1


class CheckpointManager:
    def __init__(self, store: StateStore):
        self.store = store
        self._lock = threading.RLock()

    def directory(self, run_id: str) -> Path:
        path = self.store.run_dir(run_id) / "checkpoints"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save(self, state) -> Path:
        with self._lock:
            sequence = len(list(self.directory(state.run_id).glob("*.json"))) + 1
            checkpoint_id = f"{sequence:06d}"
            path = self.directory(state.run_id) / f"{checkpoint_id}.json"
            state.checkpoint_id = checkpoint_id
            state_dict = state.to_dict()
            atomic_write_json(
                path,
                {
                    "schema_version": CHECKPOINT_SCHEMA_VERSION,
                    "run_id": state.run_id,
                    "checkpoint_id": checkpoint_id,
                    "state_sha256": hashlib.sha256(
                        canonical_json(state_dict).encode("utf-8")
                    ).hexdigest(),
                    "saved_at": datetime.now(timezone.utc).isoformat(),
                    "state": state_dict,
                },
            )
            return path

    def load(self, run_id: str, checkpoint_id: str | None = None):
        paths = sorted(self.directory(run_id).glob("*.json"))
        if not paths:
            raise FileNotFoundError(f"No checkpoints for {run_id}")
        if checkpoint_id is not None:
            path = self.directory(run_id) / f"{checkpoint_id}.json"
        else:
            path = paths[-1]
        return self._load_file(path, expected_run_id=run_id), path

    def load_latest_valid(self, run_id: str):
        errors: list[str] = []
        for path in reversed(sorted(self.directory(run_id).glob("*.json"))):
            try:
                return self._load_file(path, expected_run_id=run_id), path
            except (OSError, TypeError, ValueError, KeyError) as error:
                errors.append(f"{path.name}: {type(error).__name__}: {error}")
        detail = "; ".join(errors[-3:]) if errors else "no checkpoint files"
        raise FileNotFoundError(f"No valid checkpoint for {run_id}: {detail}")

    @staticmethod
    def _load_file(path: Path, *, expected_run_id: str):
        from .types import RunState

        raw = read_json(path)
        if not isinstance(raw, dict):
            raise ValueError("Checkpoint root must be an object")
        if "state" in raw:
            if int(raw.get("schema_version", 0)) != CHECKPOINT_SCHEMA_VERSION:
                raise ValueError("Unsupported checkpoint schema version")
            if raw.get("run_id") != expected_run_id:
                raise ValueError("Checkpoint run_id does not match")
            if raw.get("checkpoint_id") != path.stem:
                raise ValueError("Checkpoint id does not match filename")
            state_raw = raw.get("state")
            if not isinstance(state_raw, dict):
                raise ValueError("Checkpoint state must be an object")
            expected_hash = str(raw.get("state_sha256") or "")
            actual_hash = hashlib.sha256(
                canonical_json(state_raw).encode("utf-8")
            ).hexdigest()
            if not expected_hash or expected_hash != actual_hash:
                raise ValueError("Checkpoint state hash does not match")
        else:
            state_raw = raw
        state = RunState.from_dict(state_raw)
        if state.run_id != expected_run_id:
            raise ValueError("Checkpoint state run_id does not match")
        return state

    def list(self, run_id: str) -> list[dict]:
        return [read_json(path) for path in sorted(self.directory(run_id).glob("*.json"))]
