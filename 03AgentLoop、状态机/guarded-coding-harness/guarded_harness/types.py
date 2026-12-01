from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal


class HarnessStatus(str, Enum):
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    VALIDATING = "VALIDATING"
    INTERRUPTED = "INTERRUPTED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"
    COMPLETED = "COMPLETED"


class StopReason(str, Enum):
    COMPLETED = "COMPLETED"
    MAX_STEPS = "MAX_STEPS"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    USER_CANCELLED = "USER_CANCELLED"
    UNKNOWN_RESULT = "UNKNOWN_RESULT"
    WORKSPACE_CHANGED = "WORKSPACE_CHANGED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    ERROR = "ERROR"


class DecisionAction(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class EffectKind(str, Enum):
    READ = "read"
    WRITE = "write"
    COMMAND = "command"
    CONTROL = "control"


class TaskKind(str, Enum):
    UNDERSTAND = "understand"
    REPAIR = "repair"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def operation_digest(tool_name: str, arguments: Any) -> str:
    return hashlib.sha256(f"{tool_name}:{canonical_json(arguments)}".encode()).hexdigest()


@dataclass(slots=True)
class BudgetLimits:
    max_steps: int = 20
    max_tool_calls: int = 100
    command_timeout_seconds: float = 120.0
    max_output_bytes: int = 200_000

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "command_timeout_seconds": self.command_timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BudgetLimits:
        return cls(**raw)


@dataclass(slots=True)
class BudgetUsage:
    steps_used: int = 0
    tool_calls_used: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "steps_used": self.steps_used,
            "tool_calls_used": self.tool_calls_used,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BudgetUsage:
        return cls(**raw)


@dataclass(slots=True)
class HarnessConfig:
    workspace_root: Path
    state_dir: Path
    protected_paths: frozenset[str] = frozenset(
        {".git", ".env", ".harness-state", ".harness-runtime", "secrets", "credentials"}
    )
    budget: BudgetLimits = field(default_factory=BudgetLimits)
    repeated_call_limit: int = 3
    allowed_env_names: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "TMPDIR", "PYTHONPATH")

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_root": str(self.workspace_root),
            "state_dir": str(self.state_dir),
            "protected_paths": sorted(self.protected_paths),
            "budget": self.budget.to_dict(),
            "repeated_call_limit": self.repeated_call_limit,
            "allowed_env_names": list(self.allowed_env_names),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> HarnessConfig:
        return cls(
            workspace_root=Path(raw["workspace_root"]),
            state_dir=Path(raw["state_dir"]),
            protected_paths=frozenset(raw.get("protected_paths", [])),
            budget=BudgetLimits.from_dict(raw["budget"]),
            repeated_call_limit=int(raw.get("repeated_call_limit", 3)),
            allowed_env_names=tuple(raw.get("allowed_env_names", [])),
        )


@dataclass(slots=True)
class TaskContract:
    kind: TaskKind
    test_profiles: dict[str, tuple[str, ...]] = field(default_factory=dict)
    acceptance_profiles: tuple[str, ...] = ()
    required_evidence_paths: tuple[str, ...] = ()
    require_workspace_change: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "test_profiles": {key: list(value) for key, value in self.test_profiles.items()},
            "acceptance_profiles": list(self.acceptance_profiles),
            "required_evidence_paths": list(self.required_evidence_paths),
            "require_workspace_change": self.require_workspace_change,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TaskContract:
        return cls(
            kind=TaskKind(raw["kind"]),
            test_profiles={key: tuple(value) for key, value in raw.get("test_profiles", {}).items()},
            acceptance_profiles=tuple(raw.get("acceptance_profiles", [])),
            required_evidence_paths=tuple(raw.get("required_evidence_paths", [])),
            require_workspace_change=bool(raw.get("require_workspace_change", False)),
        )

    @classmethod
    def repair(
        cls,
        *profile_names: str,
        profiles: dict[str, tuple[str, ...]] | None = None,
    ) -> TaskContract:
        if profiles is None:
            profiles = {"unit": ("python", "-m", "pytest", "-q")}
        names = tuple(profile_names) or ("unit",)
        return cls(
            kind=TaskKind.REPAIR,
            test_profiles=profiles,
            acceptance_profiles=names,
            require_workspace_change=True,
        )

    @classmethod
    def understand(
        cls,
        *required_evidence_paths: str,
        profiles: dict[str, tuple[str, ...]] | None = None,
    ) -> TaskContract:
        return cls(
            kind=TaskKind.UNDERSTAND,
            test_profiles=profiles or {},
            required_evidence_paths=required_evidence_paths,
        )


@dataclass(slots=True)
class ApprovalRecord:
    operation_id: str
    digest: str
    tool_name: str
    arguments: Any
    workspace_revision: str
    status: Literal["pending", "approved", "rejected", "used"] = "pending"
    reason: str | None = None
    actor: str = "user"

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "digest": self.digest,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "workspace_revision": self.workspace_revision,
            "status": self.status,
            "reason": self.reason,
            "actor": self.actor,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ApprovalRecord:
        return cls(**raw)


@dataclass(slots=True)
class EffectRecord:
    digest: str
    tool_name: str
    arguments: Any
    tool_call_id: str
    status: Literal[
        "EXECUTING",
        "COMMITTED",
        "FAILED",
        "UNKNOWN",
        "INVALIDATED",
    ] = "EXECUTING"
    result: Any = None
    code: str | None = None
    workspace_revision_before: str | None = None
    workspace_revision_after: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "digest": self.digest,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "tool_call_id": self.tool_call_id,
            "status": self.status,
            "result": self.result,
            "code": self.code,
            "workspace_revision_before": self.workspace_revision_before,
            "workspace_revision_after": self.workspace_revision_after,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> EffectRecord:
        return cls(**raw)


@dataclass(slots=True)
class Evidence:
    evidence_id: str
    kind: str
    tool_call_id: str
    workspace_revision: str
    path: str | None = None
    content_hash: str | None = None
    summary: str | None = None
    artifact_id: str | None = None
    ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "kind": self.kind,
            "tool_call_id": self.tool_call_id,
            "workspace_revision": self.workspace_revision,
            "path": self.path,
            "content_hash": self.content_hash,
            "summary": self.summary,
            "artifact_id": self.artifact_id,
            "ok": self.ok,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Evidence:
        return cls(**raw)


@dataclass(slots=True)
class RunState:
    run_id: str
    task: str
    contract: TaskContract
    config: HarnessConfig
    created_at: str = ""
    updated_at: str = ""
    status: HarnessStatus = HarnessStatus.READY
    state_version: int = 0
    step: int = 0
    current_plan: str | None = None
    plan_history: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    budget_usage: BudgetUsage = field(default_factory=BudgetUsage)
    approvals: dict[str, ApprovalRecord] = field(default_factory=dict)
    effects: dict[str, EffectRecord] = field(default_factory=dict)
    pending_operation: dict[str, Any] | None = None
    workspace_revision: str = ""
    checkpoint_id: str | None = None
    stop_reason: StopReason | None = None
    final_answer: Any = None
    last_validation: dict[str, Any] | None = None
    last_call_key: str | None = None
    consecutive_call_count: int = 0
    memory: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "task": self.task,
            "contract": self.contract.to_dict(),
            "config": self.config.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status.value,
            "state_version": self.state_version,
            "step": self.step,
            "current_plan": self.current_plan,
            "plan_history": self.plan_history,
            "steps": self.steps,
            "evidence": [item.to_dict() for item in self.evidence],
            "budget_usage": self.budget_usage.to_dict(),
            "approvals": {key: value.to_dict() for key, value in self.approvals.items()},
            "effects": {key: value.to_dict() for key, value in self.effects.items()},
            "pending_operation": self.pending_operation,
            "workspace_revision": self.workspace_revision,
            "checkpoint_id": self.checkpoint_id,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
            "final_answer": self.final_answer,
            "last_validation": self.last_validation,
            "last_call_key": self.last_call_key,
            "consecutive_call_count": self.consecutive_call_count,
            "memory": self.memory,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RunState:
        return cls(
            run_id=raw["run_id"],
            task=raw["task"],
            contract=TaskContract.from_dict(raw["contract"]),
            config=HarnessConfig.from_dict(raw["config"]),
            created_at=raw.get("created_at", ""),
            updated_at=raw.get("updated_at", ""),
            status=HarnessStatus(raw["status"]),
            state_version=int(raw["state_version"]),
            step=int(raw.get("step", 0)),
            current_plan=raw.get("current_plan"),
            plan_history=list(raw.get("plan_history", [])),
            steps=list(raw.get("steps", [])),
            evidence=[Evidence.from_dict(item) for item in raw.get("evidence", [])],
            budget_usage=BudgetUsage.from_dict(raw.get("budget_usage", {})),
            approvals={
                key: ApprovalRecord.from_dict(value)
                for key, value in raw.get("approvals", {}).items()
            },
            effects={
                key: EffectRecord.from_dict(value)
                for key, value in raw.get("effects", {}).items()
            },
            pending_operation=raw.get("pending_operation"),
            workspace_revision=raw.get("workspace_revision", ""),
            checkpoint_id=raw.get("checkpoint_id"),
            stop_reason=StopReason(raw["stop_reason"]) if raw.get("stop_reason") else None,
            final_answer=raw.get("final_answer"),
            last_validation=raw.get("last_validation"),
            last_call_key=raw.get("last_call_key"),
            consecutive_call_count=int(raw.get("consecutive_call_count", 0)),
            memory=list(raw.get("memory", [])),
        )


@dataclass(slots=True)
class ToolResult:
    tool_call_id: str
    tool_name: str
    ok: bool
    action: DecisionAction
    code: str
    message: str
    content: Any = None
    retryable: bool = False
    effect_digest: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "ok": self.ok,
            "action": self.action.value,
            "code": self.code,
            "message": self.message,
            "content": self.content,
            "retryable": self.retryable,
            "effect_digest": self.effect_digest,
        }


@dataclass(slots=True)
class HarnessResult:
    status: HarnessStatus
    answer: Any | None
    run_id: str
    checkpoint_path: Path
    steps: tuple[dict[str, Any], ...]
    validation: dict[str, Any] | None = None
    stop_reason: StopReason | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "answer": self.answer,
            "run_id": self.run_id,
            "checkpoint_path": str(self.checkpoint_path),
            "steps": list(self.steps),
            "validation": self.validation,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
        }
