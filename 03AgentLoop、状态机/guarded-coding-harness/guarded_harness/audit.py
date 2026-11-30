from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .types import canonical_json


@dataclass(slots=True)
class AuditEvent:
    seq: int
    run_id: str
    event: str
    timestamp: str
    state_version: int
    tool_call_id: str | None = None
    actor: str = "harness"
    rule: str | None = None
    decision: str | None = None
    code: str | None = None
    workspace_revision: str | None = None
    duration_ms: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    previous_hash: str = ""
    event_hash: str = ""

    def body(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "run_id": self.run_id,
            "event": self.event,
            "timestamp": self.timestamp,
            "state_version": self.state_version,
            "tool_call_id": self.tool_call_id,
            "actor": self.actor,
            "rule": self.rule,
            "decision": self.decision,
            "code": self.code,
            "workspace_revision": self.workspace_revision,
            "duration_ms": self.duration_ms,
            "payload": self.payload,
            "previous_hash": self.previous_hash,
        }

    def to_dict(self) -> dict[str, Any]:
        result = self.body()
        result["event_hash"] = self.event_hash
        return result

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AuditEvent:
        return cls(
            seq=int(raw["seq"]),
            run_id=raw["run_id"],
            event=raw["event"],
            timestamp=raw["timestamp"],
            state_version=int(raw["state_version"]),
            tool_call_id=raw.get("tool_call_id"),
            actor=raw.get("actor", "harness"),
            rule=raw.get("rule"),
            decision=raw.get("decision"),
            code=raw.get("code"),
            workspace_revision=raw.get("workspace_revision"),
            duration_ms=raw.get("duration_ms"),
            payload=raw.get("payload", {}),
            previous_hash=raw.get("previous_hash", ""),
            event_hash=raw.get("event_hash", ""),
        )


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def append(
        self,
        *,
        run_id: str,
        event: str,
        state_version: int,
        tool_call_id: str | None = None,
        actor: str = "harness",
        rule: str | None = None,
        decision: str | None = None,
        code: str | None = None,
        workspace_revision: str | None = None,
        duration_ms: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> AuditEvent:
        with self._lock:
            events = self.read()
            seq = events[-1].seq + 1 if events else 1
            previous_hash = events[-1].event_hash if events else ""
            item = AuditEvent(
                seq=seq,
                run_id=run_id,
                event=event,
                timestamp=datetime.now(timezone.utc).isoformat(),
                state_version=state_version,
                tool_call_id=tool_call_id,
                actor=actor,
                rule=rule,
                decision=decision,
                code=code,
                workspace_revision=workspace_revision,
                duration_ms=duration_ms,
                payload=payload or {},
                previous_hash=previous_hash,
            )
            item.event_hash = hashlib.sha256(
                (previous_hash + canonical_json(item.body())).encode()
            ).hexdigest()
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(item.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            return item

    def read(self, *, after_seq: int = 0) -> list[AuditEvent]:
        with self._lock:
            if not self.path.exists():
                return []
            result: list[AuditEvent] = []
            with self.path.open(encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    item = AuditEvent.from_dict(json.loads(line))
                    if item.seq > after_seq:
                        result.append(item)
            return result

    def verify(self) -> bool:
        previous_hash = ""
        expected_seq = 1
        for item in self.read():
            if item.seq != expected_seq or item.previous_hash != previous_hash:
                return False
            expected_hash = hashlib.sha256(
                (item.previous_hash + canonical_json(item.body())).encode()
            ).hexdigest()
            if item.event_hash != expected_hash:
                return False
            previous_hash = item.event_hash
            expected_seq += 1
        return True
