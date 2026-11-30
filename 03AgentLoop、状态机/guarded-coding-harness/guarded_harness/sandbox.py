from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Mapping


class SandboxError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class CommandResult:
    profile: str
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    truncated: bool = False
    duration_ms: int = 0


class WorkspaceSandbox:
    def __init__(
        self,
        workspace_root: Path,
        protected_paths: frozenset[str],
        timeout_seconds: float = 120.0,
        max_output_bytes: int = 200_000,
        allowed_env_names: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "TMPDIR", "PYTHONPATH"),
    ):
        self.workspace_root = workspace_root.resolve()
        self.protected_paths = protected_paths
        self.timeout_seconds = timeout_seconds
        self.max_output_bytes = max_output_bytes
        self.allowed_env_names = allowed_env_names

    def resolve_path(self, raw_path: str, *, must_exist: bool = False) -> Path:
        candidate = Path(raw_path)
        if candidate.is_absolute():
            resolved = candidate.resolve(strict=False)
        else:
            resolved = (self.workspace_root / candidate).resolve(strict=False)
        try:
            relative = resolved.relative_to(self.workspace_root)
        except ValueError as exc:
            raise SandboxError("PATH_ESCAPE", f"Path escapes workspace: {raw_path}") from exc
        if must_exist and not resolved.exists():
            raise SandboxError("PATH_NOT_FOUND", f"Path does not exist: {raw_path}")
        for protected in self.protected_paths:
            if relative == Path(protected) or Path(protected) in relative.parents:
                raise SandboxError("PROTECTED_PATH", f"Protected path: {raw_path}")
        return resolved

    def _environment(self) -> dict[str, str]:
        env: dict[str, str] = {}
        for name in self.allowed_env_names:
            value = os.environ.get(name)
            if value is not None:
                env[name] = value
        env.setdefault("PYTHONUNBUFFERED", "1")
        return env

    def run_profile(
        self,
        profile: str,
        profiles: Mapping[str, tuple[str, ...]],
        *,
        cancel_event: Event | None = None,
    ) -> CommandResult:
        if profile not in profiles:
            raise SandboxError("COMMAND_NOT_ALLOWED", f"Command profile is not configured: {profile}")
        argv = tuple(profiles[profile])
        return self.run_argv(argv, profile=profile, cancel_event=cancel_event)

    def run_argv(
        self,
        argv: tuple[str, ...],
        *,
        profile: str = "internal",
        cancel_event: Event | None = None,
    ) -> CommandResult:
        if not argv or any(not isinstance(item, str) or "\x00" in item for item in argv):
            raise SandboxError("INVALID_COMMAND", "Command profile has invalid argv")
        started = time.monotonic()
        process = subprocess.Popen(
            argv,
            cwd=self.workspace_root,
            env=self._environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        timed_out = False
        cancelled = False
        try:
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    self._kill_group(process)
                    break
                if time.monotonic() - started > self.timeout_seconds:
                    timed_out = True
                    self._kill_group(process)
                    break
                time.sleep(0.02)
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self._kill_group(process)
            stdout, stderr = process.communicate()
        max_bytes = self.max_output_bytes
        combined_size = len(stdout) + len(stderr)
        stdout = stdout[:max_bytes]
        remaining = max(0, max_bytes - len(stdout))
        stderr = stderr[:remaining]
        return CommandResult(
            profile=profile,
            argv=argv,
            returncode=process.returncode if process.returncode is not None else -1,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
            timed_out=timed_out,
            cancelled=cancelled,
            truncated=combined_size > max_bytes,
            duration_ms=round((time.monotonic() - started) * 1000),
        )

    @staticmethod
    def _kill_group(process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
