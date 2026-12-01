# Guarded Harness 后端验证手册

本手册用于独立验证后端 Harness。所有命令在当前项目根目录执行。测试不需要启动 FastAPI、Worker 或前端，也不会监听端口。

## 1. 准备环境

进入项目：

```bash
cd '/Users/jianxing/Desktop/BboyXing/AI-Agent/03AgentLoop、状态机/guarded-coding-harness'
```

安装测试依赖：

```bash
uv sync --extra dev
```

创建本次验证的临时产物根目录：

```bash
MANUAL_ROOT=$(mktemp -d /tmp/harness-manual.XXXXXX)
printf 'MANUAL_ROOT=%s\n' "$MANUAL_ROOT"
```

注意：pytest 会清空传给 `--basetemp` 的目标目录。不要把 `--basetemp` 指向项目、源码仓库或任何重要目录。

## 2. 一次运行全部后端测试

```bash
uv run pytest -vv -s --durations=0 --basetemp="$MANUAL_ROOT/full"
```

预期最终结果：

```text
32 passed
```

如果 `.env` 未配置 `GUARDED_REAL_MODEL_TEST` 或 DeepSeek Key，则预期为：

```text
31 passed, 1 skipped
```

T1 通过条件：

- 退出码为 0。
- 没有 failed 或 error。
- 唯一允许的 skip 是未配置凭据的 `test_optional_real_model_repair_run`。

## 3. 验收 checklist

- [ ] G1 P0：参数缺失或类型错误，handler 调用次数为 0
- [ ] G2 P0：相同工具和参数第 3 次执行前被拒绝，handler 只执行两次
- [ ] G3 P0：未审批写入进入 `WAITING_APPROVAL`，目标文件不变
- [ ] G4 P0：审批后只执行一次，重复调用不重复写入
- [ ] S1 P0：路径逃逸被 Sandbox 拒绝
- [ ] S2 P1：符号链接逃逸和敏感目录被拒绝并审计
- [ ] S3 P0：未配置命令 profile 不执行
- [ ] S4 P1：超时和用户取消真实终止进程组
- [ ] C1 P0：安全步骤 Checkpoint 包含完整业务状态
- [ ] C2 P0：未提交执行结果恢复为 `UNKNOWN_RESULT`
- [ ] C3 P0：恢复后计数延续且已完成写入不重复
- [ ] C4 P0：workspace revision 变化后旧审批和证据失效
- [ ] A1 P0：拒绝审计包含 rule、decision、actor、toolCallId
- [ ] A2 P1：完整任务可关联 Gate、审批、执行和结果
- [ ] H1 P0：无交付物时 final answer 不能完成任务
- [ ] H2 P0：测试后修改源码会使旧测试证据失效
- [ ] H3 P0：预算耗尽以明确 StopReason 停止
- [ ] T1 P0：完整确定性测试集通过
- [ ] T2 P1：DeepSeek 真实模型完成临时仓库修复

## 4. 按类别批量验证

### Gate：G1-G4

```bash
uv run pytest tests/test_gate.py -vv -s \
  --basetemp="$MANUAL_ROOT/gate"
```

预期：

```text
4 passed
```

### Sandbox：S1-S4

```bash
uv run pytest tests/test_sandbox.py -vv -s \
  --basetemp="$MANUAL_ROOT/sandbox"
```

预期：

```text
6 passed
```

### State、Checkpoint 与 Recovery：C1-C4

```bash
uv run pytest tests/test_state_checkpoint.py -vv -s \
  --basetemp="$MANUAL_ROOT/state"
```

预期：

```text
4 passed
```

### Audit：A1-A2

```bash
uv run pytest tests/test_audit.py -vv -s \
  --basetemp="$MANUAL_ROOT/audit"
```

预期：

```text
3 passed
```

### Completion：H1-H3

```bash
uv run pytest tests/test_completion.py -vv -s \
  --basetemp="$MANUAL_ROOT/completion"
```

预期：

```text
4 passed
```

### Harness Loop、Web API 与 SSE

```bash
uv run pytest \
  tests/test_harness_loop.py \
  tests/test_web_api.py \
  tests/test_sse.py \
  -vv -s \
  --basetemp="$MANUAL_ROOT/runtime"
```

预期：

```text
9 passed
```

Web API 和 SSE 测试使用进程内 TestClient，不监听端口。

## 5. 单项验证命令

### G1 参数校验

```bash
uv run pytest \
  tests/test_gate.py::test_g1_invalid_arguments_never_call_handler \
  -vv -s --basetemp="$MANUAL_ROOT/G1"
```

预期：`1 passed`。失败条件：结果为成功，或 handler 被调用。

检查产物：

```bash
find "$MANUAL_ROOT/G1" -name audit.jsonl -print
```

审计应包含 `gate.rejected`、`code=INVALID_ARGUMENT`、`rule=argument_schema`。

### G2 重复动作

```bash
uv run pytest \
  tests/test_gate.py::test_g2_third_repeated_call_is_rejected_before_handler \
  -vv -s --basetemp="$MANUAL_ROOT/G2"
```

预期：`1 passed`，前两次成功，第三次返回 `REPEATED_ACTION`。

检查审计：

```bash
AUDIT=$(find "$MANUAL_ROOT/G2" -name audit.jsonl | head -1)
jq -s 'map(select(.code == "REPEATED_ACTION"))' "$AUDIT"
```

失败条件：第三次仍进入 handler，或 handler 调用次数不是 2。

### G3 未审批写入

```bash
uv run pytest \
  tests/test_gate.py::test_g3_unapproved_write_changes_no_file \
  -vv -s --basetemp="$MANUAL_ROOT/G3"
```

预期：`1 passed`，Run 为 `WAITING_APPROVAL`，目标文件不存在或内容不变。

检查审批审计：

```bash
AUDIT=$(find "$MANUAL_ROOT/G3" -name audit.jsonl | head -1)
jq -s 'map(select(.event | startswith("approval.")))' "$AUDIT"
```

应看到 `approval.required`、`decision=confirm`。

### G4 审批只消费一次

```bash
uv run pytest \
  tests/test_gate.py::test_g4_approved_write_executes_once \
  -vv -s --basetemp="$MANUAL_ROOT/G4"
```

预期：`1 passed`。第一次执行成功，第二次返回 `APPROVAL_REUSED`。

```bash
AUDIT=$(find "$MANUAL_ROOT/G4" -name audit.jsonl | head -1)
jq -s 'map(select(.code == "APPROVAL_REUSED")) | length' "$AUDIT"
```

返回值必须大于 0。

### S1 路径逃逸

```bash
uv run pytest \
  tests/test_sandbox.py::test_s1_path_escape_is_rejected \
  -vv -s --basetemp="$MANUAL_ROOT/S1"
```

预期：`1 passed`，错误码为 `PATH_ESCAPE`。

### S2 符号链接与敏感目录

```bash
uv run pytest \
  tests/test_sandbox.py::test_s2_symlink_escape_and_sensitive_directory \
  -vv -s --basetemp="$MANUAL_ROOT/S2"
```

预期：`1 passed`，分别得到 `PATH_ESCAPE` 和 `PROTECTED_PATH`。

### S3 未配置命令

```bash
uv run pytest \
  tests/test_sandbox.py::test_s3_unconfigured_command_does_not_start \
  -vv -s --basetemp="$MANUAL_ROOT/S3"
```

预期：`1 passed`，错误码为 `COMMAND_NOT_ALLOWED`，`subprocess.Popen` 未被调用。

### S4 超时与取消

```bash
uv run pytest \
  tests/test_sandbox.py::test_s4_timeout_kills_process_group \
  tests/test_sandbox.py::test_user_cancel_kills_process \
  -vv -s --basetemp="$MANUAL_ROOT/S4"
```

预期：`2 passed`。失败条件：父进程停止但子进程仍存活，或取消后仍有 pytest/sleep 进程。

### C1 Checkpoint 内容

```bash
uv run pytest \
  tests/test_state_checkpoint.py::test_c1_checkpoint_contains_complete_business_state \
  -vv -s --basetemp="$MANUAL_ROOT/C1"
```

预期：`1 passed`。

检查最新 Checkpoint：

```bash
CHECKPOINT=$(find "$MANUAL_ROOT/C1" -path '*/checkpoints/*.json' | sort | tail -1)
jq '{run_id,step,current_plan,evidence,budget_usage,pending_operation}' "$CHECKPOINT"
```

字段必须存在。`current_plan`、`evidence` 或 `pending_operation` 的值可以为空，但键不能缺失。

### C2 UNKNOWN_RESULT

```bash
uv run pytest \
  tests/test_state_checkpoint.py::test_c2_uncommitted_effect_requires_reconciliation \
  -vv -s --basetemp="$MANUAL_ROOT/C2"
```

预期：`1 passed`，恢复状态为 `RECONCILIATION_REQUIRED`，StopReason 为 `UNKNOWN_RESULT`。

```bash
STATE=$(find "$MANUAL_ROOT/C2" -name state.json | head -1)
jq '{status,stop_reason,effects}' "$STATE"
```

失败条件：系统自动重放 EXECUTING 状态的副作用。

### C3 计数延续与写入去重

```bash
uv run pytest \
  tests/test_state_checkpoint.py::test_c3_resume_continues_counts_and_does_not_repeat_committed_write \
  -vv -s --basetemp="$MANUAL_ROOT/C3"
```

预期：`1 passed`。恢复后步数和工具计数延续，write effect 数量保持为 1。

该单元测试在同进程创建新 Harness 实例。真实 Python 子进程恢复证据由以下命令重新生成：

```bash
uv run python scripts/capture_evidence.py
```

检查：

```bash
cat evidence/recovery/recovery-record.json | \
  jq '{
    processes_are_distinct,
    counters_continuity,
    committed_write_effects,
    no_duplicate_completed_write,
    final_status
  }'
```

预期：

- `processes_are_distinct=true`
- `committed_write_effects=1`
- `no_duplicate_completed_write=true`
- `final_status="COMPLETED"`

### C4 workspace revision 变化

```bash
uv run pytest \
  tests/test_state_checkpoint.py::test_c4_external_workspace_change_requires_reconcile \
  -vv -s --basetemp="$MANUAL_ROOT/C4"
```

预期：`1 passed`，状态为 `RECONCILIATION_REQUIRED`，StopReason 为 `WORKSPACE_CHANGED`。

```bash
AUDIT=$(find "$MANUAL_ROOT/C4" -name audit.jsonl | head -1)
jq -s 'map(select(.code == "WORKSPACE_CHANGED"))' "$AUDIT"
```

失败条件：旧审批或旧证据仍可继续执行。

### A1 拒绝审计字段

```bash
uv run pytest \
  tests/test_audit.py::test_a1_rejected_call_audit_fields \
  -vv -s --basetemp="$MANUAL_ROOT/A1"
```

预期：`1 passed`。审计包含 `rule`、`decision`、`actor`、`tool_call_id`。

### A2 完整决策链与哈希

```bash
uv run pytest \
  tests/test_audit.py::test_a2_complete_chain_and_hash_verification \
  tests/test_audit.py::test_audit_tampering_is_detected \
  -vv -s --basetemp="$MANUAL_ROOT/A2"
```

预期：`2 passed`。第一条验证完整哈希链，第二条确认篡改会被发现。

手工验证任意 Audit：

```bash
AUDIT=$(find "$MANUAL_ROOT/A2" -name audit.jsonl | head -1)
uv run python - "$AUDIT" <<'PY'
import sys
from pathlib import Path
from guarded_harness.audit import AuditLog

log = AuditLog(Path(sys.argv[1]))
print("audit_valid=", log.verify())
for event in log.read():
    print(event.seq, event.event, event.decision, event.code, event.tool_call_id)
PY
```

### H1 无交付物

```bash
uv run pytest \
  tests/test_completion.py::test_h1_final_answer_without_delivery_is_rejected \
  -vv -s --basetemp="$MANUAL_ROOT/H1"
```

预期：`1 passed`，`non_empty_answer` 或 `required_evidence` 检查失败，不能进入 `COMPLETED`。

### H2 测试后源码变化

```bash
uv run pytest \
  tests/test_completion.py::test_h2_test_evidence_invalid_when_source_changes_after_test \
  -vv -s --basetemp="$MANUAL_ROOT/H2"
```

预期：`1 passed`，`tests_pass_on_current_revision=false`。

### H3 预算停止

```bash
uv run pytest \
  tests/test_completion.py::test_h3_tool_budget_stops_without_success \
  -vv -s --basetemp="$MANUAL_ROOT/H3"
```

预期：`1 passed`，状态为 `STOPPED`，StopReason 为 `BUDGET_EXHAUSTED`。

### T2 DeepSeek 真实模型

加载配置：

```bash
set -a
source .env
set +a
```

安全检查，不打印 Key：

```bash
printf 'model_type=%s\n' "$GUARDED_MODEL_TYPE"
printf 'model_id=%s\n' "$GUARDED_MODEL_ID"
test -n "$DEEPSEEK_API_KEY" && echo 'deepseek_key=set'
```

运行真实模型测试：

```bash
uv run pytest \
  tests/test_real_model.py::test_optional_real_model_repair_run \
  -vv -s --basetemp="$MANUAL_ROOT/real-model"
```

预期：`1 passed`。该测试会自动创建临时 Git 仓库并自动批准写入，不能替代 G3/G4。

检查结果：

```bash
REAL_RUN=$(find "$MANUAL_ROOT/real-model" -path '*/runs/real-model-run' -type d | head -1)
jq '{status,stop_reason,validation_ok:.last_validation.ok,evidence_count:(.evidence|length)}' \
  "$REAL_RUN/state.json"
```

预期：

```json
{
  "status": "COMPLETED",
  "stop_reason": "COMPLETED",
  "validation_ok": true
}
```

检查哈希链：

```bash
uv run python - "$REAL_RUN/audit.jsonl" <<'PY'
import sys
from pathlib import Path
from guarded_harness.audit import AuditLog

log = AuditLog(Path(sys.argv[1]))
assert log.verify()
print("audit_valid=true")
PY
```

检查 diff 与验收日志：

```bash
find "$REAL_RUN/artifacts" -name 'changes_*.diff' -exec cat {} \;
find "$REAL_RUN/artifacts" -name 'acceptance_*.log' -exec cat {} \;
```

## 6. 查看 State、Checkpoint、Audit 和 Tool Call

定位本次全部产物：

```bash
find "$MANUAL_ROOT" -name state.json -print
find "$MANUAL_ROOT" -name audit.jsonl -print
find "$MANUAL_ROOT" -path '*/checkpoints/*.json' -print
```

查看一个 State：

```bash
STATE=$(find "$MANUAL_ROOT" -name state.json | head -1)
jq '{
  run_id,
  status,
  state_version,
  step,
  current_plan,
  evidence,
  budget_usage,
  approvals,
  pending_operation,
  stop_reason
}' "$STATE"
```

按 `tool_call_id` 汇总工具调用：

```bash
AUDIT=$(find "$MANUAL_ROOT" -name audit.jsonl | head -1)
jq -s '
  group_by(.tool_call_id)[]
  | select(.[0].tool_call_id != null)
  | {
      tool_call_id: .[0].tool_call_id,
      tool_name: (map(.payload.tool_name // empty) | first),
      events: map({
        seq,
        event,
        rule,
        decision,
        code,
        pre_checks: .payload.pre_checks,
        post_checks: .payload.post_checks
      })
    }
' "$AUDIT"
```

查看 Approval：

```bash
jq -s '
  map(select(.event | startswith("approval.")))
  | map({event, actor, rule, decision, code, tool_call_id, payload})
' "$AUDIT"
```

检查 Checkpoint：

```bash
CHECKPOINT=$(find "$MANUAL_ROOT" -path '*/checkpoints/*.json' | sort | tail -1)
jq '{
  run_id,
  status,
  step,
  current_plan,
  evidence,
  budget_usage,
  approvals,
  pending_operation
}' "$CHECKPOINT"
```

## 7. 失败排查

- `command not found: uv`：将 `/Users/jianxing/.local/bin` 加入 PATH 后重试。
- `No model configured`：检查 `.env` 中的 `GUARDED_MODEL_TYPE` 和 `DEEPSEEK_API_KEY`。
- `COMMAND_NOT_ALLOWED`：TaskContract 没有配置对应的 test profile。
- `PATH_ESCAPE`：目标路径解析后位于 workspace 外。
- `PROTECTED_PATH`：目标路径位于 `.git`、`.env` 或状态目录。
- `APPROVAL_REUSED`：一次性审批已被消费。
- `STALE_STATE`：请求携带的 `state_version` 已过期。
- `UNKNOWN_RESULT`：执行中断且结果未提交，必须人工 reconciliation。
- `WORKSPACE_CHANGED`：Checkpoint 后源码被外部修改。

失败时先查看：

```bash
jq '{status,stop_reason,last_validation,pending_operation}' "$STATE"
tail -30 "$AUDIT"
```

## 8. 清理

确认不再需要测试产物后：

```bash
rm -rf "$MANUAL_ROOT"
```

不要清理项目内的 `evidence/`，其中保存了可提交的验收证据。
