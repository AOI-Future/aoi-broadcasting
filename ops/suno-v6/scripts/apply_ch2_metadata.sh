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
  if grep -q "^${key}=" "$ENV_FILE"; then
    sed -i "s|^${key}=.*|${line}|" "$ENV_FILE"
  else
    printf '\n%s\n' "$line" >> "$ENV_FILE"
  fi
done < "$EXAMPLE"

cd "$COMPOSE_DIR"
docker compose up -d ch2
echo "updated $ENV_FILE and recreated/reloaded ch2"
