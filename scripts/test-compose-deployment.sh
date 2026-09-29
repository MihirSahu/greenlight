#!/usr/bin/env bash

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: ./scripts/test-compose-deployment.sh --source-root PATH [--gpu] [--skip-build]
EOF
}

source_root=""
use_gpu=false
skip_build=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source-root)
      [[ $# -ge 2 ]] || { usage >&2; exit 2; }
      source_root="$2"
      shift 2
      ;;
    --gpu)
      use_gpu=true
      shift
      ;;
    --skip-build)
      skip_build=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

[[ -n "$source_root" ]] || { usage >&2; exit 2; }
[[ -d "$source_root" ]] || { printf 'SOURCE_ROOT must be an existing directory: %s\n' "$source_root" >&2; exit 1; }

script_directory="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repository_root="$(CDPATH= cd -- "$script_directory/.." && pwd -P)"
source_root="$(CDPATH= cd -- "$source_root" && pwd -P)"

required_secrets=(
  postgres_password.txt
  database_url.txt
  workflow_service_token.txt
  openai_api_key.txt
  youtube_client_secret.txt
  youtube_encryption_key.txt
)
for secret_name in "${required_secrets[@]}"; do
  secret_path="$repository_root/secrets/$secret_name"
  [[ -f "$secret_path" && ! -L "$secret_path" ]] || {
    printf 'Missing or unsafe deployment secret: %s\n' "$secret_path" >&2
    exit 1
  }
done

python3 "$script_directory/set-deployment-secret-permissions.py"

export SOURCE_ROOT="$source_root"
compose_arguments=(compose --file compose.yaml)
if [[ "$use_gpu" == true ]]; then
  compose_arguments+=(--file compose.gpu.yaml)
fi

(
  cd "$repository_root"
  docker "${compose_arguments[@]}" config --quiet
  if [[ "$skip_build" == false ]]; then
    docker "${compose_arguments[@]}" build
  fi
  docker "${compose_arguments[@]}" up --detach --wait
  web_port="${WEB_PORT:-3000}"
  curl --fail --silent --show-error "http://127.0.0.1:$web_port/api/health" >/dev/null
  docker "${compose_arguments[@]}" ps
)

printf 'Compose smoke test passed. Services remain running for inspection.\n'
