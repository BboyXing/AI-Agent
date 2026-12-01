from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any

from pydantic import ValidationError
from smolagents.memory import ToolCall

from .audit import AuditLog
from .checkpoint import CheckpointManager
from .sandbox import SandboxError, WorkspaceSandbox
from .state_store import StateStore, canonical_json, workspace_revision
from .tools import StrictArguments, ToolExecutionContext, ToolSpec
from .types import (
    ApprovalRecord,
    DecisionAction,
    EffectKind,
    EffectRecord,
    Evidence,
    HarnessStatus,
    RunState,
    StopReason,
    ToolResult,
    operation_digest,
)


class Gate:
    """The only model-facing tool dispatch boundary."""

    def __init__(
        self,
        *,
        store: StateStore,
        checkpoints: CheckpointManager,
        audit: AuditLog,
        sandbox: WorkspaceSandbox,
        specs: dict[str, ToolSpec],
        repeated_call_limit: int,
        cancel_event: Event | None = None,
    ):
        self.store = store
        self.checkpoints = checkpoints
        self.audit = audit
        self.sandbox = sandbox
        self.specs = specs
        self.repeated_call_limit = repeated_call_limit
        self.cancel_event = cancel_event

    def invoke(
        self,
        state: RunState,
        call: ToolCall,
        *,
        actor: str = "agent",
        resumed_approval: bool = False,
    ) -> ToolResult:
        spec = self.specs.get(call.name)
        digest = operation_digest(call.name, call.arguments)
        if spec is None:
            return self._reject(
                state,
                call,
                code="TOOL_NOT_FOUND",
                message=f"Unknown tool: {call.name}",
                rule="tool_registry",
                digest=digest,
                actor=actor,
            )

        pre_checks: list[dict[str, Any]] = [{"name": "tool_registry", "ok": True}]
        try:
            arguments = spec.arguments_model.model_validate(call.arguments or {})
        except ValidationError as error:
            details = [
                {"path": ".".join(map(str, item["loc"])), "message": item["msg"]}
                for item in error.errors(include_url=False)
            ]
            return self._reject(
                state,
                call,
                code="INVALID_ARGUMENT",
                message="Tool arguments failed validation",
                content=details,
                rule="argument_schema",
                digest=digest,
                actor=actor,
            )
        pre_checks.append({"name": "argument_schema", "ok": True})
        digest = operation_digest(call.name, arguments.model_dump(mode="json"))

        if resumed_approval:
            pre_checks.append(
                {
                    "name": "tool_budget",
                    "ok": True,
                    "used": state.budget_usage.tool_calls_used,
                    "limit": state.config.budget.max_tool_calls,
                    "charged": False,
                    "reason": "approval_resume",
                }
            )
        else:
            if state.budget_usage.tool_calls_used >= state.config.budget.max_tool_calls:
                return self._reject(
                    state,
                    call,
                    code="BUDGET_EXCEEDED",
                    message="Tool call budget exhausted",
                    rule="tool_budget",
                    digest=digest,
                    actor=actor,
                )
            state.budget_usage.tool_calls_used += 1
            pre_checks.append(
                {
                    "name": "tool_budget",
                    "ok": True,
                    "used": state.budget_usage.tool_calls_used,
                    "limit": state.config.budget.max_tool_calls,
                    "charged": True,
                }
            )

        current_revision = workspace_revision(state.config.workspace_root)
        if state.workspace_revision and current_revision != state.workspace_revision:
            state.status = HarnessStatus.RECONCILIATION_REQUIRED
            state.stop_reason = StopReason.WORKSPACE_CHANGED
            state.pending_operation = {
                "reason": "WORKSPACE_CHANGED",
                "expected_revision": state.workspace_revision,
                "current_revision": current_revision,
            }
            self._record(
                state,
                event="workspace.changed",
                tool_call_id=call.id,
                actor=actor,
                rule="workspace_revision",
                decision="deny",
                code="WORKSPACE_CHANGED",
                payload=state.pending_operation,
            )
            return ToolResult(
                call.id,
                call.name,
                False,
                DecisionAction.DENY,
                "WORKSPACE_CHANGED",
                "Workspace changed outside the harness; reconcile before continuing",
                state.pending_operation,
                effect_digest=digest,
            )
        pre_checks.append({"name": "workspace_revision", "ok": True})

        try:
            self._validate_sandbox(spec, arguments, state)
        except SandboxError as error:
            return self._reject(
                state,
                call,
                code=error.code,
                message=str(error),
                rule="sandbox",
                digest=digest,
                actor=actor,
            )
        pre_checks.append({"name": "sandbox_boundary", "ok": True})

        if spec.effect is EffectKind.WRITE:
            duplicate = state.effects.get(digest)
            if duplicate is not None and duplicate.status in {"COMMITTED", "EXECUTING", "UNKNOWN"}:
                return self._reject(
                    state,
                    call,
                    code="APPROVAL_REUSED",
                    message="This approved write has already been consumed",
                    content=duplicate.to_dict(),
                    rule="approval_one_time",
                    digest=digest,
                    actor=actor,
                )
        pre_checks.append({"name": "effect_ledger", "ok": True})

        if call.name != "final_answer" and not resumed_approval:
            repeat_decision = self._check_repeated_call(state, digest, call)
            if repeat_decision is not None:
                return repeat_decision
            pre_checks.append(
                {
                    "name": "repeat_detector",
                    "ok": True,
                    "count": state.consecutive_call_count,
                    "limit": self.repeated_call_limit,
                }
            )
        elif resumed_approval:
            pre_checks.append(
                {
                    "name": "repeat_detector",
                    "ok": True,
                    "skipped": True,
                    "reason": "approval_resume",
                }
            )

        if spec.effect is EffectKind.WRITE:
            approval = self._matching_approval(state, digest)
            if approval is None or approval.status == "pending":
                return self._request_approval(
                    state,
                    call,
                    spec,
                    arguments,
                    current_revision,
                    digest,
                    actor,
                    pre_checks,
                )
            if approval.status == "rejected":
                return self._finish_rejected_approval(state, call, digest, approval, actor)
            if approval.status != "approved":
                return self._reject(
                    state,
                    call,
                    code="APPROVAL_REUSED",
                    message="The one-time approval is no longer valid",
                    rule="approval_one_time",
                    digest=digest,
                    actor=actor,
                )
            if approval.workspace_revision != current_revision:
                approval.status = "rejected"
                approval.reason = "Workspace changed after approval"
                state.status = HarnessStatus.RECONCILIATION_REQUIRED
                state.pending_operation = {
                    "reason": "APPROVAL_REVISION_MISMATCH",
                    "operation_id": approval.operation_id,
                }
                self._record(
                    state,
                    event="approval.invalidated",
                    tool_call_id=call.id,
                    actor=actor,
                    rule="approval_revision",
                    decision="deny",
                    code="WORKSPACE_CHANGED",
                    payload=state.pending_operation,
                )
                return ToolResult(
                    call.id,
                    call.name,
                    False,
                    DecisionAction.DENY,
                    "WORKSPACE_CHANGED",
                    "Workspace changed after this approval",
                    state.pending_operation,
                    effect_digest=digest,
                )
            approval.status = "used"
            state.pending_operation = None
            state.status = HarnessStatus.RUNNING
            pre_checks.append(
                {
                    "name": "approval",
                    "ok": True,
                    "decision": "approved",
                    "operation_id": approval.operation_id,
                }
            )
        else:
            pre_checks.append({"name": "approval", "ok": True, "decision": "not_required"})

        effect = EffectRecord(
            digest=digest,
            tool_name=call.name,
            arguments=arguments.model_dump(mode="json"),
            tool_call_id=call.id,
            workspace_revision_before=current_revision,
        )
        state.effects[digest] = effect
        self._record(
            state,
            event="tool.executing",
            tool_call_id=call.id,
            actor=actor,
            rule=self._rule_for_effect(spec.effect),
            decision="allow",
            code="EXECUTING",
            payload={
                "tool_name": call.name,
                "arguments": effect.arguments,
                "pre_checks": pre_checks,
            },
        )

        started = time.monotonic()
        context = ToolExecutionContext(
            run_id=state.run_id,
            tool_call_id=call.id,
            workspace_revision=current_revision,
            contract_profiles=state.contract.test_profiles,
            cancel_event=self.cancel_event,
        )
        try:
            content = spec.handler(arguments, context)
        except SandboxError as error:
            effect.status = "FAILED"
            effect.code = error.code
            return self._execution_failure(
                state, call, digest, error.code, str(error), started, actor=actor
            )
        except Exception as error:
            effect.status = "FAILED"
            effect.code = "EXECUTION_ERROR"
            return self._execution_failure(
                state,
                call,
                digest,
                "EXECUTION_ERROR",
                f"{type(error).__name__}: {error}",
                started,
                actor=actor,
            )

        new_revision = workspace_revision(state.config.workspace_root)
        state.workspace_revision = new_revision
        effect.status = "COMMITTED"
        effect.code = "OK"
        effect.result = content
        effect.workspace_revision_after = new_revision
        self._capture_evidence(state, spec, arguments, call, content, new_revision)

        command_failed = (
            isinstance(content, dict)
            and content.get("returncode") is not None
            and int(content["returncode"]) != 0
        )
        code = "TEST_FAILED" if command_failed else "OK"
        if command_failed:
            effect.code = code
        self._record(
            state,
            event="tool.completed",
            tool_call_id=call.id,
            actor=actor,
            rule=self._rule_for_effect(spec.effect),
            decision="allow",
            code=code,
            duration_ms=round((time.monotonic() - started) * 1000),
            payload={
                "tool_name": call.name,
                "content": content,
                "post_checks": [
                    {"name": "handler", "ok": True},
                    {
                        "name": "effect_ledger_commit",
                        "ok": effect.status == "COMMITTED",
                        "status": effect.status,
                    },
                    {
                        "name": "workspace_revision_update",
                        "ok": bool(new_revision),
                        "revision": new_revision,
                    },
                    {"name": "evidence_capture", "ok": True},
                    {"name": "result_status", "ok": not command_failed, "code": code},
                ],
            },
        )
        return ToolResult(
            call.id,
            call.name,
            not command_failed,
            DecisionAction.ALLOW,
            code,
            "Command completed" if not command_failed else "Command exited with failure",
            content,
            effect_digest=digest,
        )

    def approve(self, state: RunState, operation_id: str, *, actor: str, reason: str | None) -> None:
        record = state.approvals.get(operation_id)
        pending_operation_id = (
            state.pending_operation.get("operation_id")
            if state.pending_operation
            else None
        )
        if (
            record is None
            or record.status != "pending"
            or pending_operation_id != operation_id
        ):
            raise KeyError(operation_id)
        record.status = "approved"
        record.reason = reason
        record.actor = actor
        tool_call_id = state.pending_operation.get("tool_call_id")
        self._record(
            state,
            event="approval.approved",
            tool_call_id=tool_call_id,
            actor=actor,
            rule="user_approval",
            decision="allow",
            code="APPROVED",
            payload={"operation_id": operation_id, "digest": record.digest},
        )

    def reject(self, state: RunState, operation_id: str, *, actor: str, reason: str) -> None:
        record = state.approvals.get(operation_id)
        pending_operation_id = (
            state.pending_operation.get("operation_id")
            if state.pending_operation
            else None
        )
        if (
            record is None
            or record.status != "pending"
            or pending_operation_id != operation_id
        ):
            raise KeyError(operation_id)
        record.status = "rejected"
        record.reason = reason
        record.actor = actor
        tool_call_id = state.pending_operation.get("tool_call_id")
        self._record(
            state,
            event="approval.rejected",
            tool_call_id=tool_call_id,
            actor=actor,
            rule="user_approval",
            decision="deny",
            code="APPROVAL_REJECTED",
            payload={"operation_id": operation_id, "reason": reason},
        )

    def _validate_sandbox(
        self, spec: ToolSpec, arguments: StrictArguments, state: RunState
    ) -> None:
        for field in spec.path_fields:
            value = getattr(arguments, field, None)
            if value is not None:
                self.sandbox.resolve_path(str(value))
        if spec.command_profile_field:
            profile = str(getattr(arguments, spec.command_profile_field))
            if profile not in state.contract.test_profiles:
                raise SandboxError(
                    "COMMAND_NOT_ALLOWED", f"Command profile is not configured: {profile}"
                )

    def _check_repeated_call(
        self, state: RunState, digest: str, call: ToolCall
    ) -> ToolResult | None:
        if state.last_call_key == digest:
            state.consecutive_call_count += 1
        else:
            state.last_call_key = digest
            state.consecutive_call_count = 1
        if state.consecutive_call_count >= self.repeated_call_limit:
            return self._reject(
                state,
                call,
                code="REPEATED_ACTION",
                message="The same tool and arguments were repeated too many times",
                rule="repeat_detector",
                digest=digest,
                actor="agent",
                save=True,
            )
        return None

    def _matching_approval(self, state: RunState, digest: str) -> ApprovalRecord | None:
        for record in state.approvals.values():
            normalized_digest = operation_digest(record.tool_name, record.arguments)
            if record.digest == digest or normalized_digest == digest:
                return record
        return None

    def _request_approval(
        self,
        state: RunState,
        call: ToolCall,
        spec: ToolSpec,
        arguments: StrictArguments,
        revision: str,
        digest: str,
        actor: str,
        pre_checks: list[dict[str, Any]],
    ) -> ToolResult:
        operation_id = f"op_{digest[:16]}"
        record = ApprovalRecord(
            operation_id=operation_id,
            digest=digest,
            tool_name=call.name,
            arguments=arguments.model_dump(mode="json"),
            workspace_revision=revision,
        )
        state.approvals[operation_id] = record
        state.pending_operation = {
            "operation_id": operation_id,
            "tool_call_id": call.id,
            "tool_name": call.name,
            "arguments": record.arguments,
            "digest": digest,
            "workspace_revision": revision,
        }
        state.status = HarnessStatus.WAITING_APPROVAL
        self._record(
            state,
            event="approval.required",
            tool_call_id=call.id,
            actor=actor,
            rule="write_approval",
            decision="confirm",
            code="APPROVAL_REQUIRED",
            payload={
                **state.pending_operation,
                "pre_checks": [
                    *pre_checks,
                    {
                        "name": "approval",
                        "ok": False,
                        "decision": "pending",
                        "operation_id": operation_id,
                    },
                ],
            },
        )
        return ToolResult(
            call.id,
            call.name,
            False,
            DecisionAction.CONFIRM,
            "APPROVAL_REQUIRED",
            "This write requires one-time approval",
            state.pending_operation,
            effect_digest=digest,
        )

    def _finish_rejected_approval(
        self,
        state: RunState,
        call: ToolCall,
        digest: str,
        record: ApprovalRecord,
        actor: str,
    ) -> ToolResult:
        state.pending_operation = None
        state.status = HarnessStatus.RUNNING
        return self._reject(
            state,
            call,
            code="APPROVAL_REJECTED",
            message=record.reason or "The write was rejected",
            rule="write_approval",
            digest=digest,
            actor=actor,
        )

    def _capture_evidence(
        self,
        state: RunState,
        spec: ToolSpec,
        arguments: StrictArguments,
        call: ToolCall,
        content: Any,
        revision: str,
    ) -> None:
        if spec.effect is EffectKind.CONTROL:
            return
        path = None
        content_hash = None
        if spec.path_fields:
            raw_path = getattr(arguments, spec.path_fields[0], None)
            if raw_path is not None:
                path = str(raw_path)
                resolved = self.sandbox.resolve_path(path)
                if resolved.is_file():
                    content_hash = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if isinstance(content, dict):
            content_hash = content_hash or content.get("content_hash") or content.get("new_hash")
        evidence_id = f"ev_{len(state.evidence) + 1:06d}"
        artifact_id = None
        if isinstance(content, dict) and (
            content.get("stdout") is not None or content.get("stderr") is not None
        ):
            artifact_id = f"{evidence_id}_command"
            text = f"$ {' '.join(content.get('argv', []))}\nSTDOUT:\n{content.get('stdout', '')}\nSTDERR:\n{content.get('stderr', '')}"
            self.store.write_artifact(state.run_id, artifact_id, text, ".log")
        state.evidence.append(
            Evidence(
                evidence_id=evidence_id,
                kind=spec.effect.value,
                tool_call_id=call.id,
                workspace_revision=revision,
                path=path,
                content_hash=content_hash,
                summary=spec.name,
                artifact_id=artifact_id,
                ok=not (
                    isinstance(content, dict)
                    and content.get("returncode") is not None
                    and int(content["returncode"]) != 0
                ),
            )
        )

    def _execution_failure(
        self,
        state: RunState,
        call: ToolCall,
        digest: str,
        code: str,
        message: str,
        started: float,
        *,
        actor: str,
    ) -> ToolResult:
        self._record(
            state,
            event="tool.failed",
            tool_call_id=call.id,
            actor=actor,
            rule="tool_execution",
            decision="deny",
            code=code,
            duration_ms=round((time.monotonic() - started) * 1000),
            payload={"tool_name": call.name, "message": message},
        )
        return ToolResult(
            call.id,
            call.name,
            False,
            DecisionAction.DENY,
            code,
            message,
            effect_digest=digest,
        )

    def _reject(
        self,
        state: RunState,
        call: ToolCall,
        *,
        code: str,
        message: str,
        rule: str,
        digest: str,
        actor: str,
        content: Any = None,
        save: bool = True,
    ) -> ToolResult:
        if save:
            self._record(
                state,
                event="gate.rejected",
                tool_call_id=call.id,
                actor=actor,
                rule=rule,
                decision="deny",
                code=code,
                payload={"tool_name": call.name, "message": message},
            )
        return ToolResult(
            call.id,
            call.name,
            False,
            DecisionAction.DENY,
            code,
            message,
            content,
            effect_digest=digest,
        )

    def _record(
        self,
        state: RunState,
        *,
        event: str,
        tool_call_id: str | None,
        actor: str,
        rule: str | None,
        decision: str | None,
        code: str | None,
        payload: dict[str, Any] | None = None,
        duration_ms: int | None = None,
    ) -> None:
        self.store.save(state)
        self.checkpoints.save(state)
        self.audit.append(
            run_id=state.run_id,
            event=event,
            state_version=state.state_version,
            tool_call_id=tool_call_id,
            actor=actor,
            rule=rule,
            decision=decision,
            code=code,
            workspace_revision=state.workspace_revision or None,
            duration_ms=duration_ms,
            payload=payload or {},
        )

    @staticmethod
    def _rule_for_effect(effect: EffectKind) -> str:
        return {
            EffectKind.READ: "workspace_read",
            EffectKind.WRITE: "workspace_write",
            EffectKind.COMMAND: "configured_test_profile",
            EffectKind.CONTROL: "final_answer",
        }[effect]
