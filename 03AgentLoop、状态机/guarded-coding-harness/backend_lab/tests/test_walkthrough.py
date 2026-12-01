from __future__ import annotations

from pathlib import Path

import pytest

from backend_lab.lab import LabError
from backend_lab.walkthrough import (
    run_next_step,
    start_walkthrough,
    walkthrough_status,
)


def test_walkthrough_runs_one_explained_step_at_a_time(tmp_path: Path):
    progress = start_walkthrough(tmp_path)
    assert progress == {"next_index": 0, "completed": []}

    status = walkthrough_status(tmp_path)
    assert status[0]["id"] == "G1"
    assert status[0]["completed"] is False

    result = run_next_step(tmp_path)
    assert result["acceptance_id"] == "G1"
    assert result["next"] == "G2"
    assert result["what_to_observe"]
    assert "G1" in result["comparison"]
    assert (tmp_path / "g1" / "happy" / "metrics.json").exists()
    assert (tmp_path / "g1" / "error" / "metrics.json").exists()

    status = walkthrough_status(tmp_path)
    assert status[0]["completed"] is True
    assert status[1]["completed"] is False
    assert status[1]["id"] == "G2"


def test_walkthrough_rejects_steps_after_completion(tmp_path: Path, monkeypatch):
    start_walkthrough(tmp_path)
    monkeypatch.setattr(
        "backend_lab.walkthrough.STEPS",
        (
            {
                "id": "G1",
                "scenario": "g1",
                "story": "single test step",
            },
        ),
    )
    run_next_step(tmp_path)
    with pytest.raises(LabError, match="already complete"):
        run_next_step(tmp_path)
