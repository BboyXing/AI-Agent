from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any, Callable, Mapping

from pydantic import BaseModel, ConfigDict, Field
from smolagents import Tool

from .sandbox import CommandResult, SandboxError, WorkspaceSandbox
from .state_store import atomic_write_bytes
from .types import EffectKind


class StrictArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ListFilesArgs(StrictArguments):
    path: str = "."
    pattern: str = "*"
    max_results: int = Field(default=200, ge=1, le=1000)


class ReadFileArgs(StrictArguments):
    path: str
    start_line: int = Field(default=1, ge=1)
    max_lines: int = Field(default=400, ge=1, le=2000)


class SearchCodeArgs(StrictArguments):
    query: str = Field(min_length=1, max_length=500)
    path: str = "."
    max_results: int = Field(default=100, ge=1, le=500)


class WriteFileArgs(StrictArguments):
    path: str
    content: str


class ReplaceTextArgs(StrictArguments):
    path: str
    old: str = Field(min_length=1)
    new: str
    expected_occurrences: int = Field(default=1, ge=1, le=100)


class RunTestArgs(StrictArguments):
    profile: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")


class FinalAnswerArgs(StrictArguments):
    answer: Any


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    effect: EffectKind
    arguments_model: type[StrictArguments]
    handler: Callable[[StrictArguments, "ToolExecutionContext"], Any]
    path_fields: tuple[str, ...] = ()
    command_profile_field: str | None = None

    def prompt_tool(
        self,
        command_profiles: tuple[str, ...] = (),
    ) -> Tool:
        schema = self.arguments_model.model_json_schema()
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        inputs: dict[str, dict[str, Any]] = {}
        for name, value in properties.items():
            entry: dict[str, Any] = {
                "type": value.get("type", "any"),
                "description": value.get("description", name),
            }
            if name not in required:
                entry["nullable"] = True
            if (
                self.command_profile_field
                and name == self.command_profile_field
                and command_profiles
            ):
                entry["enum"] = list(command_profiles)
                entry["description"] = (
                    f"Configured command profile. Allowed values: "
                    f"{', '.join(command_profiles)}."
                )
            inputs[name] = entry
        description = self.description
        if self.command_profile_field and command_profiles:
            description = (
                f"{description} Allowed "
                f"{self.command_profile_field} values: "
                f"{', '.join(command_profiles)}."
            )
        return _PromptTool(self.name, description, inputs)


class _PromptTool(Tool):
    skip_forward_signature_validation = True

    def __init__(self, name: str, description: str, inputs: dict[str, dict[str, Any]]):
        self.name = name
        self.description = description
        self.inputs = inputs
        self.output_type = "any"
        super().__init__()

    def forward(self, **kwargs):
        raise RuntimeError("Tool execution must go through Gate.invoke")


@dataclass(slots=True)
class ToolExecutionContext:
    run_id: str
    tool_call_id: str
    workspace_revision: str
    contract_profiles: Mapping[str, tuple[str, ...]]
    cancel_event: Event | None = None


class CodingToolset:
    def __init__(self, sandbox: WorkspaceSandbox):
        self.sandbox = sandbox
        self.specs = self._build_specs()

    def _build_specs(self) -> dict[str, ToolSpec]:
        sandbox = self.sandbox

        def list_files(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = ListFilesArgs.model_validate(args)
            root = sandbox.resolve_path(data.path)
            if root.is_file():
                candidates = [root]
            else:
                candidates = [path for path in root.rglob("*") if path.is_file()]
            results = []
            for path in candidates:
                relative = path.relative_to(sandbox.workspace_root).as_posix()
                if not fnmatch.fnmatch(path.name, data.pattern):
                    continue
                try:
                    sandbox.resolve_path(relative, must_exist=True)
                except SandboxError:
                    continue
                results.append(relative)
                if len(results) >= data.max_results:
                    break
            return {"files": sorted(results), "truncated": len(results) >= data.max_results}

        def read_file(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = ReadFileArgs.model_validate(args)
            path = sandbox.resolve_path(data.path, must_exist=True)
            if not path.is_file():
                raise SandboxError("NOT_A_FILE", f"Not a file: {data.path}")
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            start = data.start_line - 1
            selected = lines[start : start + data.max_lines]
            return {
                "path": data.path,
                "start_line": data.start_line,
                "end_line": start + len(selected),
                "total_lines": len(lines),
                "truncated": start + len(selected) < len(lines),
                "content": "\n".join(selected),
                "content_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
            }

        def search_code(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = SearchCodeArgs.model_validate(args)
            root = sandbox.resolve_path(data.path)
            pattern = re.compile(data.query)
            results = []
            candidates = [root] if root.is_file() else root.rglob("*")
            for path in candidates:
                if not path.is_file():
                    continue
                try:
                    path = sandbox.resolve_path(
                        path.relative_to(sandbox.workspace_root).as_posix(), must_exist=True
                    )
                except SandboxError:
                    continue
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except (UnicodeDecodeError, OSError):
                    continue
                for number, line in enumerate(lines, start=1):
                    if pattern.search(line):
                        results.append(
                            {
                                "path": path.relative_to(sandbox.workspace_root).as_posix(),
                                "line": number,
                                "text": line[:500],
                            }
                        )
                        if len(results) >= data.max_results:
                            return {"matches": results, "truncated": True}
            return {"matches": results, "truncated": False}

        def write_file(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = WriteFileArgs.model_validate(args)
            path = sandbox.resolve_path(data.path)
            old_hash = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
            atomic_write_bytes(path, data.content.encode("utf-8"))
            new_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            return {
                "path": data.path,
                "old_hash": old_hash,
                "new_hash": new_hash,
                "bytes": len(data.content.encode("utf-8")),
            }

        def replace_text(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = ReplaceTextArgs.model_validate(args)
            path = sandbox.resolve_path(data.path, must_exist=True)
            original = path.read_text(encoding="utf-8")
            occurrences = original.count(data.old)
            if occurrences != data.expected_occurrences:
                raise ValueError(
                    f"Expected {data.expected_occurrences} occurrences, found {occurrences}"
                )
            updated = original.replace(data.old, data.new)
            atomic_write_bytes(path, updated.encode("utf-8"))
            return {
                "path": data.path,
                "old_hash": hashlib.sha256(original.encode()).hexdigest(),
                "new_hash": hashlib.sha256(updated.encode()).hexdigest(),
                "replacements": occurrences,
            }

        def run_test(args: StrictArguments, context: ToolExecutionContext) -> dict[str, Any]:
            data = RunTestArgs.model_validate(args)
            result = sandbox.run_profile(
                data.profile,
                context.contract_profiles,
                cancel_event=context.cancel_event,
            )
            return self._command_dict(result)

        def final_answer(args: StrictArguments, _context: ToolExecutionContext) -> dict[str, Any]:
            data = FinalAnswerArgs.model_validate(args)
            return {"answer": data.answer}

        specs = [
            ToolSpec(
                "list_files",
                "List files inside the workspace. Paths outside the workspace are forbidden.",
                EffectKind.READ,
                ListFilesArgs,
                list_files,
                path_fields=("path",),
            ),
            ToolSpec(
                "read_file",
                "Read a UTF-8 text file inside the workspace.",
                EffectKind.READ,
                ReadFileArgs,
                read_file,
                path_fields=("path",),
            ),
            ToolSpec(
                "search_code",
                "Search UTF-8 files in the workspace using a regular expression.",
                EffectKind.READ,
                SearchCodeArgs,
                search_code,
                path_fields=("path",),
            ),
            ToolSpec(
                "write_file",
                "Write a complete file inside the workspace. Requires one-time approval.",
                EffectKind.WRITE,
                WriteFileArgs,
                write_file,
                path_fields=("path",),
            ),
            ToolSpec(
                "replace_text",
                "Replace exact text in a workspace file. Requires one-time approval.",
                EffectKind.WRITE,
                ReplaceTextArgs,
                replace_text,
                path_fields=("path",),
            ),
            ToolSpec(
                "run_test",
                "Run a test command profile explicitly configured by the task contract.",
                EffectKind.COMMAND,
                RunTestArgs,
                run_test,
                command_profile_field="profile",
            ),
            ToolSpec(
                "final_answer",
                "Submit the candidate final answer. The harness still performs completion checks.",
                EffectKind.CONTROL,
                FinalAnswerArgs,
                final_answer,
            ),
        ]
        return {spec.name: spec for spec in specs}

    @staticmethod
    def _command_dict(result: CommandResult) -> dict[str, Any]:
        return {
            "profile": result.profile,
            "argv": list(result.argv),
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": result.timed_out,
            "cancelled": result.cancelled,
            "truncated": result.truncated,
            "duration_ms": result.duration_ms,
        }

    def prompt_tools(self) -> list[Tool]:
        return [spec.prompt_tool() for spec in self.specs.values()]
