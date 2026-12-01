# Guarded Coding Harness

基于 vendored `smolagents.ToolCallingAgent` 的可恢复、可审计的 Coding Agent Harness。模型负责决策，程序负责 Gate、Sandbox、审批、状态、预算、Checkpoint、Audit、恢复和完成验收。

## 目录

```text
guarded_harness/    核心运行时、Worker、REST 和 SSE
tests/              Fake Model、API、SSE 和可选真实模型测试
scripts/            完整运行与跨进程恢复证据生成
evidence/           已生成的运行、审计、Checkpoint 和 pytest 证据
docs/               架构、操作和验收说明
vendor/smolagents/  未修改的 smolagents 源码
```

## 安全边界

- 模型的全部 Tool Call 只经过 `Gate.invoke()`。
- 工作区读取自动放行，写入需要一次性审批。
- 命令只能使用任务契约中配置的 `run_test(profile)`。
- 路径使用真实落点检查，符号链接逃逸和敏感目录会被拒绝。
- 命令通过独立进程组执行，超时或取消会真实终止进程组。
- 已完成写入通过 effect ledger 去重；未知结果不会自动重放。
- 工作区 revision 变化会使旧证据和审批失效。
- `final_answer` 只是候选结果，必须通过程序化完成检查。

## 快速开始

```bash
uv sync --extra dev
uv run pytest -q
uv run python scripts/capture_evidence.py
```

`pytest` 会在系统临时目录自动创建 target workspace，不需要手工准备仓库。

需要观察规则为什么生效时，使用后端实验台：

```bash
uv run python scripts/backend_lab.py list
uv run python scripts/backend_lab.py explain g1
uv run python scripts/backend_lab.py run g1 happy
uv run python scripts/backend_lab.py run g1 error
uv run python scripts/backend_lab.py inspect g1
```

实验台使用 `/tmp/guarded-harness-lab` 下的独立 workspace，不会修改业务仓库。

如果需要启动后端 Worker 处理真实仓库，需要一个目标仓库：

```bash
uv run python scripts/create_demo_workspace.py /tmp/guarded-harness-demo
```

脚本会创建独立 Git 仓库、`value.txt` 和一条失败测试，不修改当前项目。然后在 `.env` 中设置：

```bash
GUARDED_WORKSPACE=/tmp/guarded-harness-demo
GUARDED_STATE_DIR=/tmp/guarded-harness-demo-state
```

可选真实模型测试：

```bash
export GUARDED_REAL_MODEL_TEST=1
export GUARDED_MODEL_TYPE=openai
export GUARDED_MODEL_ID=your-tool-capable-model
export GUARDED_API_KEY=...
export GUARDED_API_BASE=https://your-openai-compatible-endpoint/v1
uv run pytest tests/test_real_model.py -q
```

### 使用 DeepSeek

DeepSeek 的 Chat Completion API 兼容 OpenAI SDK。本项目的 `deepseek` 模式默认使用
`deepseek-flash`、`https://api.deepseek.com`，并关闭 thinking 模式。关闭 thinking 是为了让
smolagents 的工具多轮循环保持兼容；DeepSeek thinking 模式要求后续请求回传
`reasoning_content`，当前 ChatMessage 适配未保存该字段。

```bash
cd /Users/jianxing/Desktop/BboyXing/AI-Agent/03AgentLoop、状态机/guarded-coding-harness
cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY
set -a
source .env
set +a

uv sync --extra dev --extra openai
uv run pytest tests/test_real_model.py -q -s
```

也可以临时直接导出：

```bash
export GUARDED_REAL_MODEL_TEST=1
export GUARDED_MODEL_TYPE=deepseek
export GUARDED_MODEL_ID=deepseek-flash
export DEEPSEEK_API_KEY='你的 DeepSeek API Key'
uv run pytest tests/test_real_model.py -q -s
```

API Key 只从环境读取，不要写入源码或提交 `.env`。

## 后端 API 与 Worker

启动后端 API 和 Worker 控制面：

```bash
export GUARDED_WORKSPACE="$PWD/workspace"
export GUARDED_STATE_DIR="$PWD/.harness-state"
export GUARDED_MODEL_TYPE=openai
export GUARDED_MODEL_ID=your-tool-capable-model
export GUARDED_API_KEY=...
export GUARDED_API_BASE=https://your-openai-compatible-endpoint/v1
uv run uvicorn guarded_harness.server.app:app --host 127.0.0.1 --port 8000
```

后端提供 Run 创建、状态查询、审批、取消、恢复、reconciliation、审计导出和 SSE 事件接口。Worker 是 RunState 的唯一写者。前端页面已移除，所有验证通过 pytest、后端实验台和直接 API 完成。

新增的恢复与控制接口：

```text
GET  /api/runs/{run_id}/audit/verify
POST /api/runs/{run_id}/revalidations
GET  /api/runs/{run_id}/revalidations
GET  /api/runs/{run_id}/revalidations/{revalidation_id}
```

`revalidation` 只允许用于 `COMPLETED` Run，不调用模型，也不修改原 RunState。

## Audit 在哪里看

每个 Run 的原始审计：

```text
{state_dir}/runs/{run_id}/audit.jsonl
```

也可以通过后端 API 查看：

```text
GET /api/runs/{run_id}/audit
GET /api/runs/{run_id}/audit/export
GET /api/runs/{run_id}/audit/verify
```

审计是 append-only JSONL，包含哈希链、run、tool call、actor、rule、decision、code、workspace revision 和耗时。SSE 也从同一文件重放事件，断线后可携带 `Last-Event-ID` 继续。

## 恢复

```text
{state_dir}/runs/{run_id}/state.json
{state_dir}/runs/{run_id}/checkpoints/{sequence}.json
```

- 正常中断后，新 Worker 通过 `resume` 恢复。
- `state.json` 缺失或损坏时，自动回退最新有效 Checkpoint；损坏文件移入 `quarantine/`。
- 新 Checkpoint 带 schema、run_id 和 state SHA-256；旧格式 Checkpoint 继续兼容。
- Audit 哈希链损坏时 fail closed，不自动继续。
- 已完成写入不会重复执行。
- `EXECUTING` 未提交结果会进入 `UNKNOWN_RESULT`，必须人工 reconcile。
- 外部修改工作区会进入 `WORKSPACE_CHANGED`；接受当前 revision 后，旧证据和审批失效。
- 同一 Run 使用 `fcntl.flock` 独占 Worker，单机多进程只能有一个写者。
- `COMPLETED` Run 之后修改源码，可创建独立异步 revalidation 重新验收当前版本。

Backend Lab 的恢复与控制实验：

```bash
uv run python scripts/backend_lab.py --lab-root /tmp/guarded-harness-lab \
  resilience checkpoint-recovery
uv run python scripts/backend_lab.py --lab-root /tmp/guarded-harness-lab \
  resilience worker-lock
uv run python scripts/backend_lab.py --lab-root /tmp/guarded-harness-lab \
  resilience cancel-recovery
uv run python scripts/backend_lab.py --lab-root /tmp/guarded-harness-lab \
  resilience revalidation
uv run python scripts/backend_lab.py --lab-root /tmp/guarded-harness-lab \
  resilience audit-verify
```

详细说明见 [架构](docs/architecture.md)、[操作](docs/operations.md) 和 [验收映射](docs/acceptance.md)。

需要自己逐项执行后端验收时，使用独立手册：

[Guarded Harness 后端验证手册](docs/backend-verification-manual.md)

按一个 Token 修复故事逐步操作并比较正确/错误路径：

[登录 Token 修复实战验收路线](docs/acceptance-walkthrough.md)

## 证据

`evidence/` 由固定 Fake Model 生成：

- `pytest-q.txt`：实际 pytest 输出。
- `full-run/run-record.json`：完整 repair 运行。
- `full-run/audit.jsonl`：对应审计链。
- `full-run/checkpoints/`：完整运行 Checkpoint。
- `recovery/recovery-record.json`：两个真实进程之间的恢复摘要。
- `real-deepseek-token-run/`：DeepSeek 在真实 `login_demo` 仓库完成的 Token 修复运行、
  Audit、最终 Checkpoint、验收日志和 Diff。
