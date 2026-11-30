.PHONY: sync test evidence web-install web-test web-check verify

sync:
	uv sync --extra dev

test:
	uv run pytest -q

evidence:
	uv run python scripts/capture_evidence.py

web-install:
	cd web && corepack pnpm install

web-test:
	cd web && corepack pnpm test

web-check:
	cd web && corepack pnpm typecheck
	cd web && corepack pnpm build

verify: test evidence web-test web-check
