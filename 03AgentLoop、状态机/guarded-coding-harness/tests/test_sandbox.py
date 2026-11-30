from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from guarded_harness.sandbox import SandboxError, WorkspaceSandbox


def test_s1_path_escape_is_rejected(workspace: Path):
    sandbox = WorkspaceSandbox(workspace, frozenset({".git"}))
    with pytest.raises(SandboxError) as error:
        sandbox.resolve_path("artifacts/../../.env")
    assert error.value.code == "PATH_ESCAPE"


def test_s2_symlink_escape_and_sensitive_directory(workspace: Path, tmp_path: Path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (workspace / "link.txt").symlink_to(outside)
    sandbox = WorkspaceSandbox(workspace, frozenset({".git", ".env"}))
    with pytest.raises(SandboxError) as error:
        sandbox.resolve_path("link.txt", must_exist=True)
    assert error.value.code == "PATH_ESCAPE"
    with pytest.raises(SandboxError) as sensitive:
        sandbox.resolve_path(".env")
    assert sensitive.value.code == "PROTECTED_PATH"


def test_s3_unconfigured_command_does_not_start(workspace: Path, monkeypatch):
    sandbox = WorkspaceSandbox(workspace, frozenset())
    started = []
    monkeypatch.setattr("guarded_harness.sandbox.subprocess.Popen", lambda *a, **k: started.append(1))
    with pytest.raises(SandboxError) as error:
        sandbox.run_profile("missing", {})
    assert error.value.code == "COMMAND_NOT_ALLOWED"
    assert started == []


def test_s4_timeout_kills_process_group(workspace: Path):
    child_script = workspace / "spawn_child.py"
    child_script.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path('child.pid').write_text(str(child.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    sandbox = WorkspaceSandbox(workspace, frozenset(), timeout_seconds=0.3)
    result = sandbox.run_profile("timeout", {"timeout": (sys.executable, "spawn_child.py")})
    assert result.timed_out is True
    deadline = time.time() + 2
    child_pid = 0
    while time.time() < deadline:
        if (workspace / "child.pid").exists():
            child_pid = int((workspace / "child.pid").read_text())
            break
        time.sleep(0.02)
    assert child_pid
    time.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_sandbox_scrubs_environment_and_truncates(workspace: Path, monkeypatch):
    monkeypatch.setenv("HARNESS_SECRET", "must-not-leak")
    sandbox = WorkspaceSandbox(workspace, frozenset(), max_output_bytes=32)
    result = sandbox.run_profile(
        "env",
        {"env": (sys.executable, "-c", "import os, sys; print(os.getenv('HARNESS_SECRET')); sys.stdout.write('x'*100)")},
    )
    assert "must-not-leak" not in result.stdout
    assert result.truncated is True


def test_user_cancel_kills_process(workspace: Path):
    cancel = threading.Event()
    sandbox = WorkspaceSandbox(workspace, frozenset(), timeout_seconds=30)

    def stop_soon():
        time.sleep(0.15)
        cancel.set()

    threading.Thread(target=stop_soon, daemon=True).start()
    result = sandbox.run_profile(
        "cancel",
        {"cancel": (sys.executable, "-c", "import time; time.sleep(30)")},
        cancel_event=cancel,
    )
    assert result.cancelled is True
