from __future__ import annotations

import argparse
import os
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from guarded_harness.audit import AuditLog
from guarded_harness.harness import GuardedHarness
from guarded_harness.state_store import StateStore, atomic_write_json, read_json
from guarded_harness.types import HarnessConfig, HarnessStatus, TaskContract
from guarded_harness.worker_lock import RunWorkerLock, WorkerLockedError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def pending_command_paths(command_dir: Path) -> list[Path]:
    return [
        path
        for path in sorted(command_dir.glob("cmd_*.json"))
        if not path.name.endswith(".error.json")
    ]


def recover_processing_commands(command_dir: Path) -> None:
    for path in sorted(command_dir.glob("cmd_*.processing")):
        if ".error" in path.name:
            continue
        original = path.with_suffix(".json")
        if not original.exists():
            path.replace(original)


def complete_commands(command_dir: Path, action: str) -> None:
    for path in pending_command_paths(command_dir):
        try:
            command = read_json(path)
        except (OSError, ValueError):
            continue
        if command.get("action") != action:
            continue
        try:
            path.replace(path.with_suffix(".done"))
        except FileNotFoundError:
            continue


def build_model_from_environment():
    model_type = os.getenv("GUARDED_MODEL_TYPE", "").lower()
    model_id = os.getenv("GUARDED_MODEL_ID")
    if model_type == "deepseek":
        try:
            from smolagents import OpenAIModel
        except ImportError as error:
            raise RuntimeError("Install the openai extra to use DeepSeek") from error
        return OpenAIModel(
            model_id=model_id or "deepseek-flash",
            api_base=os.getenv("GUARDED_API_BASE", "https://api.deepseek.com"),
            api_key=os.getenv("GUARDED_API_KEY") or os.getenv("DEEPSEEK_API_KEY"),
            extra_body={"thinking": {"type": "disabled"}},
        )
    if model_type == "openai" and model_id:
        try:
            from smolagents import OpenAIModel
        except ImportError as error:
            raise RuntimeError("Install the openai extra to use GUARDED_MODEL_TYPE=openai") from error
        kwargs = {
            "model_id": model_id,
            "api_key": os.getenv("GUARDED_API_KEY") or os.getenv("OPENAI_API_KEY"),
        }
        if os.getenv("GUARDED_API_BASE"):
            kwargs["api_base"] = os.environ["GUARDED_API_BASE"]
        return OpenAIModel(**kwargs)
    raise RuntimeError(
        "No model configured. Set GUARDED_MODEL_TYPE=deepseek or openai."
    )


def process_command(
    harness: GuardedHarness,
    run_id: str,
    command: dict[str, Any],
) -> bool:
    action = command["action"]
    if action == "approve":
        harness.approve(
            command["operation_id"],
            command.get("reason"),
            run_id=run_id,
        )
        harness.resume(run_id)
    elif action == "reject":
        harness.reject(
            command["operation_id"],
            command.get("reason") or "Rejected by user",
            run_id=run_id,
        )
        harness.resume(run_id)
    elif action == "cancel":
        harness.cancel(run_id)
    elif action == "resume":
        harness.resume(run_id)
    elif action == "reconcile":
        harness.reconcile(
            run_id,
            command.get("resolution") or "abort",
            command.get("reason") or "Reconciled by user",
        )
        if command.get("resolution") == "accept_current_workspace":
            harness.resume(run_id)
    return True


def run_worker(request_path: Path) -> None:
    request = read_json(request_path)
    run_id = request["run_id"]
    config = HarnessConfig.from_dict(request["config"])
    contract = TaskContract.from_dict(request["contract"])
    store = StateStore(config.state_dir)
    run_dir = store.run_dir(run_id)
    worker_lock = RunWorkerLock(run_dir)
    try:
        worker_lock.acquire(run_id)
    except WorkerLockedError as error:
        print(f"WORKER_LOCKED: {error}", file=os.sys.stderr)
        return

    try:
        atomic_write_json(
            run_dir / "worker.json",
            {"pid": os.getpid(), "request_path": str(request_path.resolve())},
        )
        command_dir = run_dir / "commands"
        command_dir.mkdir(parents=True, exist_ok=True)
        recover_processing_commands(command_dir)
        cancel_event = threading.Event()
        harness = GuardedHarness(
            build_model_from_environment(),
            config,
            cancel_event=cancel_event,
        )
        state_path = store.state_path(run_id)
        stop_watcher = threading.Event()

        def watch_runtime_commands() -> None:
            while not stop_watcher.is_set():
                for path in pending_command_paths(command_dir):
                    try:
                        command = read_json(path)
                    except (OSError, ValueError):
                        continue
                    if command.get("action") == "cancel":
                        cancel_event.set()
                time.sleep(0.1)

        watcher = threading.Thread(target=watch_runtime_commands, daemon=True)
        watcher.start()
        pending_cancel = False
        for path in pending_command_paths(command_dir):
            try:
                if read_json(path).get("action") == "cancel":
                    pending_cancel = True
                    break
            except (OSError, ValueError):
                continue
        if pending_cancel:
            state = store.load(run_id)
            if state.status not in {
                HarnessStatus.COMPLETED,
                HarnessStatus.FAILED,
                HarnessStatus.STOPPED,
            }:
                harness.cancel(run_id)
            complete_commands(command_dir, "cancel")
            cancel_event.set()
        elif state_path.exists():
            harness.resume(run_id)
        else:
            harness.run(request["task"], contract, run_id=run_id)

        while True:
            state = store.load(run_id)
            if cancel_event.is_set() and state.status not in {
                HarnessStatus.INTERRUPTED,
                HarnessStatus.COMPLETED,
                HarnessStatus.FAILED,
                HarnessStatus.STOPPED,
            }:
                harness.cancel(run_id)
                complete_commands(command_dir, "cancel")
                break
            if state.status in {
                HarnessStatus.COMPLETED,
                HarnessStatus.FAILED,
                HarnessStatus.STOPPED,
            }:
                break
            pending_commands = pending_command_paths(command_dir)
            if not pending_commands:
                if state.status is HarnessStatus.WAITING_APPROVAL:
                    time.sleep(0.2)
                    continue
                break
            path = pending_commands[0]
            try:
                command = read_json(path)
            except (OSError, ValueError) as error:
                command_id = path.stem
                atomic_write_json(
                    command_dir / f"{command_id}.error.json",
                    {
                        "command_id": command_id,
                        "error": f"{type(error).__name__}: {error}",
                    },
                )
                path.replace(command_dir / f"{command_id}.failed")
                continue
            processing = path.with_suffix(".processing")
            path.replace(processing)
            try:
                process_command(harness, run_id, command)
                processing.replace(processing.with_suffix(".done"))
            except Exception as error:
                raw_command_id = str(command.get("command_id") or processing.stem)
                command_id = Path(raw_command_id).name.replace("/", "_").replace("\\", "_")
                atomic_write_json(
                    command_dir / f"{command_id}.error.json",
                    {
                        "command_id": command_id,
                        "error": f"{type(error).__name__}: {error}",
                    },
                )
                processing.replace(command_dir / f"{command_id}.failed")
        stop_watcher.set()
        watcher.join(timeout=1)
    finally:
        worker_lock.release()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    args = parser.parse_args()
    run_worker(Path(args.request))


if __name__ == "__main__":
    main()
