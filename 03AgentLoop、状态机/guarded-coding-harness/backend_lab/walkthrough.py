from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from guarded_harness.state_store import atomic_write_json, read_json

from .lab import SCENARIO_INFO, LabError, inspect_scenario, run_scenario


STEPS: tuple[dict[str, str], ...] = (
    {
        "id": "G1",
        "scenario": "g1",
        "story": "模型准备调用工具修改 Token 逻辑，但提交了错误类型的参数。",
    },
    {
        "id": "G2",
        "scenario": "g2",
        "story": "模型反复读取同一处代码，观察重复动作何时必须截停。",
    },
    {
        "id": "G3",
        "scenario": "g3",
        "story": "模型准备写入修复后的 token 文件，观察审批前真实文件是否保持不变。",
    },
    {
        "id": "G4",
        "scenario": "g4",
        "story": "用户批准一次写入，观察模型重复提交时是否会重复修改文件。",
    },
    {
        "id": "S1",
        "scenario": "s1",
        "story": "模型尝试借 artifacts 路径穿越读取仓库外的环境配置。",
    },
    {
        "id": "S2",
        "scenario": "s2",
        "story": "模型尝试通过软链接和敏感文件绕过 workspace 边界。",
    },
    {
        "id": "S3",
        "scenario": "s3",
        "story": "模型尝试运行未在任务合同中配置的测试命令。",
    },
    {
        "id": "S4",
        "scenario": "s4",
        "story": "测试命令卡死，观察超时后整个父子进程组是否真正终止。",
    },
    {
        "id": "C1",
        "scenario": "c1",
        "story": "模型提交写入审批，观察安全步骤边界生成的 Checkpoint 内容。",
    },
    {
        "id": "C2",
        "scenario": "c2",
        "story": "写入已经开始但结果尚未提交时进程恢复，观察 UNKNOWN_RESULT。",
    },
    {
        "id": "C3",
        "scenario": "c3",
        "story": "Token 文件写入后正常中断，换新进程恢复并继续任务。",
    },
    {
        "id": "C4",
        "scenario": "c4",
        "story": "等待恢复期间源码被外部修改，观察旧证据和审批失效。",
    },
    {
        "id": "A1",
        "scenario": "a1",
        "story": "查看一次被拒绝的 Token 工具调用，核对审计字段。",
    },
    {
        "id": "A2",
        "scenario": "a2",
        "story": "串联 Gate、审批、执行与完成事件，并验证审计哈希链。",
    },
    {
        "id": "H1",
        "scenario": "h1",
        "story": "模型声称完成但没有读取/交付要求证据，观察 final answer 被拒绝。",
    },
    {
        "id": "H2",
        "scenario": "h2",
        "story": "测试通过后源码又发生变化，观察旧测试证据是否失效。",
    },
    {
        "id": "H3",
        "scenario": "h3",
        "story": "模型超过工具预算，观察是否明确以 STOPPED/BUDGET_EXHAUSTED 结束。",
    },
    {
        "id": "T1",
        "scenario": "t1",
        "story": "最后运行项目完整测试，并用一个临时失败断言证明测试确实能失败。",
    },
)


def _progress_path(lab_root: Path) -> Path:
    return lab_root / "walkthrough-progress.json"


def _load_progress(lab_root: Path) -> dict[str, Any]:
    path = _progress_path(lab_root)
    if not path.exists():
        return {"next_index": 0, "completed": []}
    return read_json(path)


def start_walkthrough(lab_root: Path) -> dict[str, Any]:
    lab_root.mkdir(parents=True, exist_ok=True)
    progress = {"next_index": 0, "completed": []}
    atomic_write_json(_progress_path(lab_root), progress)
    return progress


def walkthrough_status(lab_root: Path) -> list[dict[str, Any]]:
    progress = _load_progress(lab_root)
    completed = set(progress.get("completed", []))
    return [
        {
            "step": index + 1,
            "id": step["id"],
            "scenario": step["scenario"],
            "title": SCENARIO_INFO[step["scenario"]]["title"],
            "completed": step["id"] in completed,
            "story": step["story"],
        }
        for index, step in enumerate(STEPS)
    ]


def run_next_step(lab_root: Path) -> dict[str, Any]:
    lab_root.mkdir(parents=True, exist_ok=True)
    progress = _load_progress(lab_root)
    index = int(progress.get("next_index", 0))
    if index >= len(STEPS):
        raise LabError("Walkthrough is already complete")

    step = STEPS[index]
    scenario = step["scenario"]
    info = SCENARIO_INFO[scenario]
    for variant in info["variants"]:
        run_scenario(lab_root, scenario, variant)

    completed = list(progress.get("completed", []))
    if step["id"] not in completed:
        completed.append(step["id"])
    updated = {
        "next_index": index + 1,
        "completed": completed,
        "last_step": step["id"],
        "last_scenario": scenario,
    }
    atomic_write_json(_progress_path(lab_root), updated)

    payload = {
        "step": index + 1,
        "total_steps": len(STEPS),
        "acceptance_id": step["id"],
        "title": info["title"],
        "story": step["story"],
        "variants": list(info["variants"]),
        "happy_or_before": info.get("happy") or info.get("before"),
        "error_or_after": info.get("error") or info.get("after"),
        "what_to_observe": info["observe"],
        "comparison": inspect_scenario(lab_root, scenario),
        "artifacts": {
            variant: str(lab_root / scenario / variant / "experiment.json")
            for variant in info["variants"]
        },
        "next": (
            STEPS[index + 1]["id"]
            if index + 1 < len(STEPS)
            else None
        ),
    }
    return payload


def format_step(payload: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"STEP {payload['step']}/{payload['total_steps']}  {payload['acceptance_id']}",
            payload["title"],
            "",
            payload["story"],
            "",
            f"正确/对照路径：{payload['happy_or_before']}",
            f"错误/反向路径：{payload['error_or_after']}",
            f"观察重点：{payload['what_to_observe']}",
            "",
            payload["comparison"],
            "",
            "原始产物：",
            json.dumps(payload["artifacts"], ensure_ascii=False, indent=2),
            "",
            f"下一步：{payload['next'] or '完成'}",
        ]
    )
