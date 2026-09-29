#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPOSITORY_ROOT"

export LOCAL_UID="$(id -u)"
export LOCAL_GID="$(id -g)"

# Keep Compose's global options separate so config and startup use the same inputs.
compose_options=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ansi|--env-file|-f|--file|--parallel|--profile|--progress|--project-directory|-p|--project-name)
      [[ $# -ge 2 ]] || { printf 'Missing value for %s\n' "$1" >&2; exit 2; }
      compose_options+=("$1" "$2")
      shift 2
      ;;
    --ansi=*|--env-file=*|--file=*|--parallel=*|--profile=*|--progress=*|--project-directory=*|--project-name=*|-f?*|-p?*|--all-resources|--compatibility|--dry-run)
      compose_options+=("$1")
      shift
      ;;
    -*)
      printf 'Unsupported global option: %s\n' "$1" >&2
      exit 2
      ;;
    *) break ;;
  esac
done

case "${1:-}" in
  up|run|create|start|restart|unpause|scale|watch)
    # Compose also accepts global options after the command. Require config
    # overrides before it so startup cannot silently differ from preflight.
    skip_value=false
    for argument in "${@:2}"; do
      if [[ "$skip_value" == true ]]; then
        skip_value=false
        continue
      fi
      [[ "$argument" != -- ]] || break
      if [[ "$1" == run ]]; then
        case "$argument" in
          --ansi|--parallel|--progress|--cap-add|--cap-drop|--entrypoint|-e|--env|--env-from-file|-l|--label|--name|-p|--publish|--pull|-u|--user|-v|--volume|-w|--workdir)
            skip_value=true
            continue
            ;;
          --ansi=*|--parallel=*|--progress=*|--cap-add=*|--cap-drop=*|--entrypoint=*|--env=*|--env-from-file=*|--label=*|--name=*|--publish=*|--pull=*|--user=*|--volume=*|--workdir=*|-[elpuvw]?*) continue ;;
          -d|-i|-T|-q|-P|-h|--build|--detach|--dry-run|--interactive|--interactive=*|--no-deps|--no-tty|--no-tty=*|--quiet|--quiet-build|--quiet-pull|--remove-orphans|--rm|--service-ports|--use-aliases|--help) continue ;;
          # Everything after the service name belongs to the container command.
          [!-]*) break ;;
        esac
      fi
      case "$argument" in
        --env-file|--env-file=*|-f|-f?*|--file|--file=*|--profile|--profile=*|--project-directory|--project-directory=*|-p|-p?*|--project-name|--project-name=*|--compatibility|--all-resources) ;;
        *)
          if [[ "$1" == run ]]; then
            printf 'Unsupported run option (use separate short flags): %s\n' "$argument" >&2
            exit 2
          fi
          continue
          ;;
      esac
      printf 'Place Compose global options before the command: %s\n' "$argument" >&2
      exit 2
    done
    docker compose --file compose.local.yaml ${compose_options[@]+"${compose_options[@]}"} config --format json \
      | python3 scripts/validate-local-compose-mounts.py
    ;;
esac

exec docker compose --file compose.local.yaml ${compose_options[@]+"${compose_options[@]}"} "$@"
