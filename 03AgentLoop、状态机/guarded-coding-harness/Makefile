.PHONY: sync test lab-test evidence demo-workspace verify

sync:
	uv sync --extra dev

test:
	uv run pytest -q

lab-test:
	uv run pytest backend_lab/tests -q

evidence:
	uv run python scripts/capture_evidence.py

demo-workspace:
	uv run python scripts/create_demo_workspace.py /tmp/guarded-harness-demo

verify: test lab-test evidence
