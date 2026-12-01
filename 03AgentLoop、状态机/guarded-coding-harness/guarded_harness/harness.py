from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from smolagents.memory import ActionStep, TaskStep, ToolCall
from smolagents.models import MessageRole
from smolagents.monitoring import Timing

from .agent import GuardedToolCallingAgent
from .audit import AuditLog
from .checkpoint import CheckpointManager
from .completion import CompletionChecker
from .gate import Gate
from .sandbox import WorkspaceSandbox
from .state_store import StateStore, workspace_revision
from .tools import CodingToolset, ToolSpec
from .types import (
    HarnessConfig,
    HarnessResult,
    HarnessStatus,
    RunState,
    StopReason,
    TaskContract,
    ToolResult,
)


class GuardedHarness:
    def __init__(
        self,
        model,
        config: HarnessConfig,
        *,
        additional_specs: tuple[ToolSpec, ...] = (),
        cancel_event: threading.Event | None = None,
    ):
        self.model = model
        self.config = config
        self.config.workspace_root.mkdir(parents=True, exist_ok=True)
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        self.store = StateStore(config.state_dir)
        self.checkpoints = CheckpointManager(self.store)
        self.sandbox = WorkspaceSandbox(
            config.workspace_root,
            config.protected_paths,
            timeout_seconds=config.budget.command_timeout_seconds,
            max_output_bytes=config.budget.max_output_bytes,
            allowed_env_names=config.allowed_env_names,
        )
        self.coding = CodingToolset(self.sandbox)
        specs = dict(self.coding.specs)
        for spec in additional_specs:
            specs[spec.name] = spec
        self.specs = specs
        self.cancel_event = cancel_event or threading.Event()
        self._agent: GuardedToolCallingAgent | None = None
        self._state: RunState | None = None

    def run(
        self,
        task: str,
        contract: TaskContract,
        run_id: str | None = None,
    ) -> HarnessResult:
        actual_run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        if self.store.state_path(actual_run_id).exists():
            raise FileExistsError(actual_run_id)
        state = RunState(
            run_id=actual_run_id,
            task=task,
            contract=contract,
            config=self.config,
        )
        state.current_plan = (
            "1. Inspect relevant code and tests.\n"
            "2. Propose the smallest safe workspace change.\n"
            "3. Execute the configured acceptance checks.\n"
            "4. Submit only after current-revision validation."
            if contract.kind.value == "repair"
            else "1. Collect the required repository evidence.\n"
            "2. Answer using only the inspected files.\n"
            "3. Submit the evidence-backed result."
        )
        state.plan_history.append(state.current_plan)
        state.status = HarnessStatus.RUNNING
        state.workspace_revision = workspace_revision(self.config.workspace_root)
        self.store.save(state)
        self.checkpoints.save(state)
        self.audit = AuditLog(self.store.run_dir(actual_run_id) / "audit.jsonl")
        self.audit.append(
            run_id=actual_run_id,
            event="run.started",
            state_version=state.state_version,
            actor="user",
            rule="run_lifecycle",
            decision="allow",
            code="STARTED",
            workspace_revision=state.workspace_revision,
            payload={"task": task, "contract": contract.to_dict()},
        )
        return self._execute(state)

    def resume(self, run_id: str) -> HarnessResult:
        state, recovery = self.store.load_recoverable(run_id)
        self.audit = AuditLog(self.store.run_dir(run_id) / "audit.jsonl")
        audit_verification = self.audit.verify_details()
        if not audit_verification.valid:
            raise RuntimeError(
                "AUDIT_CORRUPT: "
                + (audit_verification.error or "audit verification failed")
            )
        if recovery["source"] == "checkpoint":
            self._persist_state_event(
                state,
                "state.recovered_from_checkpoint",
                "allow",
                "RECOVERED",
                payload=recovery,
            )
        if state.status in {
            HarnessStatus.COMPLETED,
            HarnessStatus.FAILED,
            HarnessStatus.STOPPED,
        }:
            return self._result(state)

        unresolved = [
            effect
            for effect in state.effects.values()
            if effect.status == "EXECUTING"
        ]
        if unresolved:
            for effect in unresolved:
                effect.status = "UNKNOWN"
            state.status = HarnessStatus.RECONCILIATION_REQUIRED
            state.stop_reason = StopReason.UNKNOWN_RESULT
            state.pending_operation = {
                "reason": "UNKNOWN_RESULT",
                "effects": [effect.to_dict() for effect in unresolved],
            }
            self._persist_state_event(state, "run.unknown_result", "deny", "UNKNOWN_RESULT")
            return self._result(state)

        current_revision = workspace_revision(self.config.workspace_root)
        if state.workspace_revision and current_revision != state.workspace_revision:
            state.status = HarnessStatus.RECONCILIATION_REQUIRED
            state.stop_reason = StopReason.WORKSPACE_CHANGED
            state.pending_operation = {
                "reason": "WORKSPACE_CHANGED",
                "expected_revision": state.workspace_revision,
                "current_revision": current_revision,
            }
            self._persist_state_event(state, "run.workspace_changed", "deny", "WORKSPACE_CHANGED")
            return self._result(state)

        if state.status is HarnessStatus.WAITING_APPROVAL:
            pending = state.pending_operation or {}
            approval = state.approvals.get(str(pending.get("operation_id")))
            if approval is None or approval.status == "pending":
                return self._result(state)
            replay_result = self._replay_approved_call(state, pending)
            if state.status is not HarnessStatus.RUNNING:
                return self._result(state)
            self._persist_state_event(
                state,
                "approval.replayed",
                "allow" if replay_result.ok else "deny",
                "APPROVAL_REPLAYED",
                payload={
                    "operation_id": pending["operation_id"],
                    "tool_call_id": pending["tool_call_id"],
                    "tool_name": pending["tool_name"],
                    "digest": pending["digest"],
                    "result": replay_result.to_dict(),
                },
            )
        elif state.status is HarnessStatus.INTERRUPTED:
            state.status = HarnessStatus.RUNNING
            state.stop_reason = None
            self.cancel_event.clear()

        self._persist_state_event(state, "run.resumed", "allow", "RESUMED")
        return self._execute(state)

    def _replay_approved_call(
        self,
        state: RunState,
        pending: dict[str, Any],
    ) -> ToolResult:
        call = ToolCall(
            name=pending["tool_name"],
            arguments=pending["arguments"],
            id=pending["tool_call_id"],
        )
        state.status = HarnessStatus.RUNNING
        state.stop_reason = None
        result = self._gate(state).invoke(
            state,
            call,
            actor="agent",
            resumed_approval=True,
        )
        self._record_approval_replay(state, call.id, result)
        return result

    def _record_approval_replay(
        self,
        state: RunState,
        tool_call_id: str,
        result: ToolResult,
    ) -> None:
        observation = json.dumps(
            result.to_dict(),
            ensure_ascii=False,
            default=str,
        )
        for steps in (state.steps, state.memory):
            for item in reversed(steps):
                if any(
                    call.get("id") == tool_call_id
                    for call in item.get("tool_calls", [])
                ):
                    item["observations"] = observation
                    item["status"] = state.status.value
                    item["approval_replay"] = {
                        "tool_call_id": tool_call_id,
                        "result": result.to_dict(),
                    }
                    break

    def cancel(self, run_id: str) -> None:
        self.cancel_event.set()
        state = self.store.load(run_id)
        self.audit = AuditLog(self.store.run_dir(run_id) / "audit.jsonl")
        if (
            state.status is HarnessStatus.INTERRUPTED
            and state.stop_reason is StopReason.USER_CANCELLED
        ):
            return
        state.status = HarnessStatus.INTERRUPTED
        state.stop_reason = StopReason.USER_CANCELLED
        self._persist_state_event(state, "run.interrupted", "deny", "USER_CANCELLED", actor="user")

    def approve(self, operation_id: str, reason: str | None = None, *, run_id: str) -> None:
        state = self.store.load(run_id)
        self.audit = AuditLog(self.store.run_dir(run_id) / "audit.jsonl")
        self._gate(state).approve(state, operation_id, actor="user", reason=reason)

    def reject(self, operation_id: str, reason: str, *, run_id: str) -> None:
        state = self.store.load(run_id)
        self.audit = AuditLog(self.store.run_dir(run_id) / "audit.jsonl")
        self._gate(state).reject(state, operation_id, actor="user", reason=reason)

    def reconcile(
        self,
        run_id: str,
        resolution: Literal["accept_current_workspace", "abort"],
        reason: str,
    ) -> HarnessResult:
        state = self.store.load(run_id)
        self.audit = AuditLog(self.store.run_dir(run_id) / "audit.jsonl")
        if resolution == "abort":
            state.status = HarnessStatus.FAILED
            state.stop_reason = StopReason.ERROR
            state.pending_operation = None
            self._persist_state_event(
                state, "run.reconciled", "deny", "ABORTED", actor="user",
                payload={"reason": reason},
            )
        else:
            for record in state.approvals.values():
                if record.status in {"pending", "approved"}:
                    record.status = "rejected"
                    record.reason = "Invalidated by workspace reconciliation"
            for effect in state.effects.values():
                effect.status = "INVALIDATED"
                effect.code = "WORKSPACE_RECONCILED"
            state.evidence = []
            state.memory = []
            state.last_call_key = None
            state.consecutive_call_count = 0
            state.last_validation = None
            state.final_answer = None
            state.workspace_revision = workspace_revision(self.config.workspace_root)
            state.status = HarnessStatus.RUNNING
            state.stop_reason = None
            state.pending_operation = None
            self._persist_state_event(
                state, "run.reconciled", "allow", "ACCEPTED", actor="user",
                payload={
                    "reason": reason,
                    "workspace_revision": state.workspace_revision,
                    "invalidated_effects": len(state.effects),
                    "model_memory_reset": True,
                },
            )
        return self._result(state)

    def _execute(self, state: RunState) -> HarnessResult:
        self._state = state
        self.audit = AuditLog(self.store.run_dir(state.run_id) / "audit.jsonl")
        agent = self._build_agent(state)
        while state.status is HarnessStatus.RUNNING:
            if self.cancel_event.is_set():
                state.status = HarnessStatus.INTERRUPTED
                state.stop_reason = StopReason.USER_CANCELLED
                self._persist_state_event(state, "run.interrupted", "deny", "USER_CANCELLED")
                break
            if state.budget_usage.steps_used >= state.config.budget.max_steps:
                state.status = HarnessStatus.STOPPED
                state.stop_reason = StopReason.MAX_STEPS
                self._persist_state_event(state, "run.stopped", "deny", "MAX_STEPS")
                break

            state.step += 1
            state.budget_usage.steps_used += 1
            action_step = ActionStep(
                step_number=state.step,
                timing=Timing(start_time=__import__("time").time()),
            )
            try:
                output = agent.step(action_step)
            except BaseException as error:
                action_step.error = error
                action_step.timing.end_time = __import__("time").time()
                self._append_step(state, action_step, None)
                state.status = HarnessStatus.FAILED
                state.stop_reason = StopReason.ERROR
                self._persist_state_event(
                    state,
                    "run.failed",
                    "deny",
                    "ERROR",
                    payload={"error": f"{type(error).__name__}: {error}"},
                )
                break
            finally:
                # smolagents' own run() appends the executed step to memory so the next
                # model call sees previous tool calls and observations.
                agent.memory.steps.append(action_step)

            action_step.timing.end_time = __import__("time").time()
            final_answer = output.output if getattr(output, "is_final_answer", False) else None
            self._append_step(state, action_step, final_answer)
            state.steps[-1]["status"] = state.status.value
            self.store.save(state)
            self.checkpoints.save(state)

            if state.status in {
                HarnessStatus.WAITING_APPROVAL,
                HarnessStatus.RECONCILIATION_REQUIRED,
                HarnessStatus.INTERRUPTED,
            }:
                break

            if final_answer is not None:
                state.status = HarnessStatus.VALIDATING
                validation = self._completion(state).validate(state, final_answer)
                if validation["ok"]:
                    state.status = HarnessStatus.COMPLETED
                    state.stop_reason = StopReason.COMPLETED
                    state.final_answer = final_answer
                    self._persist_state_event(
                        state,
                        "run.completed",
                        "allow",
                        "COMPLETED",
                        payload={"answer": final_answer, "validation": validation},
                    )
                else:
                    state.status = HarnessStatus.RUNNING
                    state.stop_reason = None
                    action_step.observations = (
                        (action_step.observations or "")
                        + "\nCompletion validation failed:\n"
                        + json.dumps(validation, ensure_ascii=False, default=str)
                    )
                    state.steps[-1]["observations"] = action_step.observations
                    self._persist_state_event(
                        state,
                        "validation.rejected",
                        "deny",
                        "VALIDATION_FAILED",
                        payload=validation,
                    )

            if state.budget_usage.tool_calls_used >= state.config.budget.max_tool_calls:
                state.status = HarnessStatus.STOPPED
                state.stop_reason = StopReason.BUDGET_EXHAUSTED
                self._persist_state_event(state, "run.stopped", "deny", "BUDGET_EXHAUSTED")
                break

        return self._result(state)

    def _build_agent(self, state: RunState) -> GuardedToolCallingAgent:
        gate = self._gate(state)
        agent = GuardedToolCallingAgent(
            model=self.model,
            specs=self.specs,
            gate=gate,
            state=state,
            max_steps=state.config.budget.max_steps,
            verbosity_level=0,
        )
        agent.memory.reset()
        agent.memory.steps.append(TaskStep(task=state.task))
        for raw in state.memory:
            calls = [
                ToolCall(name=item["name"], arguments=item["arguments"], id=item["id"])
                for item in raw.get("tool_calls", [])
            ]
            agent.memory.steps.append(
                ActionStep(
                    step_number=int(raw["step"]),
                    timing=Timing(start_time=0.0, end_time=0.0),
                    model_output=raw.get("model_output"),
                    tool_calls=calls or None,
                    observations=raw.get("observations"),
                    action_output=raw.get("action_output"),
                    is_final_answer=bool(raw.get("is_final_answer", False)),
                )
            )
        self._agent = agent
        return agent

    def _gate(self, state: RunState) -> Gate:
        return Gate(
            store=self.store,
            checkpoints=self.checkpoints,
            audit=self.audit,
            sandbox=self.sandbox,
            specs=self.specs,
            repeated_call_limit=state.config.repeated_call_limit,
            cancel_event=self.cancel_event,
        )

    def _completion(self, state: RunState) -> CompletionChecker:
        return CompletionChecker(
            sandbox=self.sandbox,
            store=self.store,
            checkpoints=self.checkpoints,
            audit=self.audit,
        )

    def _append_step(self, state: RunState, step: ActionStep, final_answer: Any) -> None:
        tool_calls = [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in (step.tool_calls or [])
        ]
        serialized = {
            "step": step.step_number,
            "model_output": step.model_output,
            "tool_calls": tool_calls,
            "observations": step.observations,
            "action_output": final_answer,
            "is_final_answer": bool(step.is_final_answer),
            "error": step.error.dict() if step.error else None,
            "status": state.status.value,
        }
        state.steps.append(serialized)
        state.memory.append(serialized)

    def _persist_state_event(
        self,
        state: RunState,
        event: str,
        decision: str,
        code: str,
        *,
        actor: str = "harness",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.store.save(state)
        self.checkpoints.save(state)
        self.audit.append(
            run_id=state.run_id,
            event=event,
            state_version=state.state_version,
            actor=actor,
            rule="run_lifecycle",
            decision=decision,
            code=code,
            workspace_revision=state.workspace_revision,
            payload=payload or {},
        )

    def _result(self, state: RunState) -> HarnessResult:
        checkpoint_path = (
            self.store.run_dir(state.run_id)
            / "checkpoints"
            / f"{state.checkpoint_id or '000001'}.json"
        )
        return HarnessResult(
            status=state.status,
            answer=state.final_answer,
            run_id=state.run_id,
            checkpoint_path=checkpoint_path,
            steps=tuple(state.steps),
            validation=state.last_validation,
            stop_reason=state.stop_reason,
        )
