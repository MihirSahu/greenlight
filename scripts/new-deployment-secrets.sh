#!/usr/bin/env bash

set -euo pipefail

script_directory="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repository_root="$(CDPATH= cd -- "$script_directory/.." && pwd -P)"
destination="${1:-$repository_root/secrets}"
python_command="${PYTHON:-python3}"

"$python_command" "$script_directory/set-deployment-secret-permissions.py" --check

resolved_destination="$("$python_command" - "$repository_root" "$destination" <<'PY'
import os
import sys
from pathlib import Path

repository_root = Path(sys.argv[1]).resolve(strict=True)
candidate = Path(sys.argv[2]).expanduser()
if not candidate.is_absolute():
    candidate = repository_root / candidate
lexical_candidate = Path(os.path.abspath(candidate))

try:
    relative = lexical_candidate.relative_to(repository_root)
except ValueError as error:
    raise SystemExit("The secrets directory must remain inside the repository") from error
if not relative.parts:
    raise SystemExit("The secrets directory cannot be the repository root")

cursor = repository_root
for component in relative.parts:
    cursor /= component
    if cursor.is_symlink():
        raise SystemExit(f"The secrets directory cannot contain symbolic links: {cursor}")

resolved = lexical_candidate.resolve(strict=False)
try:
    resolved.relative_to(repository_root)
except ValueError as error:
    raise SystemExit("The resolved secrets directory must remain inside the repository") from error

print(resolved)
PY
)"

umask 077
mkdir -p -- "$resolved_destination"
chmod 700 "$resolved_destination"

secret_names=(
  postgres_password.txt
  database_url.txt
  workflow_service_token.txt
  youtube_encryption_key.txt
  openai_api_key.txt
  youtube_client_secret.txt
)

for secret_name in "${secret_names[@]}"; do
  secret_path="$resolved_destination/$secret_name"
  if [[ -e "$secret_path" || -L "$secret_path" ]]; then
    printf 'Refusing to overwrite existing secret: %s\n' "$secret_path" >&2
    exit 1
  fi
done

postgres_password="$("$python_command" -c 'import secrets; print(secrets.token_hex(24))')"
workflow_service_token="$("$python_command" -c 'import secrets; print(secrets.token_hex(32))')"
youtube_encryption_key="$("$python_command" -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"

set -o noclobber

write_secret() {
  local secret_path="$resolved_destination/$1"
  local secret_value="$2"
  (umask 077; printf '%s' "$secret_value" > "$secret_path")
  chmod 600 "$secret_path"
}

write_secret postgres_password.txt "$postgres_password"
write_secret database_url.txt "postgresql://greenlight:$postgres_password@postgres:5432/greenlight"
write_secret workflow_service_token.txt "$workflow_service_token"
write_secret youtube_encryption_key.txt "$youtube_encryption_key"
write_secret openai_api_key.txt ""
write_secret youtube_client_secret.txt ""

"$python_command" "$script_directory/set-deployment-secret-permissions.py" "$resolved_destination"

printf 'Deployment secret files created in %s\n' "$resolved_destination"
printf 'Populate optional API credential files before enabling those integrations.\n'
