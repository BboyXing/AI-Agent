from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from guarded_harness.audit import AuditLog
from guarded_harness.harness import GuardedHarness
from guarded_harness.state_store import atomic_write_json, read_json
from guarded_harness.types import HarnessConfig, TaskContract, TaskKind

from scripts.evidence_support import (
    ScriptedModel,
    copy_sanitized_tree,
    create_fixture_workspace,
    final_message,
    sanitized,
    tool_message,
    write_sanitized_json,
)


EVIDENCE_ROOT = PROJECT_ROOT / "evidence"


def repair_contract() -> TaskContract:
    return TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={"unit": ("python", "-m", "pytest", "-q", "-p", "no:asyncio")},
        acceptance_profiles=("unit",),
        require_workspace_change=True,
    )


def capture_complete_run(workspace: Path, state_dir: Path) -> tuple[str, dict]:
    config = HarnessConfig(workspace_root=workspace, state_dir=state_dir)
    contract = repair_contract()
    run_id = "evidence-full-run"
    model = ScriptedModel(
        [
            tool_message("read_file", {"path": "value.txt"}, "read-before-fix"),
            tool_message("write_file", {"path": "value.txt", "content": "good\n"}, "write-request"),
        ]
    )
    harness = GuardedHarness(model, config)
    waiting = harness.run("Fix the failing test and prove it with the configured test.", contract, run_id=run_id)
    state = harness.store.load(run_id)
    operation_id = state.pending_operation["operation_id"]
    harness.approve(operation_id, "Approved by deterministic evidence script", run_id=run_id)
    harness.model = ScriptedModel(
        [
            tool_message("write_file", {"path": "value.txt", "content": "good\n"}, "write-approved"),
            tool_message("run_test", {"profile": "unit"}, "run-tests"),
            final_message("Changed value.txt from bad to good and verified the test."),
        ]
    )
    result = harness.resume(run_id)
    final_state = harness.store.load(run_id)
    if result.status.value != "COMPLETED":
        raise RuntimeError(f"Evidence run did not complete: {result.to_dict()}")

    replacements = {
        str(workspace.resolve()): "<workspace>",
        str(state_dir.resolve()): "<state>",
        str(PROJECT_ROOT): "<project>",
    }
    target = EVIDENCE_ROOT / "full-run"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    # Copy the concrete state and final checkpoint before creating the summary.
    write_sanitized_json(target / "state.json", final_state.to_dict(), replacements)
    checkpoints = sorted((state_dir / "runs" / run_id / "checkpoints").glob("*.json"))
    selected = checkpoints[-2:] if len(checkpoints) >= 2 else checkpoints
    (target / "checkpoints").mkdir(parents=True, exist_ok=True)
    for path in selected:
        write_sanitized_json(
            target / "checkpoints" / path.name,
            read_json(path),
            replacements,
        )
    audit_source = state_dir / "runs" / run_id / "audit.jsonl"
    (target / "audit.jsonl").write_text(audit_source.read_text(encoding="utf-8"), encoding="utf-8")
    artifacts = state_dir / "runs" / run_id / "artifacts"
    for source in artifacts.glob("*"):
        destination = target / source.name
        destination.write_text(
            sanitized(source.read_text(encoding="utf-8", errors="replace"), replacements),
            encoding="utf-8",
        )
    diff = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--"],
        cwd=workspace,
        text=True,
        capture_output=True,
        check=False,
    ).stdout
    (target / "changes.diff").write_text(diff, encoding="utf-8")
    audit = AuditLog(audit_source)
    summary = {
        "schema_version": 1,
        "run_id": run_id,
        "status": final_state.status.value,
        "stop_reason": final_state.stop_reason.value if final_state.stop_reason else None,
        "task": final_state.task,
        "answer": final_state.final_answer,
        "steps": final_state.steps,
        "evidence": [item.to_dict() for item in final_state.evidence],
        "budget": {
            "limits": final_state.config.budget.to_dict(),
            "usage": final_state.budget_usage.to_dict(),
        },
        "approvals": {key: value.to_dict() for key, value in final_state.approvals.items()},
        "effects": {key: value.to_dict() for key, value in final_state.effects.items()},
        "validation": final_state.last_validation,
        "audit": {
            "event_count": len(audit.read()),
            "hash_chain_valid": audit.verify(),
            "file": "audit.jsonl",
        },
        "artifacts": sorted(path.name for path in target.glob("*") if path.is_file()),
    }
    write_sanitized_json(target / "run-record.json", summary, replacements)
    return run_id, summary


def capture_recovery(workspace: Path, state_dir: Path) -> dict:
    run_id = "evidence-recovery-run"
    target = EVIDENCE_ROOT / "recovery"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)
    before_output = target / "before-process.json"
    after_output = target / "resumed-process.json"
    child = PROJECT_ROOT / "scripts" / "resume_child.py"
    before = subprocess.run(
        [
            sys.executable,
            str(child),
            "--workspace",
            str(workspace),
            "--state-dir",
            str(state_dir),
            "--run-id",
            run_id,
            "--stage",
            "before",
            "--output",
            str(before_output),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
    )
    if before.returncode != 0:
        raise RuntimeError(f"Before process failed: {before.stderr}\n{before.stdout}")
    after = subprocess.run(
        [
            sys.executable,
            str(child),
            "--workspace",
            str(workspace),
            "--state-dir",
            str(state_dir),
            "--run-id",
            run_id,
            "--stage",
            "after",
            "--output",
            str(after_output),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
    )
    if after.returncode != 0:
        raise RuntimeError(f"After process failed: {after.stderr}\n{after.stdout}")
    before_state = read_json(before_output)
    after_state = read_json(after_output)
    source = state_dir / "runs" / run_id
    final_state = read_json(source / "state.json")
    replacements = {
        str(workspace.resolve()): "<workspace>",
        str(state_dir.resolve()): "<state>",
        str(PROJECT_ROOT): "<project>",
    }
    write_sanitized_json(target / "state.json", final_state, replacements)
    checkpoints = sorted((source / "checkpoints").glob("*.json"))
    (target / "checkpoints").mkdir(parents=True, exist_ok=True)
    for path in checkpoints[-3:]:
        write_sanitized_json(target / "checkpoints" / path.name, read_json(path), replacements)
    (target / "audit.jsonl").write_text(
        (source / "audit.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    audit = AuditLog(source / "audit.jsonl")
    writes = [item for item in after_state["effects"] if item["tool_name"] == "write_file"]
    summary = {
        "schema_version": 1,
        "run_id": run_id,
        "recovery_kind": "cross_process_checkpoint_resume",
        "before_process": before_state,
        "resumed_process": after_state,
        "processes_are_distinct": before_state["process_id"] != after_state["process_id"],
        "same_run_id": before_state["process_role"] == "before" and after_state["process_role"] == "after",
        "counters_continuity": {
            "before_steps_used": before_state["steps_used"],
            "after_steps_used": after_state["steps_used"],
            "before_tool_calls_used": before_state["tool_calls_used"],
            "after_tool_calls_used": after_state["tool_calls_used"],
        },
        "committed_write_effects": len(writes),
        "no_duplicate_completed_write": len(writes) == 1,
        "final_status": after_state["final_status"],
        "audit": {
            "event_count": len(audit.read()),
            "hash_chain_valid": audit.verify(),
            "file": "audit.jsonl",
        },
    }
    write_sanitized_json(target / "recovery-record.json", summary, replacements)
    return summary


def main() -> None:
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="guarded-harness-evidence-") as directory:
        root = Path(directory)
        workspace = create_fixture_workspace(root / "workspace")
        state_dir = root / "state"
        run_id, run_summary = capture_complete_run(workspace, state_dir)
        recovery_summary = capture_recovery(workspace, state_dir)
    readme = """# Guarded Harness Evidence

本目录由 `python scripts/capture_evidence.py` 使用固定的 Fake Model、临时 fixture workspace
和独立的 Python 子进程生成。路径和运行环境已脱敏。

- `pytest-q.txt`：最终实际 pytest 输出。
- `pytest-junit.xml`：机器可读测试结果。
- `runtime-smoke.txt`：FastAPI 启动与端点检查记录。
- `full-run/run-record.json`：一条完整 repair 运行。
- `full-run/audit.jsonl`：该运行的 append-only 审计链。
- `full-run/checkpoints/`：完整运行的安全边界 Checkpoint。
- `recovery/recovery-record.json`：两个真实 Python 进程间的恢复摘要。
- `recovery/before-process.json` 与 `resumed-process.json`：两次子进程的实际输出。

重新生成运行与恢复证据：

```bash
uv run python scripts/capture_evidence.py
```
"""
    (EVIDENCE_ROOT / "README.md").write_text(readme, encoding="utf-8")
    print(
        json.dumps(
            {
                "complete_run": run_summary["status"],
                "audit_valid": run_summary["audit"]["hash_chain_valid"],
                "recovery": recovery_summary["final_status"],
                "distinct_processes": recovery_summary["processes_are_distinct"],
                "committed_write_effects": recovery_summary["committed_write_effects"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
