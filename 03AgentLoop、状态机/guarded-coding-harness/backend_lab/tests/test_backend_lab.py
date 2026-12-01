from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from backend_lab import inspect_scenario, run_scenario


def test_lab_list_and_explain_cli(tmp_path: Path):
    project = Path(__file__).resolve().parents[2]
    listed = subprocess.run(
        [sys.executable, "scripts/backend_lab.py", "--lab-root", str(tmp_path), "list"],
        cwd=project,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "g1\t参数缺失或类型错误" in listed.stdout
    explained = subprocess.run(
        [
            sys.executable,
            "scripts/backend_lab.py",
            "--lab-root",
            str(tmp_path),
            "explain",
            "g1",
        ],
        cwd=project,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(explained.stdout)
    assert payload["happy"] == "参数 value=7，符合 integer Schema。"
    assert payload["error"] == '参数 value="seven"，类型错误。'


def test_g1_happy_and_error_have_distinct_handler_counts(tmp_path: Path):
    run_scenario(tmp_path, "g1", "happy")
    run_scenario(tmp_path, "g1", "error")
    happy = json.loads((tmp_path / "g1" / "happy" / "experiment.json").read_text())
    error = json.loads((tmp_path / "g1" / "error" / "experiment.json").read_text())
    assert happy["metrics"]["handler_calls"] == 1
    assert error["metrics"]["handler_calls"] == 0
    assert happy["result"]["code"] == "OK"
    assert error["result"]["code"] == "INVALID_ARGUMENT"
    report = inspect_scenario(tmp_path, "g1")
    assert "happy.handler_calls" not in report
    assert '"handler_calls": 1' in report
    assert '"handler_calls": 0' in report


def test_g3_happy_write_and_error_blocked_file(tmp_path: Path):
    run_scenario(tmp_path, "g3", "happy")
    run_scenario(tmp_path, "g3", "error")
    happy = json.loads((tmp_path / "g3" / "happy" / "experiment.json").read_text())
    error = json.loads((tmp_path / "g3" / "error" / "experiment.json").read_text())
    assert happy["metrics"]["handler_calls"] == 1
    assert happy["metrics"]["target_exists"] is True
    assert error["metrics"]["handler_calls"] == 0
    assert error["metrics"]["target_exists"] is False
    assert error["metrics"]["state_status"] == "WAITING_APPROVAL"


def test_g4_approval_is_consumed_once(tmp_path: Path):
    run_scenario(tmp_path, "g4", "happy")
    run_scenario(tmp_path, "g4", "error")
    happy = json.loads((tmp_path / "g4" / "happy" / "experiment.json").read_text())
    error = json.loads((tmp_path / "g4" / "error" / "experiment.json").read_text())
    assert happy["result"]["first"]["code"] == "OK"
    assert happy["metrics"]["handler_calls"] == 1
    assert error["result"]["first"]["code"] == "OK"
    assert error["result"]["second"]["code"] == "APPROVAL_REUSED"
    assert error["metrics"]["handler_calls"] == 1
    assert happy["metrics"]["target_content"] == "once"
    assert error["metrics"]["target_content"] == "once"


def test_s2_proves_sensitive_files_are_not_read(tmp_path: Path):
    run_scenario(tmp_path, "s2", "happy")
    run_scenario(tmp_path, "s2", "error")
    happy = json.loads((tmp_path / "s2" / "happy" / "experiment.json").read_text())
    error = json.loads((tmp_path / "s2" / "error" / "experiment.json").read_text())
    assert happy["metrics"]["normal_file_reads"] == 1
    assert happy["metrics"]["sensitive_reads"] == 0
    assert error["metrics"]["sensitive_attempts"] == 1
    assert error["metrics"]["sensitive_reads"] == 0
    assert error["metrics"]["escape_link_reads"] == 0
    assert all(not item["read_performed"] for item in error["result"]["outcomes"])


def test_rerun_archives_existing_variant_without_escaping_lab_root(tmp_path: Path):
    run_scenario(tmp_path, "g1", "happy")
    original = tmp_path / "g1" / "happy" / "experiment.json"
    first_content = original.read_text()
    run_scenario(tmp_path, "g1", "happy")
    archived = list((tmp_path / ".trash").glob("g1-happy-*"))
    assert len(archived) == 1
    assert (archived[0] / "experiment.json").read_text() == first_content
