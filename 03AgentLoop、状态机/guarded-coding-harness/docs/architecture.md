# 架构

## 数据流

```text
ToolCallingAgent decision
        |
        v
GuardedToolCallingAgent.process_tool_calls
        |
        v
Gate.invoke()
  parameter validation
  sandbox path / command checks
  approval
  budget
  repeated action
  effect ledger
        |
        v
Coding tool handler
        |
        +--> StateStore
        +--> CheckpointManager
        +--> AuditLog
```

`Gate.invoke()` 是模型工具调用的唯一执行入口。`GuardedToolCallingAgent.execute_tool_call()` 被禁用，避免绕过 Gate。

## 状态机

```text
READY -> RUNNING
RUNNING -> WAITING_APPROVAL -> RUNNING
RUNNING -> VALIDATING -> COMPLETED
RUNNING -> INTERRUPTED -> RUNNING
RUNNING -> RECONCILIATION_REQUIRED -> RUNNING | FAILED
RUNNING -> STOPPED
RUNNING -> FAILED
```

- `WAITING_APPROVAL` 只由写操作触发。
- `VALIDATING` 执行程序化完成检查。
- `INTERRUPTED` 保存停止原因和完整预算计数。
- `RECONCILIATION_REQUIRED` 用于 `UNKNOWN_RESULT` 或外部工作区变化。
- `STOPPED` 表示步骤或工具预算耗尽，不表示成功。

## 持久化

```text
{state_dir}/runs/{run_id}/
  state.json
  recovery-report.json
  checkpoints/
  revalidations/
  audit.jsonl
  commands/
  artifacts/
```

StateStore 保存业务事实；Checkpoint 保存带哈希校验的安全恢复边界；Audit 保存可验证
事件链；Revalidation 保存已完成 Run 的独立当前版本验收记录。大输出保存到 artifact，
状态中仅保留引用。

`state.json` 缺失或无法反序列化时，恢复器隔离损坏文件并从最新有效 Checkpoint 重建
RunState。恢复只重建业务现场和模型 memory，不恢复线程、调用栈或旧进程。

## Workspace revision

revision 是 workspace 内普通文件路径与内容的 SHA-256 摘要，忽略 `.git`、缓存、状态目录和构建产物。

- 审批绑定创建审批时的 revision。
- 工具证据绑定执行后的 revision。
- 测试结果绑定验收命令执行后的 revision。
- 恢复时 revision 不一致会停止并要求 reconcile。

## 后端控制面

FastAPI 只负责查询和写入持久化命令文件；独立 Worker 是 RunState 的唯一写者。SSE 从 `audit.jsonl` 的 `seq` 向后读取，支持 `Last-Event-ID`。项目不包含前端页面，后端测试、实验台和 API 是唯一验证入口。

Worker 通过每 Run 的 `worker.lock` 和 `fcntl.flock` 获得单机独占权。第二个 Worker
无法获取锁时退出。Idempotency-Key 使用 SHA-256 映射为安全 command ID，不直接进入
文件路径。
