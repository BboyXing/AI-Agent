from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ContractPayload(BaseModel):
    kind: Literal["understand", "repair"]
    test_profiles: dict[str, list[str]] = Field(default_factory=dict)
    acceptance_profiles: list[str] = Field(default_factory=list)
    required_evidence_paths: list[str] = Field(default_factory=list)
    require_workspace_change: bool = False


class RunCreate(BaseModel):
    task: str = Field(min_length=1)
    contract: ContractPayload


class RunCommand(BaseModel):
    action: Literal["approve", "reject", "cancel", "resume", "reconcile"]
    expected_state_version: int = Field(ge=0)
    operation_id: str | None = None
    reason: str | None = Field(default=None, max_length=2000)
    resolution: Literal["accept_current_workspace", "abort"] | None = None


class CommandAccepted(BaseModel):
    command_id: str
    run_id: str
    status: str = "accepted"


class RunSummary(BaseModel):
    run_id: str
    task: str
    status: str
    state_version: int
    stop_reason: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class AuditItem(BaseModel):
    seq: int
    event: str
    timestamp: str
    state_version: int
    tool_call_id: str | None = None
    actor: str
    rule: str | None = None
    decision: str | None = None
    code: str | None = None
    workspace_revision: str | None = None
    duration_ms: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    previous_hash: str
    event_hash: str


class CommandRecord(BaseModel):
    command_id: str
    action: str
    expected_state_version: int
    operation_id: str | None = None
    reason: str | None = None
    resolution: str | None = None
    actor: str = "user"
