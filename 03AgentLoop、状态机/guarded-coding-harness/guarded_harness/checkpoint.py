from __future__ import annotations

import json
import threading
from pathlib import Path

from .state_store import StateStore, atomic_write_json, read_json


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
            atomic_write_json(path, state.to_dict())
            return path

    def load(self, run_id: str, checkpoint_id: str | None = None):
        from .types import RunState

        paths = sorted(self.directory(run_id).glob("*.json"))
        if not paths:
            raise FileNotFoundError(f"No checkpoints for {run_id}")
        if checkpoint_id is not None:
            path = self.directory(run_id) / f"{checkpoint_id}.json"
        else:
            path = paths[-1]
        return RunState.from_dict(read_json(path)), path

    def list(self, run_id: str) -> list[dict]:
        return [read_json(path) for path in sorted(self.directory(run_id).glob("*.json"))]
