.PHONY: dev test build

dev:
	./scripts/dev.sh

test:
	cd backend && uv run pytest
	cd frontend && pnpm test --run

build:
	cd frontend && pnpm build
