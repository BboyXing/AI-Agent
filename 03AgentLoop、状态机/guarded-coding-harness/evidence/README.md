# Guarded Harness Evidence

本目录由 `python scripts/capture_evidence.py` 使用固定的 Fake Model、临时 fixture workspace
和独立的 Python 子进程生成。路径和运行环境已脱敏。

- `pytest-q.txt`：最终实际 pytest 输出。
- `pytest-junit.xml`：机器可读测试结果。
- `runtime-smoke.txt`：FastAPI 启动与端点检查记录。
- `full-run/run-record.json`：一条完整 repair 运行。
- `full-run/audit.jsonl`：该运行的 append-only 审计链。
- `full-run/checkpoints/`：完整运行的安全边界 Checkpoint。
- `recovery/recovery-record.json`：两个真实 Python 进程间的恢复摘要。
- `recovery/before-process.json` 与 `resumed-process.json`：两次子进程的实际输出。
- `real-deepseek-token-run/`：DeepSeek 修复 `login_demo` Token 漏洞的完整真实运行、
  最终 State、Audit、Checkpoint、验收日志和 Diff。

重新生成运行与恢复证据：

```bash
uv run python scripts/capture_evidence.py
```
