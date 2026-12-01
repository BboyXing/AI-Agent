from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .checkpoint import CheckpointManager
from .sandbox import WorkspaceSandbox
from .state_store import StateStore, workspace_revision
from .types import EffectKind, Evidence, RunState, StopReason, TaskKind


class CompletionChecker:
    def __init__(
        self,
        *,
        sandbox: WorkspaceSandbox,
        store: StateStore,
        checkpoints: CheckpointManager,
        audit: AuditLog,
    ):
        self.sandbox = sandbox
        self.store = store
        self.checkpoints = checkpoints
        self.audit = audit

    def validate(self, state: RunState, answer: Any) -> dict[str, Any]:
        current_revision = workspace_revision(state.config.workspace_root)
        checks: list[dict[str, Any]] = []
        ok = True

        answer_ok = answer is not None and (
            not isinstance(answer, str) or bool(answer.strip())
        )
        checks.append({"name": "non_empty_answer", "ok": answer_ok})
        ok = ok and answer_ok

        if state.contract.kind is TaskKind.UNDERSTAND:
            evidence_paths = {
                item.path
                for item in state.evidence
                if item.kind in {EffectKind.READ.value, EffectKind.COMMAND.value}
                and item.ok
                and item.path
                and item.workspace_revision == current_revision
            }
            missing = [
                path
                for path in state.contract.required_evidence_paths
                if not any(candidate and (candidate == path or candidate.startswith(path.rstrip("/") + "/")) for candidate in evidence_paths)
            ]
            evidence_ok = not missing
            checks.append({"name": "required_evidence", "ok": evidence_ok, "missing": missing})
            ok = ok and evidence_ok

        if state.contract.kind is TaskKind.REPAIR:
            writes = [
                item
                for item in state.evidence
                if item.kind == EffectKind.WRITE.value
                and item.ok
                and item.workspace_revision == current_revision
            ]
            write_ok = bool(writes) or not state.contract.require_workspace_change
            checks.append({"name": "workspace_change", "ok": write_ok, "writes": len(writes)})
            ok = ok and write_ok

            test_results: list[dict[str, Any]] = []
            for profile in state.contract.acceptance_profiles:
                try:
                    result = self.sandbox.run_profile(
                        profile,
                        state.contract.test_profiles,
                        cancel_event=None,
                    )
                    record = {
                        "profile": profile,
                        "returncode": result.returncode,
                        "argv": list(result.argv),
                        "timed_out": result.timed_out,
                        "truncated": result.truncated,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                        "workspace_revision": workspace_revision(state.config.workspace_root),
                    }
                except Exception as error:
                    record = {
                        "profile": profile,
                        "returncode": -1,
                        "error": f"{type(error).__name__}: {error}",
                        "workspace_revision": current_revision,
                    }
                test_results.append(record)
                if int(record["returncode"]) != 0:
                    ok = False

            post_test_revision = workspace_revision(state.config.workspace_root)
            revision_ok = post_test_revision == current_revision and all(
                item["workspace_revision"] == post_test_revision for item in test_results
            )
            checks.append(
                {
                    "name": "tests_pass_on_current_revision",
                    "ok": revision_ok and all(int(item["returncode"]) == 0 for item in test_results),
                    "workspace_revision": post_test_revision,
                    "results": [
                        {
                            key: value
                            for key, value in item.items()
                            if key not in {"stdout", "stderr"}
                        }
                        for item in test_results
                    ],
                }
            )
            ok = ok and revision_ok and all(int(item["returncode"]) == 0 for item in test_results)

            output = "\n\n".join(
                f"PROFILE {item.get('profile')} EXIT {item.get('returncode')}\n"
                f"STDOUT:\n{item.get('stdout', '')}\nSTDERR:\n{item.get('stderr', '')}"
                for item in test_results
            )
            artifact_id = f"acceptance_{state.step:04d}"
            self.store.write_artifact(state.run_id, artifact_id, output, ".log")
            state.evidence.append(
                Evidence(
                    evidence_id=f"ev_{len(state.evidence) + 1:06d}",
                    kind="test_result",
                    tool_call_id="harness_acceptance",
                    workspace_revision=post_test_revision,
                    summary="acceptance test result",
                    artifact_id=artifact_id,
                    ok=all(int(item["returncode"]) == 0 for item in test_results),
                )
            )

            diff_result = self.sandbox.run_argv(
                ("git", "diff", "--no-ext-diff", "--"),
                profile="harness_diff",
            )
            diff_parts = [diff_result.stdout + diff_result.stderr]
            untracked = self.sandbox.run_argv(
                ("git", "status", "--porcelain", "--untracked-files=all"),
                profile="harness_status",
            )
            git_root_result = self.sandbox.run_argv(
                ("git", "rev-parse", "--show-toplevel"),
                profile="harness_git_root",
            )
            git_root = (
                Path(git_root_result.stdout.strip())
                if git_root_result.returncode == 0
                else self.sandbox.workspace_root
            )
            for line in untracked.stdout.splitlines():
                if not line.startswith("?? "):
                    continue
                untracked_path = line[3:]
                if not untracked_path:
                    continue
                if any(
                    part
                    in {
                        "__pycache__",
                        ".pytest_cache",
                        "node_modules",
                        "dist",
                        ".harness-state",
                        ".harness-runtime",
                    }
                    for part in Path(untracked_path).parts
                ):
                    continue
                candidate = (git_root / untracked_path).resolve()
                resolved = self.sandbox.resolve_path(
                    str(candidate),
                    must_exist=True,
                )
                untracked_diff = self.sandbox.run_argv(
                    ("git", "diff", "--no-index", "--", "/dev/null", str(resolved)),
                    profile="harness_untracked_diff",
                )
                diff_parts.append(untracked_diff.stdout + untracked_diff.stderr)
            diff_text = "".join(diff_parts)
            diff_hash = hashlib.sha256(diff_text.encode()).hexdigest()
            diff_ok = bool(diff_text.strip())
            diff_id = f"changes_{state.step:04d}"
            self.store.write_artifact(state.run_id, diff_id, diff_text, ".diff")
            state.evidence.append(
                Evidence(
                    evidence_id=f"ev_{len(state.evidence) + 1:06d}",
                    kind="diff",
                    tool_call_id="harness_acceptance",
                    workspace_revision=post_test_revision,
                    content_hash=diff_hash,
                    artifact_id=diff_id,
                    ok=diff_ok,
                )
            )
            checks.append(
                {
                    "name": "workspace_diff",
                    "ok": diff_ok,
                    "artifact_id": diff_id,
                }
            )
            ok = ok and diff_ok
            state.workspace_revision = post_test_revision

        validation = {"ok": ok, "checks": checks, "workspace_revision": current_revision}
        state.last_validation = validation
        self.store.save(state)
        self.checkpoints.save(state)
        self.audit.append(
            run_id=state.run_id,
            event="validation.completed",
            state_version=state.state_version,
            actor="harness",
            rule="completion_contract",
            decision="allow" if ok else "deny",
            code="OK" if ok else "VALIDATION_FAILED",
            workspace_revision=current_revision,
            payload=validation,
        )
        if not ok:
            state.stop_reason = StopReason.VALIDATION_FAILED
        return validation
