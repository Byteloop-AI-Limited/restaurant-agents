#!/usr/bin/env bash
# Zip a git project using git's own file list, so everything in .gitignore stays out.
#
# Works for any language. Copy it into a project's scripts/ folder, or run it from anywhere.
# Includes tracked files plus new untracked files that are not ignored, taken from the working
# folder (so uncommitted edits are included). .git history is never included.
# Usage: zip_project.sh [-o OUT_DIR] [PROJECT_DIR]
#   PROJECT_DIR  defaults to the folder above this script; must be inside a git repo
#   OUT_DIR      defaults to $ZIP_OUT_DIR, else <parent of PROJECT_DIR>/zips
#   ZIP_EXTRA_EXCLUDES  extra space-separated zip -x patterns, e.g. '*/data/* *.parquet'
# Output: OUT_DIR/<project>-<YYYYmmdd-HHMM>.zip
set -euo pipefail

# Tracked files this project still wants left out of the zip (zip -x patterns).
PROJECT_EXCLUDES=(
)

OUT_DIR="${ZIP_OUT_DIR:-}"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
while [ $# -gt 0 ]; do
  case "$1" in
    -o) OUT_DIR="$2"; shift ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) PROJECT_DIR="$(cd "$1" && pwd)" ;;
  esac
  shift
done

if ! git -C "$PROJECT_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "error: $PROJECT_DIR is not inside a git repo" >&2
  exit 1
fi

NAME="$(basename "$PROJECT_DIR")"
PARENT="$(dirname "$PROJECT_DIR")"
OUT_DIR="${OUT_DIR:-$PARENT/zips}"

# Safety net in case a secrets file was ever committed.
EXCLUDES=('*/.env' '*/.env.local' ${PROJECT_EXCLUDES[@]+"${PROJECT_EXCLUDES[@]}"})
# shellcheck disable=SC2206
[ -n "${ZIP_EXTRA_EXCLUDES:-}" ] && EXCLUDES+=($ZIP_EXTRA_EXCLUDES)

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
ZIP_PATH="$OUT_DIR/$NAME-$(date +%Y%m%d-%H%M).zip"
rm -f "$ZIP_PATH"
echo "zipping $NAME -> $ZIP_PATH"
cd "$PARENT"
git -C "$NAME" ls-files -z --cached --others --exclude-standard \
  | while IFS= read -r -d '' f; do
      # Skip tracked files deleted from the working folder.
      if [ -e "$NAME/$f" ] || [ -L "$NAME/$f" ]; then printf '%s\n' "$NAME/$f"; fi
    done \
  | sort -u \
  | zip -qy "$ZIP_PATH" -@ -x "${EXCLUDES[@]}"
echo "  size: $(du -h "$ZIP_PATH" | cut -f1), files: $(zipinfo -1 "$ZIP_PATH" | wc -l | tr -d ' ')"
