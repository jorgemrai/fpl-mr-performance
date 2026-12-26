.PHONY: install ingest export test test-web dev build sql backtest backfill-xp haul-backtest brain-test

FORCE ?=
HISTORY ?=
INGEST_FLAGS := $(if $(FORCE),--force) $(if $(HISTORY),--history)

install:
	uv sync
	cd web && npm ci

ingest:
	uv run python -m pipeline.ingest $(INGEST_FLAGS)

export:
	uv run python -m pipeline.export

test:
	uv run pytest -q

test-web:
	cd web && npm test

dev:
	cd web && npm run dev

build:
	cd web && npm run build

# Exploración ad-hoc de snapshots con DuckDB
sql:
	uv run python -c "import duckdb; print(duckdb.sql(\"SELECT gw, count(*) n FROM read_parquet('data/snapshots/gw*.parquet', filename=true) GROUP BY gw ORDER BY gw\"))"

# Backtest del capitán (modelo actual vs xp), por GW y acumulado. Solo consola; no se publica.
backtest:
	uv run python -m pipeline.backtest

# Reconstruye el xp de GW ya cerradas desde el historial de git (necesita clon completo).
backfill-xp:
	git fetch --unshallow origin 2>/dev/null || true
	uv run python -m pipeline.backfill_xp

# Backtest de p_haul (10+ puntos): Brier, calibración y top 10 vs xP. Reporte para revisión, no se publica.
haul-backtest:
	git fetch --unshallow origin 2>/dev/null || true
	uv run python -m pipeline.haul_backtest

# Brain en modo prueba: equipo FICTICIO con los fixtures de tests, genera brain_test.html y no envía nada.
brain-test:
	uv run python -m pipeline.brain test --out brain_test.html
