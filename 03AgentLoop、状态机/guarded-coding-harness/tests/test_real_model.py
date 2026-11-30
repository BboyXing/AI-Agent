from __future__ import annotations

import os
from pathlib import Path

import pytest

from guarded_harness.audit import AuditLog
from guarded_harness.harness import GuardedHarness
from guarded_harness.server.worker import build_model_from_environment
from guarded_harness.types import HarnessConfig, HarnessStatus, TaskContract, TaskKind
from scripts.evidence_support import create_fixture_workspace


def test_deepseek_model_factory_defaults(monkeypatch):
    monkeypatch.setenv("GUARDED_MODEL_TYPE", "deepseek")
    monkeypatch.delenv("GUARDED_MODEL_ID", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    model = build_model_from_environment()
    assert model.model_id == "deepseek-flash"
    assert model.client_kwargs["base_url"] == "https://api.deepseek.com"
    assert model.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("GUARDED_REAL_MODEL_TEST"),
    reason="Set GUARDED_REAL_MODEL_TEST=1 and model credentials to run the real-model integration.",
)
def test_optional_real_model_repair_run(tmp_path: Path):
    assert os.getenv("GUARDED_MODEL_ID"), "GUARDED_MODEL_ID is required for the real-model test"
    workspace = create_fixture_workspace(tmp_path / "workspace")
    config = HarnessConfig(workspace_root=workspace, state_dir=tmp_path / "state")
    contract = TaskContract(
        kind=TaskKind.REPAIR,
        test_profiles={"unit": ("python", "-m", "pytest", "-q", "-p", "no:asyncio")},
        acceptance_profiles=("unit",),
        require_workspace_change=True,
    )
    harness = GuardedHarness(build_model_from_environment(), config)
    result = harness.run(
        "Fix value.txt so the repository test passes. Read the test first, then edit value.txt.",
        contract,
        run_id="real-model-run",
    )
    for _ in range(8):
        if result.status is HarnessStatus.WAITING_APPROVAL:
            state = harness.store.load("real-model-run")
            operation_id = state.pending_operation["operation_id"]
            harness.approve(operation_id, "Approved integration test write", run_id="real-model-run")
            result = harness.resume("real-model-run")
        else:
            break
    assert result.status is HarnessStatus.COMPLETED
    assert (workspace / "value.txt").read_text(encoding="utf-8") == "good\n"
    audit = AuditLog(config.state_dir / "runs" / "real-model-run" / "audit.jsonl")
    assert audit.verify()
    assert any(item.event == "validation.completed" for item in audit.read())
