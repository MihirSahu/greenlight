# Native PostgreSQL setup

Phase 1 deliberately does not include a development container. Create a PostgreSQL database and role with your normal local administration tooling, then put its URL in the repository-root `.env` file.

The recommended local names match `.env.example`:

```sql
CREATE ROLE greenlight WITH LOGIN PASSWORD 'choose-a-local-password';
CREATE DATABASE greenlight OWNER greenlight;
```

Run `pnpm db:migrate` from the repository root to apply the Drizzle-owned domain schema. On first workflow-service startup, Python creates the dedicated `langgraph` schema and LangGraph checkpoint tables. The configured database role therefore needs `CREATE` permission on the database during initial setup.

Do not manually modify either schema. Add domain changes through Drizzle migrations; let the Python checkpoint package migrate only its `langgraph` tables.
