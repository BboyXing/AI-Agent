# DeepSeek Login Token Repair Run

This directory preserves the completed real-model run for repairing the
`login_demo` access-token implementation.

## Run

- Run ID: `run_399aac2fd68c`
- Workspace:
  `/Users/jianxing/Desktop/极客时间/ai-agent-fullstack-training/course_code/week03/3-1/login_demo`
- Model: DeepSeek through `OpenAIModel`
- Final status: `COMPLETED`
- Stop reason: `COMPLETED`
- Steps used: 12
- Final audit sequence: 66
- Audit hash chain valid: `true`

## Acceptance

- `npm run build`: exit 0
- `npm run test:token`: exit 0
- Token tests: 7 passed, 0 failed
- Completion checks:
  - `non_empty_answer`
  - `workspace_change`
  - `tests_pass_on_current_revision`
  - `workspace_diff`

## Artifacts

- `state.json`: complete final business state and final answer.
- `audit.jsonl`: append-only audit chain for the full run.
- `checkpoints/000078.json`: final checkpoint.
- `acceptance_0012.log`: harness completion-test output.
- `changes_0012.diff`: final workspace diff.

The independent cross-process checkpoint recovery record is in
`../recovery/recovery-record.json`.

## SHA-256

```text
88ae194566c0826ca218b568d3842099a7cf5a37de2f81bc91e65ee1d52f796d  audit.jsonl
25ce84b944cd095712667b2f71999a35cf65aa59a37c70e884370a38c068fe05  acceptance_0012.log
bee4523f2ed363b133bb67f93d895e5fa9c2ea99a165155d4bf7bd406eec3659  changes_0012.diff
fb551bb983d752787ac9cc08a8ad5a1d798eff96992e43307b208b90081d34b2  checkpoints/000078.json
```
