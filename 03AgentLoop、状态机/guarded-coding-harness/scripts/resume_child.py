from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from guarded_harness.harness import GuardedHarness
from guarded_harness.state_store import atomic_write_bytes
from guarded_harness.tools import StrictArguments, ToolSpec, WriteFileArgs
from guarded_harness.types import EffectKind, HarnessConfig, TaskContract, TaskKind

from scripts.evidence_support import ScriptedModel, final_message, tool_message


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--stage", choices=["before", "after"], required=True)
    parser.add_argument("--output", required=True)
    return parser.parse_args()


def before_process(args: argparse.Namespace, config: HarnessConfig) -> dict:
    cancel_event = threading.Event()

    def write_and_cancel(arguments: StrictArguments, context) -> dict:
        data = WriteFileArgs.model_validate(arguments)
        path = context.workspace_revision  # keep the context referenced for type checkers
        del path
        target = config.workspace_root / data.path
        atomic_write_bytes(target, data.content.encode("utf-8"))
        cancel_event.set()
        return {"path": data.path, "bytes": len(data.content), "simulated_interrupt": True}

    spec = ToolSpec(
        "write_file",
        "Write and then request a graceful interrupt.",
        EffectKind.WRITE,
        WriteFileArgs,
        write_and_cancel,
        path_fields=("path",),
    )
    profiles = {"unit": ("python", "-m", "pytest", "-q", "-p", "no:asyncio")}
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles=profiles,
        acceptance_profiles=("unit",),
        require_workspace_change=True,
    )
    model = ScriptedModel(
        [tool_message("write_file", {"path": "value.txt", "content": "good\n"}, "write-before")]
    )
    harness = GuardedHarness(
        model,
        config,
        additional_specs=(spec,),
        cancel_event=cancel_event,
    )
    first = harness.run("Fix value.txt and verify the test.", contract, run_id=args.run_id)
    state = harness.store.load(args.run_id)
    operation_id = state.pending_operation["operation_id"]
    harness.approve(operation_id, "Approved by deterministic evidence script", run_id=args.run_id)
    harness.model = ScriptedModel(
        [tool_message("write_file", {"path": "value.txt", "content": "good\n"}, "write-after")]
    )
    result = harness.resume(args.run_id)
    final_state = harness.store.load(args.run_id)
    return {
        "process_role": "before",
        "process_id": __import__("os").getpid(),
        "initial_status": first.status.value,
        "final_status": result.status.value,
        "stop_reason": final_state.stop_reason.value if final_state.stop_reason else None,
        "step": final_state.step,
        "steps_used": final_state.budget_usage.steps_used,
        "tool_calls_used": final_state.budget_usage.tool_calls_used,
        "workspace_revision": final_state.workspace_revision,
        "effects": [item.to_dict() for item in final_state.effects.values()],
    }


def after_process(args: argparse.Namespace, config: HarnessConfig) -> dict:
    model = ScriptedModel([final_message("Fixed value.txt and verified the test.")])
    harness = GuardedHarness(model, config)
    result = harness.resume(args.run_id)
    final_state = harness.store.load(args.run_id)
    return {
        "process_role": "after",
        "process_id": __import__("os").getpid(),
        "final_status": result.status.value,
        "stop_reason": final_state.stop_reason.value if final_state.stop_reason else None,
        "step": final_state.step,
        "steps_used": final_state.budget_usage.steps_used,
        "tool_calls_used": final_state.budget_usage.tool_calls_used,
        "workspace_revision": final_state.workspace_revision,
        "answer": result.answer,
        "effects": [item.to_dict() for item in final_state.effects.values()],
        "validation": result.validation,
    }


def main() -> None:
    args = parse_args()
    config = HarnessConfig(
        workspace_root=Path(args.workspace),
        state_dir=Path(args.state_dir),
    )
    payload = before_process(args, config) if args.stage == "before" else after_process(args, config)
    Path(args.output).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
