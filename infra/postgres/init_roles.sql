-- Shopee Video Studio V3 — PostgreSQL 16 Role Separation Initialization
-- Reference: docs/04_DATABASE_SCHEMA.md (Section 1.3)
--
-- 1. `svs_migrator`: Used ONLY by one-shot `migrate` container (`alembic upgrade head`).
-- 2. `svs_app`: Used by `api` and `worker` containers (`NOSUPERUSER NOBYPASSRLS`)
--    so FORCE ROW LEVEL SECURITY policies are strictly enforced at the database layer.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_migrator') THEN
        CREATE ROLE svs_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD 'dev';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
        CREATE ROLE svs_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD 'dev';
    ELSE
        ALTER ROLE svs_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

-- Allow svs_migrator to own and manage objects in schema public
GRANT USAGE, CREATE ON SCHEMA public TO svs_migrator;

-- Allow svs_app to resolve objects in schema public; table/function GRANTs
-- are applied explicitly by migration 001_initial_v3_schema.py (principle of least privilege).
GRANT USAGE ON SCHEMA public TO svs_app;

-- Revoke implicit PUBLIC function execution by default
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE svs_migrator IN SCHEMA public
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
