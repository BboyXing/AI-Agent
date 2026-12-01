# 操作说明

## 创建 Run

```bash
curl -X POST http://127.0.0.1:8000/api/runs \
  -H 'Content-Type: application/json' \
  -d '{
    "task": "Fix the failing test",
    "contract": {
      "kind": "repair",
      "test_profiles": {"unit": ["python", "-m", "pytest", "-q"]},
      "acceptance_profiles": ["unit"],
      "require_workspace_change": true
    }
  }'
```

## 查看 Audit

```bash
curl 'http://127.0.0.1:8000/api/runs/<run_id>/audit?tool_call_id=<call_id>'
curl -OJ 'http://127.0.0.1:8000/api/runs/<run_id>/audit/export'
curl 'http://127.0.0.1:8000/api/runs/<run_id>/audit/verify'
```

`audit/verify` 返回事件数、最后 seq/hash、`valid` 和首个异常 seq。

## 管理 Run

- 列表支持按最近更新、最早更新、状态和任务名排序。
- `DELETE /api/runs/{run_id}` 将完整 Run 归档到 `{state_dir}/trash/`。
- `RUNNING`、`WAITING_APPROVAL` 和 `VALIDATING` 禁止删除，必须先取消或完成。
- 归档保留 State、Checkpoint、Audit 和 Artifact，可人工恢复。

## 检查一次 Tool Call

页面 `Tool calls & gate checks` 按 `tool_call_id` 聚合事件：

- Arguments：模型提交的规范化参数。
- Before execution：参数 Schema、预算、workspace revision、Sandbox、effect ledger、重复动作和审批。
- After execution：handler、effect commit、revision 更新、evidence capture 和结果状态。
- Event sequence：`tool.executing`、`approval.*`、`tool.completed` 或 `tool.failed`。

## 审批

审批请求携带当前 `state_version`。命令写入持久化队列后才返回 `202`。

```json
{
  "action": "approve",
  "expected_state_version": 7,
  "operation_id": "op_...",
  "reason": "Reviewed path and content"
}
```

版本不一致返回 `409 STALE_STATE`，客户端应重新读取快照。

## 取消

`cancel` 由 Worker 后台控制线程设置取消事件。Sandbox 检测到事件后向命令进程组发送
`SIGKILL`。只有 Harness 将 State 持久化为 `INTERRUPTED / USER_CANCELLED` 后，命令才
转为 `.done`。Worker 在状态落盘前崩溃时，`.processing` 命令会在下一 Worker 恢复。

## 恢复

- `INTERRUPTED`：`resume` 启动新 Worker，从 checkpoint 恢复 memory、计数、预算、证据和 effect ledger。
- `UNKNOWN_RESULT`：禁止自动重放。检查工作区后使用 `reconcile(accept_current_workspace)` 或 `abort`。
- `WORKSPACE_CHANGED`：旧测试证据和审批全部失效。接受新 revision 后继续，或终止 Run。
- `state.json` 损坏：移入 `quarantine/`，校验最新 Checkpoint 后恢复，并写
  `state.recovered_from_checkpoint` Audit。
- Checkpoint 损坏：按从新到旧顺序继续选择有效快照。
- Audit 链损坏：拒绝自动恢复，必须在修复或人工取证后处理。
- 同一 Run 只能有一个持有 `fcntl.flock` 的 Worker。

## 重新验证已完成 Run

源码变化后，不重跑模型，只重新执行当前 revision 的验收：

```bash
curl -X POST \
  -H 'Idempotency-Key: check-current-revision' \
  'http://127.0.0.1:8000/api/runs/<run_id>/revalidations'

curl 'http://127.0.0.1:8000/api/runs/<run_id>/revalidations'
curl 'http://127.0.0.1:8000/api/runs/<run_id>/revalidations/<revalidation_id>'
```

Revalidation 保存独立 `acceptance.log` 和 `changes.diff`，不改变源 RunState。

## 故障排查

- Worker 没有启动：检查 `GUARDED_MODEL_ID`、API Key 和 uvicorn 日志。
- `COMMAND_NOT_ALLOWED`：把 profile 加入 TaskContract，不能从 Agent 临时指定任意命令。
- `PROTECTED_PATH`：目标位于 `.git`、`.env`、状态目录或其他保护路径。
- `STALE_STATE`：重新读取 Run，确认页面上的 state version 已更新。
- `WORKER_LOCKED`：已有 Worker 持有该 Run 的单写者锁，不要重复启动。
- `AUDIT_CORRUPT`：Audit 哈希链不可信，系统不会自动恢复该 Run。
- `REVALIDATION_IN_PROGRESS`：同一 Run 已有排队或运行中的重新验证任务。
