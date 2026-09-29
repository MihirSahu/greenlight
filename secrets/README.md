# Deployment secrets

The Linux deployment Compose stack reads secret values from this directory and mounts them under
`/run/secrets` in the containers. Only this README is committed. Generate the required files with
`./scripts/new-deployment-secrets.sh` on Linux with `setfacl` installed, then add the optional OpenAI
and YouTube credentials directly to their generated files. The generator uses an owner-only
directory and grants container UID 1001 read access to app secrets through a POSIX ACL. It rejects
symbolic-link paths and refuses to overwrite existing values. The PostgreSQL password stays
owner-only. After editing or restoring files, run `python3 scripts/set-deployment-secret-permissions.py`
to restore the ACLs without changing credentials. The deployment smoke script also reapplies them.

Never commit or copy these values into `.env`, Compose YAML, screenshots, logs, or support reports.

The separate local Compose stack derives its ignored `secrets/local-dev/` files from the local
`.env` using `python3 scripts/prepare-local-compose.py`. Keep those local credentials separate from
deployment secrets.
