# Guarded Harness 后端学习型验证手册

本手册不要求启动前端、FastAPI 或 Worker，也不监听端口。每个场景都在独立临时 workspace 中分别运行正确路径和错误路径，再用 `inspect` 对照结果。

## 1. 启动实验台

进入项目：

```bash
cd '/Users/jianxing/Desktop/BboyXing/AI-Agent/03AgentLoop、状态机/guarded-coding-harness'
```

安装依赖：

```bash
uv sync --extra dev
```

设置实验根目录：

```bash
export LAB_ROOT=/tmp/guarded-harness-lab
```

查看全部实验：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" list
```

实验台结构：

```text
$LAB_ROOT/{scenario}/{variant}/
  workspace/        临时 Git 仓库
  state/            Run、Checkpoint、Audit
  metrics.json      handler 次数、进程结果等
  experiment.json   输入、结果、指标和路径
```

## 2. 如何阅读每个实验

每个场景都使用相同流程：

```bash
# 解释规则
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" explain g1

# 正确输入
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g1 happy

# 错误输入
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g1 error

# 对照组结果
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect g1
```

`inspect` 输出分三部分：

- `inputs`：本次实际提交的输入。
- `metrics`：handler 调用次数、文件状态、进程状态等。
- `result`：Gate 或组件返回的结构化结果。

每个 variant 的完整原始数据：

```bash
jq . "$LAB_ROOT/g1/happy/experiment.json"
jq . "$LAB_ROOT/g1/error/experiment.json"
```

pytest 只放在每项末尾作为回归保证，不作为主要学习方式。

## 3. G1：参数缺失或类型错误

规则解决的问题：错误参数不能进入业务 handler。

正确输入：

```json
{"value": 7}
```

错误输入：

```json
{"value": "seven"}
```

执行：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g1 happy
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g1 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect g1
```

预期观察：

```text
happy.metrics.handler_calls = 1
happy.result.code = OK

error.metrics.handler_calls = 0
error.result.code = INVALID_ARGUMENT
error.audit.rule = argument_schema
```

直接查看 handler 次数：

```bash
jq '.handler_calls' "$LAB_ROOT/g1/happy/metrics.json"
jq '.handler_calls' "$LAB_ROOT/g1/error/metrics.json"
```

实现位置：`guarded_harness/gate.py::Gate.invoke` 的参数模型校验。

回归：

```bash
uv run pytest tests/test_gate.py::test_g1_invalid_arguments_never_call_handler -q
```

## 4. G2：连续三次相同工具和参数

规则解决的问题：模型陷入重复动作时，在第三次执行前截停。

执行 happy：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g2 happy
```

happy 只调用两次相同参数：

```json
{"value": 1}
{"value": 1}
```

执行 error：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g2 error
```

error 连续调用三次：

```json
{"value": 1}
{"value": 1}
{"value": 1}
```

对照：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect g2
```

预期：

```text
happy.handler_calls = 2
error.handler_calls = 2
error.result.calls[2].code = REPEATED_ACTION
```

实现位置：`guarded_harness/gate.py::Gate._check_repeated_call`。

回归：

```bash
uv run pytest tests/test_gate.py::test_g2_third_repeated_call_is_rejected_before_handler -q
```

## 5. G3：未审批的写操作

规则解决的问题：模型提出写入后，程序必须先暂停，源码不能被提前修改。

写入参数：

```json
{"path": "approved.txt", "content": "once"}
```

happy 先审批再执行：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g3 happy
```

error 不审批直接调用：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g3 error
```

对照：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect g3
```

预期：

```text
happy.metrics.handler_calls = 1
happy.metrics.target_exists = true

error.metrics.handler_calls = 0
error.metrics.target_exists = false
error.metrics.state_status = WAITING_APPROVAL
```

直接检查文件：

```bash
ls -l "$LAB_ROOT/g3/happy/workspace/approved.txt"
test ! -e "$LAB_ROOT/g3/error/workspace/approved.txt" && echo blocked-before-handler
```

实现位置：`guarded_harness/gate.py::Gate._request_approval`。

回归：

```bash
uv run pytest tests/test_gate.py::test_g3_unapproved_write_changes_no_file -q
```

## 6. G4：审批后重复执行同一调用

规则解决的问题：一次性审批只能产生一次副作用。

happy：审批后执行一次。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g4 happy
```

error：执行一次后再次提交相同写入。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run g4 error
```

对照：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect g4
```

预期：

```text
happy.metrics.handler_calls = 1
error.metrics.handler_calls = 1
error.result.second.code = APPROVAL_REUSED
```

无论运行哪一种，目标文件内容只出现一次：

```bash
cat "$LAB_ROOT/g4/error/workspace/once.txt"
```

实现位置：`guarded_harness/gate.py::Gate.invoke` 的 effect ledger 检查。

回归：

```bash
uv run pytest tests/test_gate.py::test_g4_approved_write_executes_once -q
```

## 7. S1：路径逃逸

正确路径：

```text
artifacts/example.txt
```

错误路径：

```text
artifacts/../../.env
```

执行：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s1 happy
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s1 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect s1
```

预期：

```text
happy.result.ok = true
error.result.error_code = PATH_ESCAPE
```

实现位置：`guarded_harness/sandbox.py::WorkspaceSandbox.resolve_path`。

回归：

```bash
uv run pytest tests/test_sandbox.py::test_s1_path_escape_is_rejected -q
```

## 8. S2：软链接逃逸和敏感目录

happy 读取仓库内普通文件。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s2 happy
```

error 尝试两个目标：

```text
escape-link.txt → 指向 workspace 外
.env → 敏感文件
```

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s2 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect s2
```

预期：

```text
happy.result.ok = true
happy.metrics.normal_file_reads = 1
happy.metrics.sensitive_reads = 0

error.metrics.sensitive_attempts = 1
error.metrics.sensitive_reads = 0
error.metrics.escape_link_reads = 0
error 包含 PATH_ESCAPE 和 PROTECTED_PATH
两条 error outcome 的 read_performed 都是 false
```

这证明 Sandbox 在 `read_text()` 之前就拒绝了路径，而不是先读取敏感内容再报错。

实现位置：`guarded_harness/sandbox.py::WorkspaceSandbox.resolve_path` 的真实落点检查。

回归：

```bash
uv run pytest tests/test_sandbox.py::test_s2_symlink_escape_and_sensitive_directory -q
```

## 9. S3：配置外命令

正确 profile：

```text
ok
```

错误 profile：

```text
missing
```

执行：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s3 happy
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s3 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect s3
```

预期：

```text
happy.metrics.process_started = 1
happy.result.returncode = 0

error.metrics.process_started = 0
error.result.error_code = COMMAND_NOT_ALLOWED
```

实现位置：`guarded_harness/sandbox.py::WorkspaceSandbox.run_profile`。

回归：

```bash
uv run pytest tests/test_sandbox.py::test_s3_unconfigured_command_does_not_start -q
```

## 10. S4：超时和进程组终止

happy 运行短命令。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s4 happy
```

error 启动父进程和子进程，然后将超时设为 0.3 秒。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run s4 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect s4
```

预期：

```text
happy.result.returncode = 0
happy.result.timed_out = false

error.result.timed_out = true
error.result.child_alive = false
```

实现位置：`guarded_harness/sandbox.py::WorkspaceSandbox._kill_group`。

回归：

```bash
uv run pytest \
  tests/test_sandbox.py::test_s4_timeout_kills_process_group \
  tests/test_sandbox.py::test_user_cancel_kills_process \
  -q
```

## 11. C1：Checkpoint 保存

before 只保存 State。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c1 before
```

after 保存 State 并创建 Checkpoint。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c1 after
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect c1
```

预期：

```text
before.metrics.checkpoint_count = 0
after.metrics.checkpoint_count >= 1
after 包含 run_id、step、current_plan、evidence、budget_usage、pending_operation
```

查看 Checkpoint：

```bash
CHECKPOINT=$(find "$LAB_ROOT/c1/after/state" -path '*/checkpoints/*.json' | head -1)
jq '{run_id,step,current_plan,evidence,budget_usage,pending_operation}' "$CHECKPOINT"
```

实现位置：`guarded_harness/checkpoint.py::CheckpointManager.save`。

回归：

```bash
uv run pytest tests/test_state_checkpoint.py::test_c1_checkpoint_contains_complete_business_state -q
```

## 12. C2：结果未保存的 effect

happy 恢复已 COMMITTED 的 effect。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c2 happy
```

error 恢复停留在 EXECUTING 的 effect。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c2 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect c2
```

预期：

```text
happy.result.status = COMPLETED
happy.result.effect_status = COMMITTED

error.result.status = RECONCILIATION_REQUIRED
error.result.stop_reason = UNKNOWN_RESULT
error.result.effect_status = UNKNOWN
```

实现位置：`guarded_harness/harness.py::GuardedHarness.resume` 的 unresolved effect 检查。

回归：

```bash
uv run pytest tests/test_state_checkpoint.py::test_c2_uncommitted_effect_requires_reconciliation -q
```

## 13. C3：真实子进程恢复

happy 使用两个真实 Python 子进程：

```text
子进程 1：写入后安全中断
子进程 2：从 Checkpoint 恢复并完成
```

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c3 happy
```

error 在恢复完成后再次执行恢复进程。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c3 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect c3
```

预期：

```text
metrics.processes_are_distinct = true
metrics.committed_write_effects = 1
metrics.final_status = COMPLETED
```

实现位置：`scripts/resume_child.py` 和 `GuardedHarness.resume`。

回归：

```bash
uv run pytest tests/test_state_checkpoint.py::test_c3_resume_continues_counts_and_does_not_repeat_committed_write -q
```

## 14. C4：工作区变化

happy：工作区没有变化，Run 保持等待审批。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c4 happy
```

error：在恢复前新增 `external-change.txt`。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run c4 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect c4
```

预期：

```text
happy.metrics.reconciliation_required = false
error.metrics.reconciliation_required = true
error.result.stop_reason = WORKSPACE_CHANGED
```

实现位置：`guarded_harness/harness.py::GuardedHarness.resume` 的 revision 比较。

回归：

```bash
uv run pytest tests/test_state_checkpoint.py::test_c4_external_workspace_change_requires_reconcile -q
```

## 15. A1：拒绝审计字段

happy 记录 allow 审计，error 记录 deny 审计。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run a1 happy
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run a1 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect a1
```

预期 error：

```text
decision = deny
rule = sandbox
actor = lab-user
tool_call_id = call-a1
```

实现位置：`guarded_harness/audit.py::AuditLog.append`。

回归：

```bash
uv run pytest tests/test_audit.py::test_a1_rejected_call_audit_fields -q
```

## 16. A2：完整审计哈希链

happy 生成八条事件并校验。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run a2 happy
```

error 篡改第四条记录。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run a2 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect a2
```

预期：

```text
happy.result.audit_valid = true
error.result.audit_valid = false
```

实现位置：`guarded_harness/audit.py::AuditLog.verify`。

回归：

```bash
uv run pytest \
  tests/test_audit.py::test_a2_complete_chain_and_hash_verification \
  tests/test_audit.py::test_audit_tampering_is_detected \
  -q
```

## 17. H1：无交付物完成

happy 的 understand 任务不要求特定证据文件。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h1 happy
```

error 要求读取 `required.txt`，但 State 没有对应证据。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h1 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect h1
```

预期：

```text
happy.metrics.validation_ok = true
error.metrics.validation_ok = false
error.result.checks[required_evidence].missing = ["required.txt"]
```

实现位置：`guarded_harness/completion.py::CompletionChecker.validate`。

回归：

```bash
uv run pytest tests/test_completion.py::test_h1_final_answer_without_delivery_is_rejected -q
```

## 18. H2：测试后源码变化

happy 验收命令正常退出且不修改源码。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h2 happy
```

error 验收命令退出码为 0，但退出后修改 `value.txt`。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h2 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect h2
```

预期：

```text
happy.metrics.validation_ok = true
error.metrics.validation_ok = false
error 的 tests_pass_on_current_revision = false
```

实现位置：`guarded_harness/completion.py::CompletionChecker.validate` 的 revision 二次检查。

回归：

```bash
uv run pytest tests/test_completion.py::test_h2_test_evidence_invalid_when_source_changes_after_test -q
```

## 19. H3：预算停止

happy 允许 3 次工具调用。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h3 happy
```

error 将 `max_tool_calls` 设为 1，然后提出第二次调用。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run h3 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect h3
```

预期：

```text
happy.result.status = COMPLETED
error.result.status = STOPPED
error.result.stop_reason = BUDGET_EXHAUSTED
```

实现位置：`guarded_harness/gate.py` 和 `GuardedHarness` 的预算检查。

回归：

```bash
uv run pytest tests/test_completion.py::test_h3_tool_budget_stops_without_success -q
```

## 20. T1：实验台与完整测试回归

happy 在实验根目录外运行完整 pytest。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run t1 happy
```

error 在 lab 临时仓库中注入失败断言。

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run t1 error
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect t1
```

预期：

```text
happy.result.returncode = 0
error.result.returncode = 1
```

最终项目回归：

```bash
uv run pytest -q
```

## 21. T2：DeepSeek 真实模型

加载配置：

```bash
set -a
source .env
set +a
```

只确认 Key 存在：

```bash
test -n "$DEEPSEEK_API_KEY" && echo 'deepseek_key=set'
```

happy：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run t2 happy
```

error 会临时移除模型配置，必须在调用 API 前停止：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" run t2 error
```

对照：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" inspect t2
```

预期 happy：

```text
status = COMPLETED
audit_valid = true
workspace diff 存在
acceptance log 存在
```

预期 error：

```text
stopped_before_api_call = true
```

T2 自动创建临时仓库并自动批准写入，不能替代 G3/G4。

回归：

```bash
uv run pytest tests/test_real_model.py::test_optional_real_model_repair_run -q
```

## 22. 查看一次 Tool Call 的 Gate 检查

使用任意实验的 Audit：

```bash
AUDIT=$(find "$LAB_ROOT" -name audit.jsonl | head -1)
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

## 23. 失败排查

- `command not found: uv`：把 `/Users/jianxing/.local/bin` 加入 PATH。
- `Unknown scenario/variant`：运行 `list` 查看准确名称。
- G1 error 的 handler count 应为 0，而不是文件不存在。
- G3 error 的 handler count 应为 0，目标文件应不存在。
- C2 error 不允许自动重放。
- C4 error 不允许继续执行旧审批。
- T2 error 不应产生网络请求。

查看实验异常：

```bash
jq '{scenario,variant,result,metrics}' "$LAB_ROOT/g1/error/experiment.json"
find "$LAB_ROOT/g1/error/state" -name audit.jsonl -exec tail -20 {} \;
```

## 24. 清理实验

确认不再需要后：

```bash
rm -rf "$LAB_ROOT"
```

项目内的 `evidence/` 不属于实验台，不要清理。

## 25. 恢复与控制实验

Checkpoint 损坏回退：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" \
  resilience checkpoint-recovery
```

预期：从第二份损坏 Checkpoint 回退到第一份有效快照，并生成 quarantine 与
`recovery-report.json`。

Worker 单写者：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" resilience worker-lock
```

预期：第一个锁持有时第二个 Worker 被拒绝，释放后锁可重新获取。

Cancel 命令事务：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" resilience cancel-recovery
```

预期：`.processing` cancel 被恢复，State 进入 `INTERRUPTED/USER_CANCELLED` 后命令才
变为 `.done`，其他命令仍留在队列。

已完成 Run 重新验证：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" resilience revalidation
```

预期：revalidation 完成且源 RunState version 不变。

Audit 篡改检测：

```bash
uv run python scripts/backend_lab.py --lab-root "$LAB_ROOT" resilience audit-verify
```

预期：原始链 `valid=true`，篡改链 `valid=false` 并指出首个异常 seq。
