from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

from smolagents import ToolCallingAgent
from smolagents.agents import ActionOutput, ToolOutput
from smolagents.memory import ActionStep, ToolCall
from smolagents.models import ChatMessage

from .gate import Gate
from .tools import ToolSpec
from .types import DecisionAction, RunState


class GuardedToolCallingAgent(ToolCallingAgent):
    """ToolCallingAgent whose only executable tool boundary is Gate."""

    def __init__(self, *, model, specs: dict[str, ToolSpec], gate: Gate, state: RunState, **kwargs):
        self.specs = specs
        self.gate = gate
        self.run_state = state
        profiles = tuple(state.contract.test_profiles)
        super().__init__(
            tools=[spec.prompt_tool(profiles) for spec in specs.values()],
            model=model,
            **kwargs,
        )

    def process_tool_calls(
        self, chat_message: ChatMessage, memory_step: ActionStep
    ) -> Generator[ToolCall | ToolOutput]:
        assert chat_message.tool_calls is not None
        normalized_calls: list[ToolCall] = []
        outputs: list[ToolOutput] = []
        for chat_call in chat_message.tool_calls:
            call = ToolCall(
                name=chat_call.function.name,
                arguments=chat_call.function.arguments,
                id=chat_call.id,
            )
            normalized_calls.append(call)
            yield call
            result = self.gate.invoke(self.run_state, call, actor="agent")
            observation = json.dumps(result.to_dict(), ensure_ascii=False, default=str)
            self.logger.log(f"Gate result: {observation}", level=10)
            is_final_answer = call.name == "final_answer" and result.ok
            output = result.content.get("answer") if is_final_answer else result.content
            item = ToolOutput(
                id=call.id,
                output=output,
                is_final_answer=is_final_answer,
                observation=observation,
                tool_call=call,
            )
            outputs.append(item)
            yield item
            if result.action is DecisionAction.CONFIRM:
                break

        memory_step.tool_calls = normalized_calls
        memory_step.observations = "\n".join(item.observation for item in outputs)

    def execute_tool_call(self, tool_name: str, arguments: dict[str, str] | str) -> Any:
        raise RuntimeError("All tool calls must use Gate.invoke")
