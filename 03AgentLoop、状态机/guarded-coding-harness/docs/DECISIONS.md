# 已锁定决策

- 使用 vendored `ToolCallingAgent`，首版不支持 `CodeAgent` 或 managed agents。
- `Gate.invoke()` 是所有模型的 Tool Call 的唯一入口。
- 工作区读取和搜索自动放行；文件写入需要一次性审批。
- 命令不接受任意 Shell 字符串，只接受已配置的 `run_test(profile)`。
- 状态目录与 Agent workspace 分离；若放入 workspace 则作为敏感路径保护。
- 持久化使用 JSON/JSONL；Checkpoint 通过临时文件、`fsync` 和原子替换写入。
- 已完成 effect 使用摘要账本去重；未知结果进入人工 reconciliation，不自动重放。
- Web 控制使用持久化命令队列；Worker 是 RunState 唯一写者。
- 实时事件使用 REST + SSE，不使用 WebSocket。
- 前端使用 React + Vite + TypeScript 和本地状态，不依赖其他项目 workspace。
- Fake Model 是默认确定性验收路径；真实模型测试必须有凭据且可跳过。
