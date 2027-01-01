# Local PostgreSQL setup

For local development, follow the [containerized setup](../../docs/development.md#containerized-local-development) to run PostgreSQL, the workflow service, FFmpeg, and the web app in Docker. The [native setup](../../docs/development.md#native-local-setup-alternative) runs the app services on macOS and can use a PostgreSQL container.

## Native PostgreSQL alternative

If you prefer an existing native PostgreSQL 16+ installation, create a role and database with your local administration tooling, then set the repository-root `.env` file's `DATABASE_URL` to match. The recommended names are:

```sql
CREATE ROLE greenlight WITH LOGIN PASSWORD 'choose-a-local-password';
CREATE DATABASE greenlight OWNER greenlight;
```

```dotenv
DATABASE_URL=postgresql://greenlight:choose-a-local-password@127.0.0.1:5432/greenlight
```

Run `sfw pnpm db:migrate` from the repository root to apply the Drizzle-owned domain schema. On first workflow-service startup, Python creates the dedicated `langgraph` schema and LangGraph checkpoint tables. The configured database role therefore needs `CREATE` permission on the database during initial setup.

Do not manually modify either schema. Add domain changes through Drizzle migrations; let the Python checkpoint package migrate only its `langgraph` tables.
