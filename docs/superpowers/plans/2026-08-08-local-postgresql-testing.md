# Local PostgreSQL Testing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create an isolated local PostgreSQL development database and a disposable PostgreSQL integration-test database, then ensure all applicable local tests use those local resources instead of the current remote database.

**Architecture:** A dedicated `docker-compose.local.yml` runs PostgreSQL independently of the production backend Compose stack. The container creates persistent `geo_platform` and disposable `geo_migration_test` databases; local application configuration targets the first, while PostgreSQL integration tests target the second and ordinary pytest continues to use in-memory SQLite.

**Tech Stack:** Docker Compose, PostgreSQL 16 Alpine, Alembic, SQLAlchemy, pytest, PowerShell, repository-managed `backend/.venv`.

## Global Constraints

- Preserve all pre-existing uncommitted changes in the `test` worktree.
- Do not modify the production-purpose `docker-compose.yml` service set.
- Bind PostgreSQL only to `127.0.0.1`, with host port defaulting to `5432`.
- Use only non-production local credentials: `shipu_geo` / `shipu_geo_password`.
- Keep `geo_platform` persistent and allow tests to delete/recreate only `geo_migration_test`.
- Do not execute `docker compose down -v`, delete a named volume, or inspect/write remote database data.
- Run all Python, pytest, and Alembic commands with explicit executables from `backend/.venv`.
- Do not start Redis, Nacos, API, workers, schedulers, real provider calls, or paid smoke tests.
- Do not create a branch, Git commit, push, or pull request without separate user authorization.

---

### Task 1: Add the isolated local PostgreSQL service

**Files:**
- Create: `docker-compose.local.yml`
- Create: `docker/postgres/init-local-databases.sql`

**Interfaces:**
- Consumes: Docker Compose environment substitution and the official PostgreSQL image initialization contract.
- Produces: service `postgres` on `127.0.0.1:${LOCAL_POSTGRES_PORT:-5432}`, database `geo_platform`, database `geo_migration_test`, and named volume `geo_platform_local_postgres_data`.

- [ ] **Step 1: Create the local Compose definition**

Create `docker-compose.local.yml` with one `postgres:16-alpine` service. Set `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` from `LOCAL_POSTGRES_*` variables with the exact defaults in Global Constraints. Mount `./docker/postgres/init-local-databases.sql` read-only under `/docker-entrypoint-initdb.d/`, bind `127.0.0.1:${LOCAL_POSTGRES_PORT:-5432}:5432`, add a `pg_isready` health check using container environment variables, and attach the explicit named volume `geo_platform_local_postgres_data`.

- [ ] **Step 2: Add the second-database initializer**

Create `docker/postgres/init-local-databases.sql` with:

```sql
CREATE DATABASE geo_migration_test;
```

The script runs only on first initialization of an empty PostgreSQL data directory; it must not contain production credentials or destructive statements against `geo_platform`.

- [ ] **Step 3: Validate Compose without starting services**

Run:

```powershell
docker compose -f docker-compose.local.yml config --quiet
```

Expected: exit code `0`. Then render `docker compose -f docker-compose.local.yml config` and verify the published host IP is `127.0.0.1`, both source mounts stay inside the repository/named volume, and no backend service is included.

### Task 2: Route local configuration and documentation to local databases

**Files:**
- Modify: `.env`
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `backend/tests/test_migration_roundtrip.py`

**Interfaces:**
- Consumes: local Compose port and credentials from Task 1.
- Produces: `DATABASE_URL=postgresql+psycopg2://shipu_geo:shipu_geo_password@localhost:5432/geo_platform` and `MIGRATION_TEST_DATABASE_URL=postgresql+psycopg2://shipu_geo:shipu_geo_password@localhost:5432/geo_migration_test` for local use.

- [ ] **Step 1: Replace the local machine's remote application database URL**

In ignored root `.env`, replace only the active `DATABASE_URL` value with the local `geo_platform` URL above. Add or replace `MIGRATION_TEST_DATABASE_URL` with the local disposable database URL. Preserve every unrelated `.env` setting and do not print the previous URL or password.

- [ ] **Step 2: Add safe local examples**

In `.env.example`, keep production placeholders intact and add a clearly labeled local-only block containing `LOCAL_POSTGRES_PORT`, `LOCAL_POSTGRES_USER`, `LOCAL_POSTGRES_PASSWORD`, `LOCAL_POSTGRES_DB`, and the commented local `DATABASE_URL` / `MIGRATION_TEST_DATABASE_URL` values. State that `geo_migration_test` is disposable.

- [ ] **Step 3: Document the local workflow**

In README's `本地开发` section, add exact PowerShell commands for:

```powershell
docker compose -f docker-compose.local.yml up -d postgres
docker compose -f docker-compose.local.yml ps
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
backend\.venv\Scripts\python.exe -m pytest -v -m integration backend\tests
docker compose -f docker-compose.local.yml stop postgres
```

Explain that ordinary tests use in-memory SQLite, integration tests rebuild only `geo_migration_test`, stopping the container preserves data, and `down -v` is forbidden unless local data deletion is explicitly intended.

- [ ] **Step 4: Correct the integration-test startup hint**

In `backend/tests/test_migration_roundtrip.py`, change the skip message from `docker compose up -d postgres` to `docker compose -f docker-compose.local.yml up -d postgres`, keeping the environment-variable alternative.

- [ ] **Step 5: Run static documentation/config checks**

Run `git diff --check` on the modified/created tracked files, search them for the previous remote host captured during the initial read-only audit, and verify no real credential or unrelated `.env` value appears in tracked diffs.

### Task 3: Start, initialize, and migrate the local databases

**Files:**
- Runtime state only: Docker container and named volume; no additional source files.

**Interfaces:**
- Consumes: `postgres` service from Task 1 and local `.env` URLs from Task 2.
- Produces: healthy local PostgreSQL with migrated `geo_platform` and clean `geo_migration_test`.

- [ ] **Step 1: Confirm Docker Engine availability**

Run `docker version`. If access is blocked by the managed sandbox, request the narrowly scoped escalation needed for Docker commands. If Docker Desktop is stopped, report that condition rather than falling back to the remote database.

- [ ] **Step 2: Start only local PostgreSQL**

Run:

```powershell
docker compose -f docker-compose.local.yml up -d postgres
```

Expected: service starts or remains running; no backend API/worker/scheduler service starts.

- [ ] **Step 3: Wait for health and verify database isolation**

Run `docker compose -f docker-compose.local.yml ps` until `postgres` is healthy. Then use `docker compose -f docker-compose.local.yml exec -T postgres psql` to query `pg_database` for exactly the required application/test databases. Do not query any remote server.

- [ ] **Step 4: Validate and apply migrations to the development database**

From the repository root, run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini current
```

Expected: all commands exit `0`, and `current` reports the same revision as `heads`. Environment loading must resolve `DATABASE_URL` to localhost before running upgrade.

### Task 4: Verify local-only testing and final scope

**Files:**
- Verify only; modify implementation files only if a failure proves the plan is incomplete.

**Interfaces:**
- Consumes: migrated local databases and repository test fixtures.
- Produces: evidence that SQLite tests remain isolated and PostgreSQL integration tests use only `geo_migration_test`.

- [ ] **Step 1: Run focused configuration and migration-helper tests**

Run with a workspace-local temp directory:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py backend\tests\test_migration_baseline.py --basetemp .pytest-tmp-local-db-focused
```

Expected: PASS, confirming ordinary tests still use test configuration without the local development database.

- [ ] **Step 2: Run PostgreSQL integration tests against the disposable database**

Set `MIGRATION_TEST_DATABASE_URL` in the command environment to the local `geo_migration_test` URL, then run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v -m integration backend\tests --basetemp .pytest-tmp-local-db-integration
```

Expected: tests connect to localhost, may recreate `geo_migration_test`, never target `geo_platform`, and pass. If an existing test asserts a historical migration head, diagnose the assertion against current migrations before making any out-of-scope change.

- [ ] **Step 3: Run final repository checks**

Run `git diff --check`, review the scoped diff, confirm `.env` is not tracked, confirm no tracked file contains the previous remote host captured during the initial read-only audit, and run `git status --short` to distinguish this task's files from pre-existing user changes.

- [ ] **Step 4: Report runtime state**

Leave local PostgreSQL running for subsequent development/tests unless the user asks to stop it. Report the local host/port, database names, migration revision, exact tests run, pass/fail counts, any skipped tests, and any Docker/image prerequisite that remains.
