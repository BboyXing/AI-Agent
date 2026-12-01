# 验收映射

逐项手工验证命令、预期结果和产物检查见
[Guarded Harness 后端验证手册](backend-verification-manual.md)。

| ID | 实现 | 测试 |
|---|---|---|
| G1 | Gate 参数模型与结构化错误 | `test_gate.py::test_g1_*` |
| G2 | 连续调用摘要计数，第 3 次拒绝 | `test_gate.py::test_g2_*` |
| G3 | 写入默认等待一次性审批 | `test_gate.py::test_g3_*`、`test_harness_loop.py` |
| G4 | effect ledger 与审批消费 | `test_gate.py::test_g4_*` |
| S1 | resolve 后 relative_to workspace | `test_sandbox.py::test_s1_*` |
| S2 | 符号链接真实落点与敏感目录 | `test_sandbox.py::test_s2_*` |
| S3 | TaskContract profile 白名单 | `test_sandbox.py::test_s3_*` |
| S4 | 进程组超时和取消 | `test_sandbox.py::test_s4_*`、`test_user_cancel_*` |
| C1 | 安全边界完整 Checkpoint | `test_state_checkpoint.py::test_c1_*` |
| C2 | EXECUTING 恢复为 UNKNOWN_RESULT | `test_state_checkpoint.py::test_c2_*` |
| C3 | 新实例恢复计数与写入去重 | `test_state_checkpoint.py::test_c3_*` |
| C4 | workspace revision 失效检测 | `test_state_checkpoint.py::test_c4_*` |
| A1 | rule/decision/actor/toolCallId | `test_audit.py::test_a1_*` |
| A2 | 完整决策链与哈希验证 | `test_audit.py::test_a2_*` |
| H1 | 无证据/交付的 final answer 拒绝 | `test_completion.py::test_h1_*` |
| H2 | 测试后源码变化使证据失效 | `test_completion.py::test_h2_*` |
| H3 | 明确预算 StopReason | `test_completion.py::test_h3_*` |
| T1 | Fake Model 离线确定性测试 | `evidence/pytest-q.txt`、`pytest-junit.xml` |
| T2 | 可选真实模型 repair 测试 | `tests/test_real_model.py` |

## 恢复与控制增强

| ID | 实现 | 测试 |
|---|---|---|
| R1 | State 损坏后回退最新有效 Checkpoint | `backend_lab/tests/test_resilience_features.py` |
| R2 | Audit 损坏时 fail closed | `backend_lab/tests/test_resilience_features.py` |
| R3 | 单机单 Run Worker 独占锁 | `backend_lab/tests/test_worker_recovery.py` |
| R4 | Cancel/processing 命令事务恢复 | `backend_lab/tests/test_resilience_features.py` |
| R5 | 安全幂等 command ID | `backend_lab/tests/test_resilience_features.py` |
| R6 | COMPLETED Run 异步 revalidation | `backend_lab/tests/test_resilience_features.py` |
| R7 | Audit verify API | `backend_lab/tests/test_resilience_features.py` |

完整运行证据见 `evidence/full-run/`。跨进程恢复证据见 `evidence/recovery/`。
