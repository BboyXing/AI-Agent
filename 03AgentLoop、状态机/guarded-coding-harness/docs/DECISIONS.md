# 已锁定决策

- 使用 vendored `ToolCallingAgent`，首版不支持 `CodeAgent` 或 managed agents。
- `Gate.invoke()` 是所有模型的 Tool Call 的唯一入口。
- 工作区读取和搜索自动放行；文件写入需要一次性审批。
- 命令不接受任意 Shell 字符串，只接受已配置的 `run_test(profile)`。
- 状态目录与 Agent workspace 分离；若放入 workspace 则作为敏感路径保护。
- 持久化使用 JSON/JSONL；Checkpoint 通过临时文件、`fsync` 和原子替换写入。
- 已完成 effect 使用摘要账本去重；未知结果进入人工 reconciliation，不自动重放。
- 后端控制使用持久化命令队列；Worker 是 RunState 唯一写者。
- 实时事件使用 REST + SSE，不使用 WebSocket。
- Fake Model 是默认确定性验收路径；真实模型测试必须有凭据且可跳过。
- State 是主恢复来源；损坏或缺失时自动回退最新有效 Checkpoint。
- Checkpoint 新格式嵌入 SHA-256，旧格式继续读取。
- Audit 链损坏时恢复 fail closed。
- 单机 Worker 使用 `fcntl.flock` 单写者锁，不引入 Redis/Postgres。
- Idempotency-Key 通过 SHA-256 转为 command ID，不直接进入文件路径。
- COMPLETED Run 不可变；源码后续变化通过独立异步 revalidation 验证。
