from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, MessageRole, Model

from guarded_harness.state_store import atomic_write_json


class ScriptedModel(Model):
    def __init__(self, messages: list[ChatMessage]):
        super().__init__()
        self._messages = list(messages)

    def generate(self, messages, tools_to_call_from=None, stop_sequences=None):
        if not self._messages:
            return ChatMessage(role=MessageRole.ASSISTANT, content="No scripted message remains")
        return self._messages.pop(0)


def tool_message(name: str, arguments: dict[str, Any], call_id: str) -> ChatMessage:
    return ChatMessage(
        role=MessageRole.ASSISTANT,
        content=f"Calling {name}",
        tool_calls=[
            ChatMessageToolCall(
                id=call_id,
                type="function",
                function=ChatMessageToolCallFunction(name=name, arguments=arguments),
            )
        ],
    )


def final_message(answer: str) -> ChatMessage:
    return tool_message("final_answer", {"answer": answer}, "final-answer")


def create_fixture_workspace(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "value.txt").write_text("bad\n", encoding="utf-8")
    (path / "test_app.py").write_text(
        "from pathlib import Path\n\n"
        "def test_value():\n"
        "    assert Path('value.txt').read_text() == 'good\\n'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "harness@example.test"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Guarded Harness"], cwd=path, check=True)
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture baseline"], cwd=path, check=True)
    return path


def sanitized(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: sanitized(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitized(item, replacements) for item in value]
    if isinstance(value, str):
        result = value
        for source, target in replacements.items():
            result = result.replace(source, target)
        return result
    return value


def write_sanitized_json(
    path: Path,
    value: Any,
    replacements: dict[str, str],
) -> None:
    atomic_write_json(path, sanitized(value, replacements))


def copy_sanitized_tree(source: Path, target: Path, replacements: dict[str, str]) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == ".json":
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                write_sanitized_json(destination, value, replacements)
                continue
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
        destination.write_text(
            path.read_text(encoding="utf-8", errors="replace"),
            encoding="utf-8",
        )


def run_python_child(script: Path, *args: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, str(script), *args],
        text=True,
        capture_output=True,
        env=env,
    )
    return {
        "pid": completed.args,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
