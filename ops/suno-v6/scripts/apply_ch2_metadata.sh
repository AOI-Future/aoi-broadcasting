#!/usr/bin/env bash
# Merge Liquid DnB metadata into live .env.ch2 (requires write access to compose dir).
set -euo pipefail
COMPOSE_DIR="${COMPOSE_DIR:-$HOME/services/aoi-broadcasting}"
ENV_FILE="$COMPOSE_DIR/.env.ch2"
EXAMPLE="$(cd "$(dirname "$0")/.." && pwd)/ch2-broadcast-metadata.env.example"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "missing $ENV_FILE" >&2
  exit 1
fi
if [[ ! -w "$ENV_FILE" ]]; then
  echo "cannot write $ENV_FILE — run as shugo" >&2
  exit 1
fi

while IFS= read -r line; do
  [[ -z "$line" || "$line" =~ ^# ]] && continue
  key="${line%%=*}"
  if KEY="$key" awk 'index($0, ENVIRON["KEY"] "=") == 1 { found = 1 } END { exit !found }' "$ENV_FILE"; then
    # Literal replacement (no sed): values may contain &, |, \ etc.
    tmp="$(mktemp "$ENV_FILE.XXXXXX")"
    KEY="$key" LINE="$line" awk '
      index($0, ENVIRON["KEY"] "=") == 1 { print ENVIRON["LINE"]; next }
      { print }
    ' "$ENV_FILE" > "$tmp"
    cat "$tmp" > "$ENV_FILE"   # keep inode/permissions of the live env file
    rm -f "$tmp"
  else
    printf '\n%s\n' "$line" >> "$ENV_FILE"
  fi
done < "$EXAMPLE"

cd "$COMPOSE_DIR"
docker compose up -d ch2
echo "updated $ENV_FILE and recreated/reloaded ch2"
