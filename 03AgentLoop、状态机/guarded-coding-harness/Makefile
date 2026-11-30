.PHONY: sync test evidence demo-workspace web-install web-test web-check verify

sync:
	uv sync --extra dev

test:
	uv run pytest -q

evidence:
	uv run python scripts/capture_evidence.py

demo-workspace:
	uv run python scripts/create_demo_workspace.py /tmp/guarded-harness-demo

web-install:
	cd web && corepack pnpm install

web-test:
	cd web && corepack pnpm test

web-check:
	cd web && corepack pnpm typecheck
	cd web && corepack pnpm build

verify: test evidence web-test web-check
