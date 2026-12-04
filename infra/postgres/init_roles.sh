#!/usr/bin/env bash
set -euo pipefail

# Shopee Video Studio V3 — PostgreSQL 16 Role Separation & Extensions Init
# Reference: docs/04_DATABASE_SCHEMA.md (Section 1.3)
#
# Runs as PostgreSQL superuser during initial container bootstrap.
# Requires SVS_MIGRATOR_PASSWORD and SVS_APP_PASSWORD via environment variables:
#   1. `svs_migrator`: Used ONLY by one-shot `migrate` container (`alembic upgrade head`).
#   2. `svs_app`: Used by `api` and `worker` containers (`NOSUPERUSER NOBYPASSRLS`)
#      so FORCE ROW LEVEL SECURITY policies are strictly enforced at the database layer.

: "${SVS_MIGRATOR_PASSWORD:?SVS_MIGRATOR_PASSWORD must be set}"
: "${SVS_APP_PASSWORD:?SVS_APP_PASSWORD must be set}"

DB_NAME="${POSTGRES_DB:-svs_v3}"
PG_USER="${POSTGRES_USER:-postgres}"

psql -v ON_ERROR_STOP=1 \
  --username "$PG_USER" \
  --dbname "$DB_NAME" \
  --set=migrator_pass="$SVS_MIGRATOR_PASSWORD" \
  --set=app_pass="$SVS_APP_PASSWORD" \
  --set=db_name="$DB_NAME" <<'EOSQL'
SELECT format(
    'CREATE ROLE svs_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
    :'migrator_pass'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_migrator') \gexec

SELECT format(
    'ALTER ROLE svs_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
    :'migrator_pass'
) \gexec

SELECT format(
    'CREATE ROLE svs_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
    :'app_pass'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') \gexec

SELECT format(
    'ALTER ROLE svs_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
    :'app_pass'
) \gexec

SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO svs_migrator', :'db_name') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO svs_app', :'db_name') \gexec

-- Allow svs_migrator to own and manage objects in schema public
GRANT USAGE, CREATE ON SCHEMA public TO svs_migrator;

-- Allow svs_app to resolve objects in schema public; table/function GRANTs
-- are applied explicitly by migration 001_initial_v3_schema.py (principle of least privilege).
GRANT USAGE ON SCHEMA public TO svs_app;

-- Revoke implicit PUBLIC function execution on user-defined functions BEFORE creating
-- standard extensions so extension functions (unaccent/pg_trgm/pgcrypto) remain callable by svs_app.
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE svs_migrator IN SCHEMA public
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- Pre-create required extensions as superuser so NOSUPERUSER svs_migrator never crashes on PG16
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
EOSQL
