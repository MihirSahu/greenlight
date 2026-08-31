# Deployment secrets

Compose reads secret values from this directory and mounts them under `/run/secrets` in the
containers. Only this README is committed. Generate the required files with
`scripts/New-DeploymentSecrets.ps1`, then add the optional OpenAI and YouTube credentials directly
to their generated files. The generator applies protected Windows ACLs to the directory and every
secret file so they do not inherit the repository's broader permissions.

Never commit or copy these values into `.env`, Compose YAML, screenshots, logs, or support reports.
