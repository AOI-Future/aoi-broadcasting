#!/usr/bin/env bash
# Compress source video(s) to broadcast intake spec and place into chN/video/.
# Spec (ops/suno-v6/video.md):
#   ffmpeg -c:v libx264 -crf 28 -r 10 -vf scale=1280:720 -an -movflags +faststart
#
# The streamer (main.py) plays ALL *.mp4 in video/ with VIDEO_SHUFFLE=true.
#
# Usage:
#   deploy_video.sh ch1 /path/to/input.mp4 [--week 2026-W48]
#   deploy_video.sh ch2 /path/to/dir_of_mp4s --replace-set --week 2026-W48
#   deploy_video.sh ch1 a.mp4 b.mp4 c.mp4 --append --no-restart
#
# Flags:
#   --replace-set  wipe existing clips then deploy (default when single file historically)
#   --append       keep existing clips; only add/overwrite by output name
#   --slot N       force slot suffix vNN in output name (single input)
#   --dry-run --week --music-root --no-restart

set -euo pipefail

CHANNEL="${1:?channel ch1|ch2}"
shift

DRY_RUN=0
WEEK="$(date +%Y-W%W)"
MUSIC_ROOT="${MUSIC_ROOT:-/opt/suno-mcp/music_data}"
COMPOSE_DIR="${COMPOSE_DIR:-$HOME/services/aoi-broadcasting}"
RESTART=1
MODE="replace-set" # replace-set | append
SLOT=""
INPUTS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --week) WEEK="${2:?}"; shift 2 ;;
    --music-root) MUSIC_ROOT="${2:?}"; shift 2 ;;
    --no-restart) RESTART=0; shift ;;
    --replace-set) MODE="replace-set"; shift ;;
    --append) MODE="append"; shift ;;
    --slot) SLOT="${2:?}"; shift 2 ;;
    -*) echo "unknown arg: $1" >&2; exit 2 ;;
    *)
      if [[ -d "$1" ]]; then
        while IFS= read -r -d '' f; do INPUTS+=("$f"); done < <(find "$1" -maxdepth 1 -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*.mkv' -o -iname '*.webm' \) -print0 | sort -z)
      else
        INPUTS+=("$1")
      fi
      shift
      ;;
  esac
done

case "$CHANNEL" in
  ch1|ch2) ;;
  *) echo "channel must be ch1 or ch2" >&2; exit 2 ;;
esac

if [[ ${#INPUTS[@]} -eq 0 ]]; then
  echo "usage: deploy_video.sh ch1|ch2 <file|dir> [more files...] [--replace-set|--append]" >&2
  exit 2
fi

VIDEO_DIR="$MUSIC_ROOT/$CHANNEL/video"
mkdir -p "$VIDEO_DIR"
SCRIPT_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
WORK="$SCRIPT_ROOT/ops/rotation/.vid-work-$$"
mkdir -p "$WORK"
chmod 777 "$WORK"
trap 'rm -rf "$WORK"' EXIT

run_ffmpeg() {
  local in_path="$1" out_path="$2"
  local abs_in in_dir in_base out_dir out_base
  abs_in="$(cd "$(dirname "$in_path")" && pwd)/$(basename "$in_path")"
  in_dir="$(dirname "$abs_in")"
  in_base="$(basename "$abs_in")"
  out_dir="$(cd "$(dirname "$out_path")" && pwd)"
  out_base="$(basename "$out_path")"

  # Prefer docker ffmpeg (host static builds have failed on this VPS).
  if command -v docker >/dev/null 2>&1 && docker image inspect aoi-broadcasting-ch1:latest >/dev/null 2>&1; then
    docker run --rm --user 0 \
      -v "$in_dir:/in:ro" \
      -v "$out_dir:/out" \
      --entrypoint ffmpeg \
      aoi-broadcasting-ch1:latest \
      -y -i "/in/$in_base" \
      -c:v libx264 -crf 28 -r 10 \
      -vf 'scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2' \
      -an -movflags +faststart \
      "/out/$out_base"
    return
  fi
  if command -v ffmpeg >/dev/null 2>&1; then
    ffmpeg -y -i "$in_path" \
      -c:v libx264 -crf 28 -r 10 \
      -vf 'scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2' \
      -an -movflags +faststart \
      "$out_path"
    return
  fi
  echo "ffmpeg not found (docker image or host)" >&2
  exit 1
}

docker_place() {
  local src="$1" dest_name="$2"
  docker run --rm --user 0 \
    -v "$(dirname "$src"):/src:ro" \
    -v "$VIDEO_DIR:/data" \
    alpine:3.20 \
    sh -c "cp /src/$(basename "$src") /data/$dest_name && chown 1000:1000 /data/$dest_name && chmod 644 /data/$dest_name"
}

out_name_for() {
  local idx="$1" src_base="$2"
  local week_safe="${WEEK//\//-}"
  local slot_part
  if [[ -n "$SLOT" && ${#INPUTS[@]} -eq 1 ]]; then
    printf -v slot_part "v%02d" "$SLOT"
  else
    printf -v slot_part "v%02d" "$idx"
  fi
  # Keep a hint of source stem (sanitized) for ops clarity
  local stem
  stem=$(echo "$src_base" | sed 's/\.[^.]*$//' | tr -c 'A-Za-z0-9._-' '_' | cut -c1-40)
  echo "${CHANNEL}_week_${week_safe}_${slot_part}_${stem}_compressed.mp4"
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] mode=$MODE channel=$CHANNEL week=$WEEK inputs=${#INPUTS[@]}"
  for i in "${!INPUTS[@]}"; do
    echo "  -> $(out_name_for $((i + 1)) "$(basename "${INPUTS[$i]}")")"
  done
  exit 0
fi

# Validate every input before touching the live set.
for src in "${INPUTS[@]}"; do
  [[ -f "$src" ]] || { echo "missing: $src" >&2; exit 1; }
done

# Encode everything into staging first; live clips stay untouched on failure.
OUT_NAMES=()
idx=0
for src in "${INPUTS[@]}"; do
  idx=$((idx + 1))
  out_name="$(out_name_for "$idx" "$(basename "$src")")"
  tmp="$WORK/out_${idx}.mp4"
  echo "encoding [$idx/${#INPUTS[@]}] $src -> $out_name"
  run_ffmpeg "$src" "$tmp"
  if [[ ! -s "$tmp" ]]; then
    echo "encode produced empty file for $src" >&2
    exit 1
  fi
  OUT_NAMES+=("$out_name")
done

# Clear set if requested (via docker when host FS is RO) — only after all encodes succeeded
if [[ "$MODE" == "replace-set" ]]; then
  echo "clearing $VIDEO_DIR"
  docker run --rm --user 0 -v "$VIDEO_DIR:/data" alpine:3.20 \
    sh -c 'rm -f /data/*.mp4 /data/*.mov /data/*.mkv /data/*.avi /data/*.webm /data/*.MP4 /data/*.MOV 2>/dev/null || true'
fi

idx=0
for out_name in "${OUT_NAMES[@]}"; do
  idx=$((idx + 1))
  tmp="$WORK/out_${idx}.mp4"
  if cp -f "$tmp" "$VIDEO_DIR/$out_name" 2>/dev/null; then
    chmod 644 "$VIDEO_DIR/$out_name" 2>/dev/null || true
  else
    docker_place "$tmp" "$out_name"
  fi
  echo "deployed $VIDEO_DIR/$out_name"
done

echo "active clips in $VIDEO_DIR:"
docker run --rm -v "$VIDEO_DIR:/data:ro" alpine:3.20 ls -lah /data

if [[ "$RESTART" -eq 1 ]]; then
  if [[ -d "$COMPOSE_DIR" ]] && { [[ -w "$COMPOSE_DIR" ]] || docker compose version >/dev/null 2>&1; }; then
    (
      cd "$COMPOSE_DIR"
      docker compose restart "$CHANNEL" || docker compose up -d "$CHANNEL"
    ) || docker restart "aoi-broadcasting-${CHANNEL}"
  else
    docker restart "aoi-broadcasting-${CHANNEL}" || \
      echo "note: restart skipped; restart ${CHANNEL} manually"
  fi
fi
