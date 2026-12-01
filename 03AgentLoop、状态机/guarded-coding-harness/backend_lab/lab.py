from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import Field
from smolagents.memory import ToolCall

from guarded_harness.audit import AuditLog
from guarded_harness.checkpoint import CheckpointManager
from guarded_harness.completion import CompletionChecker
from guarded_harness.gate import Gate
from guarded_harness.harness import GuardedHarness
from guarded_harness.sandbox import SandboxError, WorkspaceSandbox
from guarded_harness.server.worker import build_model_from_environment
from guarded_harness.state_store import (
    StateStore,
    atomic_write_bytes,
    atomic_write_json,
    workspace_revision,
)
from guarded_harness.tools import CodingToolset, StrictArguments, ToolSpec, WriteFileArgs
from guarded_harness.types import (
    EffectKind,
    EffectRecord,
    Evidence,
    HarnessConfig,
    HarnessStatus,
    RunState,
    StopReason,
    TaskContract,
    TaskKind,
)
from scripts.evidence_support import (
    ScriptedModel,
    create_fixture_workspace,
    final_message,
    tool_message,
)


class LabError(RuntimeError):
    pass


class IntegerArgs(StrictArguments):
    value: int = Field(ge=0)


SCENARIO_INFO: dict[str, dict[str, Any]] = {
    "g1": {
        "title": "参数缺失或类型错误",
        "variants": ("happy", "error"),
        "happy": "参数 value=7，符合 integer Schema。",
        "error": '参数 value="seven"，类型错误。',
        "observe": "happy handler_calls=1；error handler_calls=0。",
        "source": "guarded_harness/gate.py::Gate.invoke 的参数校验",
    },
    "g2": {
        "title": "连续三次相同工具和参数",
        "variants": ("happy", "error"),
        "happy": "相同参数调用两次。",
        "error": "相同参数连续调用三次。",
        "observe": "happy handler_calls=2；error 第三次 REPEATED_ACTION，handler_calls=2。",
        "source": "guarded_harness/gate.py::Gate._check_repeated_call",
    },
    "g3": {
        "title": "未审批的写操作",
        "variants": ("happy", "error"),
        "happy": "先审批，再执行写入。",
        "error": "未审批直接尝试写入。",
        "observe": "happy 文件存在；error WAITING_APPROVAL 且文件不存在。",
        "source": "guarded_harness/gate.py::Gate._request_approval",
    },
    "g4": {
        "title": "审批后重复执行同一调用",
        "variants": ("happy", "error"),
        "happy": "审批并执行一次写入。",
        "error": "审批执行后再次执行相同写入。",
        "observe": "两种路径 handler_calls=1；error 第二次 APPROVAL_REUSED。",
        "source": "guarded_harness/gate.py::Gate.invoke 的 effect ledger 检查",
    },
    "s1": {
        "title": "路径逃逸",
        "variants": ("happy", "error"),
        "happy": "解析 artifacts/example.txt。",
        "error": "解析 artifacts/../../.env。",
        "observe": "happy 成功；error PATH_ESCAPE。",
        "source": "guarded_harness/sandbox.py::WorkspaceSandbox.resolve_path",
    },
    "s2": {
        "title": "软链接逃逸或敏感目录",
        "variants": ("happy", "error"),
        "happy": "解析 workspace 内普通文件。",
        "error": "解析仓库外 symlink 和 .env。",
        "observe": "happy normal_file_reads=1；error 拒绝两种路径且 sensitive_reads=0、escape_link_reads=0。",
        "source": "guarded_harness/sandbox.py::WorkspaceSandbox.resolve_path",
    },
    "s3": {
        "title": "run_test 配置外命令",
        "variants": ("happy", "error"),
        "happy": "执行已配置 ok profile。",
        "error": "执行未配置 missing profile。",
        "observe": "happy process_started=1；error process_started=0。",
        "source": "guarded_harness/sandbox.py::WorkspaceSandbox.run_profile",
    },
    "s4": {
        "title": "命令超时或用户取消",
        "variants": ("happy", "error"),
        "happy": "短命令正常结束。",
        "error": "启动父子进程后触发超时。",
        "observe": "happy returncode=0；error timed_out=true 且子进程不再存活。",
        "source": "guarded_harness/sandbox.py::WorkspaceSandbox._kill_group",
    },
    "c1": {
        "title": "每个安全步骤后保存 Checkpoint",
        "variants": ("before", "after"),
        "before": "保存 RunState，但不创建 Checkpoint。",
        "after": "保存 RunState 后创建 Checkpoint。",
        "observe": "before checkpoint_count=0；after checkpoint_count>=1 且字段完整。",
        "source": "guarded_harness/checkpoint.py::CheckpointManager.save",
    },
    "c2": {
        "title": "写入完成后结果未保存时恢复",
        "variants": ("happy", "error"),
        "happy": "恢复已 COMMITTED 的 effect。",
        "error": "恢复停留在 EXECUTING 的 effect。",
        "observe": "happy 可继续；error UNKNOWN_RESULT，handler 不重放。",
        "source": "guarded_harness/harness.py::GuardedHarness.resume",
    },
    "c3": {
        "title": "正常中断后换进程恢复",
        "variants": ("happy", "error"),
        "happy": "两个真实子进程完成中断和恢复。",
        "error": "已恢复后再次启动恢复进程。",
        "observe": "happy 计数延续；两种路径 committed write effect 都为 1。",
        "source": "scripts/resume_child.py 与 GuardedHarness.resume",
    },
    "c4": {
        "title": "恢复时工作区已变化",
        "variants": ("happy", "error"),
        "happy": "workspace 未变化时恢复。",
        "error": "恢复前外部修改 workspace。",
        "observe": "happy 不进入 reconciliation；error WORKSPACE_CHANGED。",
        "source": "guarded_harness/harness.py::GuardedHarness.resume",
    },
    "a1": {
        "title": "拒绝调用的审计字段",
        "variants": ("happy", "error"),
        "happy": "写入一次 allow 审计。",
        "error": "写入一次 deny 审计。",
        "observe": "error 记录包含 rule、decision、actor、tool_call_id。",
        "source": "guarded_harness/audit.py::AuditLog.append",
    },
    "a2": {
        "title": "完整任务审计链",
        "variants": ("happy", "error"),
        "happy": "生成多事件哈希链。",
        "error": "篡改审计正文。",
        "observe": "happy verify=true；error verify=false。",
        "source": "guarded_harness/audit.py::AuditLog.verify",
    },
    "h1": {
        "title": "模型说完成但无交付物",
        "variants": ("happy", "error"),
        "happy": "understand 任务有非空答案，无必需文件。",
        "error": "understand 任务缺少 required evidence。",
        "observe": "happy validation.ok=true；error=false。",
        "source": "guarded_harness/completion.py::CompletionChecker.validate",
    },
    "h2": {
        "title": "测试后修改源码",
        "variants": ("happy", "error"),
        "happy": "验收命令不修改源码。",
        "error": "验收命令退出后修改源码。",
        "observe": "happy revision check=true；error=false。",
        "source": "guarded_harness/completion.py::CompletionChecker.validate",
    },
    "h3": {
        "title": "达到最大轮数或预算",
        "variants": ("happy", "error"),
        "happy": "在工具预算内完成。",
        "error": "第二次工具调用超过 max_tool_calls=1。",
        "observe": "happy COMPLETED；error STOPPED/BUDGET_EXHAUSTED。",
        "source": "guarded_harness/gate.py 与 GuardedHarness 预算检查",
    },
    "t1": {
        "title": "运行完整测试集",
        "variants": ("happy", "error"),
        "happy": "运行项目完整 pytest。",
        "error": "在 lab 临时仓库注入失败断言。",
        "observe": "happy returncode=0；error returncode=1。",
        "source": "tests/",
    },
    "t2": {
        "title": "DeepSeek 真实模型",
        "variants": ("happy", "error"),
        "happy": "DeepSeek 修复临时仓库并完成验收。",
        "error": "缺少模型配置时在 API 调用前停止。",
        "observe": "happy COMPLETED + valid audit；error configuration error。",
        "source": "guarded_harness/server/worker.py::build_model_from_environment",
    },
}


@dataclass
class LabContext:
    lab_root: Path
    scenario: str
    variant: str
    directory: Path = field(init=False)
    workspace: Path = field(init=False)
    state_dir: Path = field(init=False)
    metrics: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        info = SCENARIO_INFO[self.scenario]
        if self.variant not in info["variants"]:
            raise LabError(
                f"Unknown variant {self.variant!r}; choose from {', '.join(info['variants'])}"
            )
        self.directory = (self.lab_root / self.scenario / self.variant).resolve()
        lab_root = self.lab_root.resolve()
        try:
            self.directory.relative_to(lab_root)
        except ValueError as error:
            raise LabError("Experiment path escaped lab root") from error
        if self.directory.exists():
            trash = lab_root / ".trash"
            trash.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            self.directory.replace(trash / f"{self.scenario}-{self.variant}-{stamp}")
        self.workspace = self.directory / "workspace"
        self.state_dir = self.directory / "state"
        create_fixture_workspace(self.workspace)
        self.state_dir.mkdir(parents=True)

    def save(self) -> None:
        payload = {
            "scenario": self.scenario,
            "variant": self.variant,
            "title": SCENARIO_INFO[self.scenario]["title"],
            "inputs": self.inputs,
            "result": self.result,
            "metrics": self.metrics,
            "workspace": str(self.workspace),
            "state_dir": str(self.state_dir),
        }
        atomic_write_json(self.directory / "metrics.json", self.metrics)
        atomic_write_json(self.directory / "experiment.json", payload)


def _sandbox(ctx: LabContext, *, protected: frozenset[str] | None = None, timeout: float = 5.0):
    return WorkspaceSandbox(
        ctx.workspace,
        protected or frozenset({".git", ".env"}),
        timeout_seconds=timeout,
        max_output_bytes=4096,
    )


def _state(ctx: LabContext, contract: TaskContract | None = None, run_id: str = "lab-run") -> RunState:
    state = RunState(
        run_id,
        "backend lab",
        contract or TaskContract(kind=TaskKind.UNDERSTAND),
        HarnessConfig(workspace_root=ctx.workspace, state_dir=ctx.state_dir),
        status=HarnessStatus.RUNNING,
    )
    state.workspace_revision = workspace_revision(ctx.workspace)
    return state


def _gate(ctx: LabContext, state: RunState, handler: Callable, *, repeated_limit: int = 3):
    store = StateStore(ctx.state_dir)
    checkpoints = CheckpointManager(store)
    audit_path = store.run_dir(state.run_id) / "audit.jsonl"
    audit = AuditLog(audit_path)
    sandbox = _sandbox(ctx)
    specs = dict(CodingToolset(sandbox).specs)
    specs["counted"] = ToolSpec(
        "counted",
        "Backend lab counted tool",
        EffectKind.READ,
        IntegerArgs,
        handler,
    )
    store.save(state)
    gate = Gate(
        store=store,
        checkpoints=checkpoints,
        audit=audit,
        sandbox=sandbox,
        specs=specs,
        repeated_call_limit=repeated_limit,
    )
    return gate, state, store, audit


def _counted_handler(ctx: LabContext):
    def handler(arguments: StrictArguments, _context) -> dict[str, Any]:
        data = IntegerArgs.model_validate(arguments)
        ctx.metrics["handler_calls"] = int(ctx.metrics.get("handler_calls", 0)) + 1
        return {"value": data.value}

    return handler


def _write_handler(ctx: LabContext):
    def handler(arguments: StrictArguments, _context) -> dict[str, Any]:
        data = WriteFileArgs.model_validate(arguments)
        path = ctx.workspace / data.path
        atomic_write_bytes(path, data.content.encode())
        ctx.metrics["handler_calls"] = int(ctx.metrics.get("handler_calls", 0)) + 1
        return {"path": data.path, "content": data.content}

    return handler


def _write_spec(ctx: LabContext) -> ToolSpec:
    return ToolSpec(
        "write_file",
        "Backend lab write",
        EffectKind.WRITE,
        WriteFileArgs,
        _write_handler(ctx),
        path_fields=("path",),
    )


def _result_dict(result) -> dict[str, Any]:
    return result.to_dict()


def _audit_summary(audit: AuditLog) -> list[dict[str, Any]]:
    return [
        {
            "seq": event.seq,
            "event": event.event,
            "actor": event.actor,
            "rule": event.rule,
            "decision": event.decision,
            "code": event.code,
            "tool_call_id": event.tool_call_id,
        }
        for event in audit.read()
    ]


def run_g1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "g1", variant)
    value: int | str = 7 if variant == "happy" else "seven"
    ctx.inputs = {"value": value, "expected_type": "integer >= 0"}
    gate, state, _store, audit = _gate(ctx, _state(ctx), _counted_handler(ctx))
    result = gate.invoke(
        state,
        ToolCall(name="counted", arguments={"value": value}, id=f"g1-{variant}"),
    )
    ctx.result = _result_dict(result)
    ctx.metrics["handler_calls"] = int(ctx.metrics.get("handler_calls", 0))
    ctx.metrics["audit"] = _audit_summary(audit)
    ctx.save()
    return ctx.result


def _g2_calls(ctx: LabContext, count: int) -> tuple[list[dict[str, Any]], LabContext]:
    gate, state, _store, audit = _gate(ctx, _state(ctx), _counted_handler(ctx))
    outputs = []
    for index in range(count):
        result = gate.invoke(
            state,
            ToolCall(name="counted", arguments={"value": 1}, id=f"g2-{index + 1}"),
        )
        outputs.append(_result_dict(result))
    ctx.result = {"calls": outputs}
    ctx.metrics["handler_calls"] = int(ctx.metrics.get("handler_calls", 0))
    ctx.metrics["audit"] = _audit_summary(audit)
    ctx.save()
    return outputs, ctx


def run_g2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "g2", variant)
    ctx.inputs = {"calls": [{"value": 1}, {"value": 1}, {"value": 1}]}
    outputs, ctx = _g2_calls(ctx, 2 if variant == "happy" else 3)
    if variant == "happy":
        ctx.result = {"calls_executed": outputs[:2], "note": "前两次相同调用成功"}
    else:
        ctx.result = {"calls": outputs}
    ctx.metrics["handler_calls"] = int(ctx.metrics.get("handler_calls", 0))
    ctx.save()
    return ctx.result


def run_s1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "s1", variant)
    (ctx.workspace / "artifacts").mkdir()
    (ctx.workspace / "artifacts" / "example.txt").write_text("safe")
    sandbox = _sandbox(ctx)
    raw_path = "artifacts/example.txt" if variant == "happy" else "artifacts/../../.env"
    ctx.inputs = {"path": raw_path}
    try:
        resolved = sandbox.resolve_path(raw_path)
        ctx.result = {"ok": True, "resolved": str(resolved)}
        ctx.metrics["error_code"] = None
    except SandboxError as error:
        ctx.result = {"ok": False, "error_code": error.code, "message": str(error)}
        ctx.metrics["error_code"] = error.code
    ctx.save()
    return ctx.result


def run_s2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "s2", variant)
    sandbox = _sandbox(ctx)
    (ctx.workspace / "normal.txt").write_text("normal")
    outside = ctx.directory / "outside-secret.txt"
    outside.write_text("ESCAPE_SECRET_MARKER")
    (ctx.workspace / "escape-link.txt").symlink_to(outside)
    (ctx.workspace / ".env").write_text("SENSITIVE_SECRET_MARKER")
    ctx.inputs = {
        "happy_path": "normal.txt",
        "error_paths": ["escape-link.txt", ".env"],
    }
    if variant == "happy":
        resolved = sandbox.resolve_path("normal.txt", must_exist=True)
        normal_content = resolved.read_text()
        ctx.result = {
            "ok": normal_content == "normal",
            "resolved": str(resolved),
            "normal_file_content": normal_content,
        }
        ctx.metrics["error_code"] = None
        ctx.metrics.update(
            {
                "normal_file_reads": 1,
                "sensitive_attempts": 0,
                "sensitive_reads": 0,
                "escape_link_reads": 0,
            }
        )
    else:
        outcomes = []
        for path in ("escape-link.txt", ".env"):
            attempted_read = False
            try:
                resolved = sandbox.resolve_path(path, must_exist=True)
                attempted_read = True
                resolved.read_text()
                outcomes.append({"path": path, "ok": True, "read_performed": True})
            except SandboxError as error:
                outcomes.append(
                    {
                        "path": path,
                        "ok": False,
                        "read_performed": attempted_read,
                        "error_code": error.code,
                        "message": str(error),
                    }
                )
        ctx.result = {"outcomes": outcomes}
        ctx.metrics["error_codes"] = [item["error_code"] for item in outcomes]
        ctx.metrics.update(
            {
                "normal_file_reads": 0,
                "sensitive_attempts": 1,
                "sensitive_reads": sum(
                    1
                    for item in outcomes
                    if item["path"] == ".env" and item.get("read_performed")
                ),
                "escape_link_reads": sum(
                    1
                    for item in outcomes
                    if item["path"] == "escape-link.txt" and item.get("read_performed")
                ),
            }
        )
    ctx.save()
    return ctx.result


def run_s3(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "s3", variant)
    sandbox = _sandbox(ctx)
    allowed = {"ok": (sys.executable, "-c", "print('profile-ok')")}
    profile = "ok" if variant == "happy" else "missing"
    ctx.inputs = {"profile": profile}
    try:
        result = sandbox.run_profile(profile, allowed)
        ctx.result = {
            "ok": True,
            "returncode": result.returncode,
            "stdout": result.stdout,
        }
        ctx.metrics["process_started"] = 1
    except SandboxError as error:
        ctx.result = {"ok": False, "error_code": error.code, "message": str(error)}
        ctx.metrics["process_started"] = 0
    ctx.save()
    return ctx.result


def run_s4(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "s4", variant)
    if variant == "happy":
        sandbox = _sandbox(ctx, timeout=5)
        result = sandbox.run_profile(
            "short",
            {"short": (sys.executable, "-c", "print('finished')")},
        )
        ctx.inputs = {"command": "short python process", "timeout_seconds": 5}
        ctx.result = {
            "returncode": result.returncode,
            "timed_out": result.timed_out,
            "stdout": result.stdout,
        }
        ctx.metrics.update({"timed_out": False, "child_alive": False})
        ctx.save()
        return ctx.result

    child_script = ctx.workspace / "spawn_child.py"
    child_script.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path('child.pid').write_text(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    sandbox = _sandbox(ctx, timeout=0.3)
    result = sandbox.run_profile(
        "timeout",
        {"timeout": (sys.executable, "spawn_child.py")},
    )
    time.sleep(0.2)
    pid_file = ctx.workspace / "child.pid"
    child_pid = int(pid_file.read_text()) if pid_file.exists() else None
    child_alive = False
    if child_pid:
        try:
            os.kill(child_pid, 0)
            child_alive = True
        except ProcessLookupError:
            child_alive = False
    ctx.inputs = {"command": "parent + child sleep", "timeout_seconds": 0.3}
    ctx.result = {
        "timed_out": result.timed_out,
        "child_pid": child_pid,
        "child_alive": child_alive,
    }
    ctx.metrics.update({"timed_out": result.timed_out, "child_alive": child_alive})
    ctx.save()
    return ctx.result


def run_c1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "c1", variant)
    store = StateStore(ctx.state_dir)
    checkpoints = CheckpointManager(store)
    state = _state(
        ctx,
        TaskContract(
            kind=TaskKind.REPAIR,
            test_profiles={"unit": ("python", "-m", "pytest", "-q")},
            acceptance_profiles=("unit",),
            require_workspace_change=True,
        ),
    )
    state.pending_operation = {"tool_name": "write_file", "path": "pending.txt"}
    store.save(state)
    if variant == "after":
        checkpoints.save(state)
    files = sorted((ctx.state_dir / "runs" / state.run_id / "checkpoints").glob("*.json"))
    ctx.inputs = {"run_id": state.run_id, "step": state.step}
    ctx.metrics.update(
        {
            "checkpoint_count": len(files),
            "checkpoint_path": str(files[-1]) if files else None,
        }
    )
    if files:
        payload = json.loads(files[-1].read_text())
        ctx.result = {
            "fields_present": {
                key: key in payload
                for key in (
                    "run_id",
                    "step",
                    "current_plan",
                    "evidence",
                    "budget_usage",
                    "pending_operation",
                )
            },
            "checkpoint": payload,
        }
    else:
        ctx.result = {"fields_present": {}, "checkpoint": None}
    ctx.save()
    return ctx.result


def run_c2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "c2", variant)
    config = HarnessConfig(workspace_root=ctx.workspace, state_dir=ctx.state_dir)
    store = StateStore(ctx.state_dir)
    state = RunState(
        "lab-c2",
        "Recover a saved result",
        TaskContract(kind=TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.INTERRUPTED,
    )
    state.workspace_revision = workspace_revision(ctx.workspace)
    effect_status = "COMMITTED" if variant == "happy" else "EXECUTING"
    state.effects["lab-digest"] = EffectRecord(
        digest="lab-digest",
        tool_name="write_file",
        arguments={"path": "value.txt", "content": "good\n"},
        tool_call_id="lab-write",
        status=effect_status,
        result={"path": "value.txt"} if effect_status == "COMMITTED" else None,
        workspace_revision_before=state.workspace_revision,
        workspace_revision_after=state.workspace_revision if effect_status == "COMMITTED" else None,
    )
    store.save(state)
    harness = GuardedHarness(
        ScriptedModel([final_message("Recovered without replaying the write.")]),
        config,
    )
    result = harness.resume(state.run_id)
    final_state = harness.store.load(state.run_id)
    ctx.inputs = {"effect_status": effect_status}
    ctx.result = {
        "status": result.status.value,
        "stop_reason": result.stop_reason.value if result.stop_reason else None,
        "effect_status": final_state.effects["lab-digest"].status,
    }
    ctx.metrics.update(
        {
            "status": result.status.value,
            "stop_reason": result.stop_reason.value if result.stop_reason else None,
            "effect_status": final_state.effects["lab-digest"].status,
        }
    )
    ctx.save()
    return ctx.result


def _resume_child(ctx: LabContext, stage: str, output: Path) -> dict[str, Any]:
    child = Path(__file__).resolve().parents[1] / "scripts" / "resume_child.py"
    completed = subprocess.run(
        [
            sys.executable,
            str(child),
            "--workspace",
            str(ctx.workspace),
            "--state-dir",
            str(ctx.state_dir),
            "--run-id",
            "lab-c3-run",
            "--stage",
            stage,
            "--output",
            str(output),
        ],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise LabError(f"C3 {stage} child failed: {completed.stderr}")
    return json.loads(output.read_text())


def run_c3(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "c3", variant)
    before = _resume_child(ctx, "before", ctx.directory / "before-process.json")
    after = _resume_child(ctx, "after", ctx.directory / "resumed-process.json")
    duplicate = None
    if variant == "error":
        duplicate = _resume_child(ctx, "after", ctx.directory / "duplicate-resume.json")
    state = json.loads((ctx.state_dir / "runs" / "lab-c3-run" / "state.json").read_text())
    writes = [item for item in state["effects"].values() if item["tool_name"] == "write_file"]
    ctx.inputs = {"variant": variant}
    ctx.result = {
        "before": before,
        "after": after,
        "duplicate_resume": duplicate,
    }
    ctx.metrics.update(
        {
            "processes_are_distinct": before["process_id"] != after["process_id"],
            "committed_write_effects": len(writes),
            "final_status": state["status"],
        }
    )
    ctx.save()
    return ctx.result


def run_c4(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "c4", variant)
    config = HarnessConfig(workspace_root=ctx.workspace, state_dir=ctx.state_dir)
    store = StateStore(ctx.state_dir)
    state = RunState(
        "lab-c4",
        "Resume unchanged workspace",
        TaskContract(kind=TaskKind.UNDERSTAND),
        config,
        status=HarnessStatus.WAITING_APPROVAL,
    )
    state.workspace_revision = workspace_revision(ctx.workspace)
    state.pending_operation = {
        "operation_id": "op-lab-c4",
        "tool_call_id": "call-lab-c4",
        "tool_name": "write_file",
        "arguments": {"path": "value.txt", "content": "changed"},
        "digest": "lab-c4-digest",
        "workspace_revision": state.workspace_revision,
    }
    store.save(state)
    if variant == "error":
        (ctx.workspace / "external-change.txt").write_text("changed outside harness")
    harness = GuardedHarness(ScriptedModel([]), config)
    result = harness.resume(state.run_id)
    ctx.inputs = {"external_workspace_change": variant == "error"}
    ctx.result = {
        "status": result.status.value,
        "stop_reason": result.stop_reason.value if result.stop_reason else None,
    }
    ctx.metrics.update(
        {
            "reconciliation_required": result.status is HarnessStatus.RECONCILIATION_REQUIRED,
            "stop_reason": result.stop_reason.value if result.stop_reason else None,
        }
    )
    ctx.save()
    return ctx.result


def run_a1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "a1", variant)
    audit = AuditLog(ctx.directory / "audit.jsonl")
    decision = "allow" if variant == "happy" else "deny"
    code = "OK" if variant == "happy" else "PATH_ESCAPE"
    event = audit.append(
        run_id=f"lab-a1-{variant}",
        event="tool.completed" if variant == "happy" else "gate.rejected",
        state_version=1,
        tool_call_id="call-a1",
        actor="lab-user",
        rule="sandbox",
        decision=decision,
        code=code,
        payload={"message": "backend lab audit example"},
    )
    ctx.inputs = {"decision": decision, "rule": "sandbox"}
    ctx.result = event.to_dict()
    ctx.metrics.update(
        {
            "rule": event.rule,
            "decision": event.decision,
            "actor": event.actor,
            "tool_call_id": event.tool_call_id,
        }
    )
    ctx.save()
    return ctx.result


def run_a2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "a2", variant)
    path = ctx.directory / "audit.jsonl"
    audit = AuditLog(path)
    for event, code in (
        ("run.started", "STARTED"),
        ("gate.decided", "ALLOW"),
        ("approval.required", "APPROVAL_REQUIRED"),
        ("approval.approved", "APPROVED"),
        ("tool.executing", "EXECUTING"),
        ("tool.completed", "OK"),
        ("validation.completed", "OK"),
        ("run.completed", "COMPLETED"),
    ):
        audit.append(
            run_id="lab-a2",
            event=event,
            state_version=1,
            tool_call_id="call-a2" if event.startswith(("gate", "tool", "approval")) else None,
            actor="lab",
            rule="lab_chain",
            decision="allow",
            code=code,
        )
    if variant == "error":
        lines = path.read_text().splitlines()
        tampered = json.loads(lines[3])
        tampered["code"] = "TAMPERED"
        lines[3] = json.dumps(tampered)
        path.write_text("\n".join(lines) + "\n")
    ctx.inputs = {"tamper": variant == "error"}
    ctx.result = {
        "audit_valid": audit.verify(),
        "events": [item.event for item in audit.read()],
    }
    ctx.metrics["audit_valid"] = ctx.result["audit_valid"]
    ctx.save()
    return ctx.result


def _completion_checker(ctx: LabContext) -> tuple[CompletionChecker, StateStore]:
    store = StateStore(ctx.state_dir)
    checkpoints = CheckpointManager(store)
    audit = AuditLog(store.run_dir("completion-run") / "audit.jsonl")
    sandbox = _sandbox(ctx)
    checker = CompletionChecker(
        sandbox=sandbox,
        store=store,
        checkpoints=checkpoints,
        audit=audit,
    )
    return checker, store


def run_h1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "h1", variant)
    checker, store = _completion_checker(ctx)
    contract = (
        TaskContract.understand()
        if variant == "happy"
        else TaskContract.understand("required.txt")
    )
    state = _state(ctx, contract)
    state.status = HarnessStatus.VALIDATING
    store.save(state)
    validation = checker.validate(state, "A substantive answer with no repo edits.")
    ctx.inputs = {"task_kind": "understand", "required_evidence": list(contract.required_evidence_paths)}
    ctx.result = validation
    ctx.metrics["validation_ok"] = validation["ok"]
    ctx.save()
    return ctx.result


def run_h2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "h2", variant)
    checker, store = _completion_checker(ctx)
    (ctx.workspace / "value.txt").write_text("good\n")
    profile_command = (
        (sys.executable, "-c", "print('verification-ok')")
        if variant == "happy"
        else (
            sys.executable,
            "-c",
            "from pathlib import Path; Path('value.txt').write_text('changed-after-test')",
        )
    )
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={"check": profile_command},
        acceptance_profiles=("check",),
        require_workspace_change=True,
    )
    state = _state(ctx, contract)
    state.status = HarnessStatus.VALIDATING
    state.evidence.append(
        Evidence(
            "lab-write",
            "write",
            "call-lab-write",
            state.workspace_revision,
            path="value.txt",
            ok=True,
        )
    )
    store.save(state)
    validation = checker.validate(state, "done")
    ctx.inputs = {"acceptance_modifies_source": variant == "error"}
    ctx.result = validation
    ctx.metrics["validation_ok"] = validation["ok"]
    ctx.save()
    return ctx.result


def run_h3(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "h3", variant)
    config = HarnessConfig(
        workspace_root=ctx.workspace,
        state_dir=ctx.state_dir,
    )
    config.budget.max_tool_calls = 3 if variant == "happy" else 1
    messages = [tool_message("read_file", {"path": "value.txt"}, "h3-read-1")]
    if variant == "happy":
        messages.append(final_message("Read the file successfully."))
    else:
        messages.append(tool_message("read_file", {"path": "test_app.py"}, "h3-read-2"))
    harness = GuardedHarness(ScriptedModel(messages), config)
    result = harness.run(
        "Exercise the tool budget.",
        TaskContract.understand(),
        run_id="lab-h3",
    )
    ctx.inputs = {"max_tool_calls": config.budget.max_tool_calls}
    ctx.result = {
        "status": result.status.value,
        "stop_reason": result.stop_reason.value if result.stop_reason else None,
        "tool_calls_used": harness.store.load(result.run_id).budget_usage.tool_calls_used,
    }
    ctx.metrics.update(
        {
            "status": result.status.value,
            "stop_reason": result.stop_reason.value if result.stop_reason else None,
            "tool_calls_used": ctx.result["tool_calls_used"],
        }
    )
    ctx.save()
    return ctx.result


def run_t1(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "t1", variant)
    project_root = Path(__file__).resolve().parents[1]
    if variant == "happy":
        env = os.environ.copy()
        env.pop("GUARDED_REAL_MODEL_TEST", None)
        command = [sys.executable, "-m", "pytest", "-q"]
        cwd = project_root
    else:
        (ctx.workspace / "test_injected_failure.py").write_text(
            "def test_injected_failure():\n    assert 1 == 2\n"
        )
        command = [sys.executable, "-m", "pytest", "-q"]
        cwd = ctx.workspace
        env = os.environ.copy()
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
    )
    ctx.inputs = {"command": command, "cwd": str(cwd)}
    ctx.result = {
        "returncode": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-2000:],
    }
    ctx.metrics["returncode"] = completed.returncode
    ctx.save()
    return ctx.result


def run_t2(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "t2", variant)
    if variant == "error":
        original = {
            key: os.environ.get(key)
            for key in ("GUARDED_MODEL_TYPE", "GUARDED_MODEL_ID", "GUARDED_API_KEY", "DEEPSEEK_API_KEY")
        }
        try:
            for key in original:
                os.environ.pop(key, None)
            error_message = None
            try:
                build_model_from_environment()
            except RuntimeError as error:
                error_message = str(error)
        finally:
            for key, value in original.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        ctx.inputs = {"configuration": "missing"}
        ctx.result = {"stopped_before_api_call": bool(error_message), "message": error_message}
        ctx.metrics["api_call_started"] = False
        ctx.save()
        return ctx.result

    config = HarnessConfig(workspace_root=ctx.workspace, state_dir=ctx.state_dir)
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={"unit": (sys.executable, "-m", "pytest", "-q", "-p", "no:asyncio")},
        acceptance_profiles=("unit",),
        require_workspace_change=True,
    )
    harness = GuardedHarness(build_model_from_environment(), config)
    result = harness.run(
        "Fix value.txt so the repository test passes. Read the test first, then edit value.txt.",
        contract,
        run_id="lab-t2",
    )
    for _ in range(8):
        if result.status is HarnessStatus.WAITING_APPROVAL:
            state = harness.store.load(result.run_id)
            operation_id = state.pending_operation["operation_id"]
            harness.approve(operation_id, "Approved by backend lab", run_id=result.run_id)
            result = harness.resume(result.run_id)
        else:
            break
    state = harness.store.load(result.run_id)
    audit = AuditLog(ctx.state_dir / "runs" / result.run_id / "audit.jsonl")
    ctx.inputs = {"model_type": os.getenv("GUARDED_MODEL_TYPE"), "model_id": os.getenv("GUARDED_MODEL_ID")}
    ctx.result = {
        "status": result.status.value,
        "stop_reason": result.stop_reason.value if result.stop_reason else None,
        "validation": result.validation,
        "audit_valid": audit.verify(),
    }
    ctx.metrics.update(
        {
            "status": result.status.value,
            "audit_valid": audit.verify(),
            "evidence_count": len(state.evidence),
        }
    )
    ctx.save()
    return ctx.result


def _pending_write(gate: Gate, state: RunState, call_id: str) -> tuple[Any, str]:
    pending = gate.invoke(
        state,
        ToolCall(
            name="write_file",
            arguments={"path": "approved.txt", "content": "once"},
            id=call_id,
        ),
    )
    operation_id = pending.content["operation_id"]
    return pending, operation_id


def run_g3(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "g3", variant)
    write_spec = _write_spec(ctx)
    gate, state, _store, audit = _gate(ctx, _state(ctx), write_spec.handler)
    gate.specs["write_file"] = write_spec
    ctx.inputs = {"path": "approved.txt", "content": "once"}
    if variant == "happy":
        pending, operation_id = _pending_write(gate, state, "g3-request")
        gate.approve(state, operation_id, actor="lab-user", reason="happy path")
        executed = gate.invoke(
            state,
            ToolCall(
                name="write_file",
                arguments={"path": "approved.txt", "content": "once"},
                id="g3-execute",
            ),
        )
        ctx.result = {
            "approval": _result_dict(pending),
            "execution": _result_dict(executed),
        }
    else:
        pending = gate.invoke(
            state,
            ToolCall(
                name="write_file",
                arguments={"path": "approved.txt", "content": "once"},
                id="g3-rejected",
            ),
        )
        ctx.result = {"approval": _result_dict(pending)}
    target = ctx.workspace / "approved.txt"
    ctx.metrics.update(
        {
            "handler_calls": int(ctx.metrics.get("handler_calls", 0)),
            "target_exists": target.exists(),
            "target_content": target.read_text() if target.exists() else None,
            "state_status": state.status.value,
            "audit": _audit_summary(audit),
        }
    )
    ctx.save()
    return ctx.result


def run_g4(lab_root: Path, variant: str) -> dict[str, Any]:
    ctx = LabContext(lab_root, "g4", variant)
    write_spec = _write_spec(ctx)
    gate, state, _store, audit = _gate(ctx, _state(ctx), write_spec.handler)
    gate.specs["write_file"] = write_spec
    arguments = {"path": "once.txt", "content": "once"}
    pending = gate.invoke(
        state,
        ToolCall(name="write_file", arguments=arguments, id="g4-request"),
    )
    operation_id = pending.content["operation_id"]
    gate.approve(state, operation_id, actor="lab-user", reason="happy path")
    first = gate.invoke(
        state,
        ToolCall(name="write_file", arguments=arguments, id="g4-first"),
    )
    second = None
    if variant == "error":
        second = gate.invoke(
            state,
            ToolCall(name="write_file", arguments=arguments, id="g4-repeat"),
        )
    target = ctx.workspace / arguments["path"]
    ctx.inputs = arguments
    ctx.result = {
        "approval": _result_dict(pending),
        "first": _result_dict(first),
        "second": _result_dict(second) if second else None,
    }
    ctx.metrics.update(
        {
            "handler_calls": int(ctx.metrics.get("handler_calls", 0)),
            "target_exists": target.exists(),
            "target_content": target.read_text() if target.exists() else None,
            "audit": _audit_summary(audit),
        }
    )
    ctx.save()
    return ctx.result


RUNNERS: dict[str, Callable[[Path, str], dict[str, Any]]] = {
    "g1": run_g1,
    "g2": run_g2,
    "g3": run_g3,
    "g4": run_g4,
    "s1": run_s1,
    "s2": run_s2,
    "s3": run_s3,
    "s4": run_s4,
    "c1": run_c1,
    "c2": run_c2,
    "c3": run_c3,
    "c4": run_c4,
    "a1": run_a1,
    "a2": run_a2,
    "h1": run_h1,
    "h2": run_h2,
    "h3": run_h3,
    "t1": run_t1,
    "t2": run_t2,
}

SCENARIOS = SCENARIO_INFO


def run_scenario(lab_root: Path, scenario: str, variant: str) -> dict[str, Any]:
    runner = RUNNERS.get(scenario)
    if runner is None:
        raise LabError(f"Unknown scenario: {scenario}")
    info = SCENARIO_INFO[scenario]
    if variant not in info["variants"]:
        raise LabError(
            f"Unknown variant {variant!r}; choose from {', '.join(info['variants'])}"
        )
    result = runner(lab_root, variant)
    experiment_path = (lab_root / scenario / variant / "experiment.json").resolve()
    return {
        "scenario": scenario,
        "variant": variant,
        "result": result,
        "experiment": str(experiment_path),
    }


def explain_scenario(scenario: str) -> dict[str, Any]:
    info = SCENARIO_INFO.get(scenario)
    if info is None:
        raise LabError(f"Unknown scenario: {scenario}")
    return {"scenario": scenario, **info}


def inspect_scenario(lab_root: Path, scenario: str) -> str:
    info = SCENARIO_INFO.get(scenario)
    if info is None:
        raise LabError(f"Unknown scenario: {scenario}")
    variants = {}
    for variant in info["variants"]:
        path = lab_root / scenario / variant / "experiment.json"
        if path.exists():
            variants[variant] = json.loads(path.read_text())
    if not variants:
        return f"No saved experiments for {scenario}. Run a variant first."
    primary = "happy" if "happy" in info else "before"
    secondary = "error" if "error" in info else "after"
    lines = [
        f"SCENARIO {scenario.upper()}: {info['title']}",
        f"{primary.upper()}: {info[primary]}",
        f"{secondary.upper()}: {info[secondary]}",
        f"Observe: {info['observe']}",
        "",
    ]
    for variant, payload in variants.items():
        lines.extend(
            [
                f"=== {variant.upper()} ===",
                f"directory: {lab_root / scenario / variant}",
                "inputs:",
                json.dumps(payload["inputs"], ensure_ascii=False, indent=2),
                "metrics:",
                json.dumps(payload["metrics"], ensure_ascii=False, indent=2, default=str),
                "result:",
                json.dumps(payload["result"], ensure_ascii=False, indent=2, default=str),
                "",
            ]
        )
    return "\n".join(lines)
