# Guarded Coding Harness 实施计划

## 总目标

在项目内基于 vendored `smolagents.ToolCallingAgent` 实现自包含、可恢复、可审计、可实时控制的 Guarded Coding Harness。上游源码只移动路径，不修改内容。

## 固定约束

- 上游 commit：`474bb3314bb6b6e18d8a743f5f6582c06dd3b6e2`
- 上游 tree：`575ed476d68b69a79e8d4576ed9febd0e11a1183`
- 所有模型 Tool Call 只经过 `Gate.invoke()`。
- 写入默认需要一次性审批。
- `run_test(profile)` 只能执行任务契约中配置的命令。
- Gate、Sandbox、State、Checkpoint、Audit、Harness、Worker 和前端均在项目内实现。

## 验收矩阵

### Gate

- G1：参数错误返回明确错误，handler 调用次数为 0。
- G2：同一工具和参数连续调用三次，第三次执行前拒绝，handler 恰好执行两次。
- G3：未审批写入进入 `WAITING_APPROVAL`，目标文件不变。
- G4：审批后重复使用同一操作被拒绝，文件只写一次。

### Sandbox

- S1：路径穿越和 workspace 逃逸在执行前拒绝。
- S2：符号链接逃逸和敏感目录拒绝并审计。
- S3：未配置命令 profile 不创建进程。
- S4：超时和取消真实终止进程组。

### State 与 Checkpoint

- C1：每个安全边界保存完整状态。
- C2：执行完成但结果未保存时恢复为 `UNKNOWN_RESULT`，不得重放。
- C3：新进程恢复进度和计数，不重复已完成写入。
- C4：外部工作区变化使旧证据与审批失效，等待 reconciliation。

### Audit

- A1：拒绝记录包含 rule、decision、actor、toolCallId。
- A2：完整任务可关联 Gate、Sandbox、State、Approval 和执行结果。

### Harness 与 Completion

- H1：无交付物的 final answer 不能完成。
- H2：测试后源码变化会使旧测试证据失效。
- H3：达到预算时以明确 StopReason 停止。

### 最终证据

- T1：所有 Fake Model 测试离线、确定性通过。
- T2：真实模型路径可选，不阻塞离线验收。
- 提交实际 `pytest -q` 输出、完整运行记录、审计记录和跨进程恢复记录。

## 实施顺序

1. 固化计划、目录、依赖和文档。
2. 实现类型、状态、Checkpoint、Audit 和 workspace revision。
3. 实现 Sandbox、Gate、工具和审批。
4. 实现 GuardedToolCallingAgent、Harness 循环和完成检查。
5. 实现六个指定测试文件及其他验收测试。
6. 实现 Worker、REST、SSE。
7. 实现 React/Vite 控制台。
8. 生成证据、运行全量验证并提交。
