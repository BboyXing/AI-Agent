# 登录 Token 修复实战验收路线

这份路线不按 pytest 文件组织，而是按一个真实修复任务的操作顺序推进：

1. 模型读取代码并准备修改 Token。
2. 错误参数、重复动作和未审批写入被 Gate 拦截。
3. 模型尝试越界读取、执行未授权命令和超时命令。
4. 写入产生 Checkpoint，随后模拟中断、未知结果和工作区变化。
5. 使用 Audit 追溯拒绝、审批和执行。
6. 最后检查交付物、证据失效、预算停止和完整测试。

每个验收点使用独立临时 workspace。这是有意设计：攻击场景、审批状态和恢复状态
互相隔离，避免前一个实验污染后一个实验。

## 启动

```bash
cd '/Users/jianxing/Desktop/BboyXing/AI-Agent/03AgentLoop、状态机/guarded-coding-harness'

export WALKTHROUGH_ROOT=/tmp/guarded-token-walkthrough

.venv/bin/python scripts/acceptance_walkthrough.py \
  --lab-root "$WALKTHROUGH_ROOT" start
```

## 逐步执行

每执行一次 `next` 只推进一个验收点，并同时运行正确路径和错误路径：

```bash
.venv/bin/python scripts/acceptance_walkthrough.py \
  --lab-root "$WALKTHROUGH_ROOT" next
```

输出包含：

- 当前验收 ID 和业务故事。
- 正确/错误输入。
- 应该观察的 handler 次数、文件状态或 StopReason。
- happy/error（或 before/after）并排比较。
- 原始 `experiment.json`、`metrics.json`、State、Audit 路径。
- 下一条验收 ID。

继续执行下一条：

```bash
.venv/bin/python scripts/acceptance_walkthrough.py \
  --lab-root "$WALKTHROUGH_ROOT" next
```

## 查看进度

```bash
.venv/bin/python scripts/acceptance_walkthrough.py \
  --lab-root "$WALKTHROUGH_ROOT" status
```

## 还原为测试视角

手工路线完成后，运行全量 pytest，确认手工观察到的契约仍由自动化测试保护：

```bash
.venv/bin/pytest -q
.venv/bin/pytest backend_lab/tests -q
```

## 恢复与控制实验

以下场景直接使用新的恢复、锁、命令事务、revalidation 和 Audit 代码：

```bash
.venv/bin/python scripts/backend_lab.py \
  --lab-root "$WALKTHROUGH_ROOT" resilience checkpoint-recovery

.venv/bin/python scripts/backend_lab.py \
  --lab-root "$WALKTHROUGH_ROOT" resilience worker-lock

.venv/bin/python scripts/backend_lab.py \
  --lab-root "$WALKTHROUGH_ROOT" resilience cancel-recovery

.venv/bin/python scripts/backend_lab.py \
  --lab-root "$WALKTHROUGH_ROOT" resilience revalidation

.venv/bin/python scripts/backend_lab.py \
  --lab-root "$WALKTHROUGH_ROOT" resilience audit-verify
```

每个命令都会输出实际 observed 结果，并保存
`$WALKTHROUGH_ROOT/resilience/{scenario}/experiment.json`。

这条实战路线不启动前端，不监听端口，也不修改真实业务仓库。
