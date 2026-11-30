from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, MessageRole, Model

from guarded_harness.types import HarnessConfig


class ScriptedModel(Model):
    def __init__(self, messages: list[ChatMessage]):
        super().__init__()
        self.messages = list(messages)
        self.calls = 0

    def generate(self, messages, tools_to_call_from=None, stop_sequences=None):
        self.calls += 1
        if not self.messages:
            return ChatMessage(role=MessageRole.ASSISTANT, content="No more scripted output")
        return self.messages.pop(0)


def tool_call_message(name: str, arguments: dict, call_id: str = "call_1") -> ChatMessage:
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


def final_message(answer: str, call_id: str = "final_1") -> ChatMessage:
    return tool_call_message("final_answer", {"answer": answer}, call_id)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    (root / "value.txt").write_text("bad\n", encoding="utf-8")
    (root / "test_app.py").write_text(
        "from pathlib import Path\n\ndef test_value():\n    assert Path('value.txt').read_text() == 'good\\n'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=root, check=True)
    return root


@pytest.fixture
def config(workspace: Path, tmp_path: Path) -> HarnessConfig:
    return HarnessConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
    )


@pytest.fixture
def python_profile() -> dict[str, tuple[str, ...]]:
    return {"unit": (sys.executable, "-m", "pytest", "-q")}
