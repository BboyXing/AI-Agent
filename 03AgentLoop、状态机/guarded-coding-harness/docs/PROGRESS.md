# 实施进度

更新规则：每个阶段完成后记录实际文件、命令和验证结果。断网或上下文压缩后先阅读本文件，再从第一个未完成事项继续。

## 当前阶段

恢复与控制增强已完成，等待最终提交。

## 已完成

- 将上游项目移动到 `vendor/smolagents/`，未修改文件内容。
- 创建项目配置、`.gitignore` 和本计划文档。
- 实现 ToolCallingAgent 单入口 Gate、Sandbox、StateStore、Checkpoint、Audit、Completion 和 Harness。
- 完成 G1-G4、S1-S4、C1-C4、A1-A2、H1-H3 对应的 Fake Model 测试。
- 实现独立 Worker、持久化命令队列、FastAPI REST、SSE 审计重放。
- 实现后端实验台和审批、取消、恢复、reconcile 验证。
- 生成完整运行、审计、Checkpoint 和双进程恢复证据。
- API health、OpenAPI 和 `/api/runs` 启动烟雾检查通过。
- 实现 State 损坏后的 Checkpoint 自动回退、quarantine 与恢复报告。
- 新 Checkpoint 带 schema、run_id 和 state SHA-256，旧格式继续兼容。
- Audit 验证返回首个异常 seq，并新增 `/audit/verify`。
- Worker 使用 `fcntl.flock` 单写者锁；取消命令改为 State 落盘后完成。
- Idempotency-Key 使用 SHA-256 command ID，避免路径注入。
- 支持 COMPLETED Run 的独立异步 revalidation，不修改源 RunState。
- Backend Lab 新增 checkpoint、worker lock、cancel、revalidation 和 audit 实验。

## 待完成

无。

## 最近验证

- `.venv/bin/pytest -q`：32 passed，0 failed。
- `.venv/bin/pytest backend_lab/tests -q`：36 passed，0 failed。
- 完整 Fake Model repair Run：`COMPLETED`。
- 跨进程恢复：两个进程 PID 不同，最终 `COMPLETED`，write effect 数为 1。
- 审计哈希链：完整运行与恢复运行均通过验证。
- 证据中未发现本机绝对路径或 API 凭据。
- staged 内容只包含目标项目。
- vendored smolagents 子树 SHA 仍与上游 tree 完全一致。
