-- Creates the PostgreSQL roles and database for this project.
--
-- Run once as a PostgreSQL superuser, connected to the "postgres" database.
-- Safe to run again. It sets no passwords: set them afterwards with \password.
--
--   store_owner  owns the database; runs migrations and tests
--   store_app    used by the running application; cannot change the schema

\set ON_ERROR_STOP on

-- Stop before changing anything if "store" belongs to something else.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_database
                WHERE datname = 'store' AND pg_get_userbyid(datdba) <> 'store_owner') THEN
        RAISE EXCEPTION 'A database named "store" already exists with another owner. Nothing was changed.';
    END IF;
END $$;

SELECT 'CREATE ROLE store_owner'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'store_owner') \gexec
SELECT 'CREATE ROLE store_app'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'store_app') \gexec

-- CREATEDB lets the owner create and drop the test database.
ALTER ROLE store_owner WITH LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE store_app WITH LOGIN NOCREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT 'CREATE DATABASE store OWNER store_owner ENCODING ''UTF8'' TEMPLATE template0'
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'store') \gexec

REVOKE ALL ON DATABASE store FROM PUBLIC;
GRANT CONNECT ON DATABASE store TO store_app;

\connect store

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO store_app;

-- Applies to tables the owner creates later. DELETE and TRUNCATE are left out
-- on purpose: a migration must grant DELETE where the application needs it.
ALTER DEFAULT PRIVILEGES FOR ROLE store_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE ON TABLES TO store_app;
ALTER DEFAULT PRIVILEGES FOR ROLE store_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO store_app;

\echo 'Roles and database are ready. Now set the two passwords.'
