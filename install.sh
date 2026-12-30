#!/usr/bin/env bash
# Install fuv-gemini for ONE person (you), on your own computer. See README.md.
set -euo pipefail
# Usage: ./install.sh [path/to/fuv-settings.json | sign-in address]   (a relative path is read from where you ran it)
SETTINGS_ARG=""
case "${1:-}" in
  http://*|https://*) SETTINGS_ARG="$1"; set -- ;;   # FUV's sign-in address: `fuv-gemini setup` reads it
esac
if [ -n "${1:-}" ]; then
  [ -f "$1" ] || { echo "No such file: $1 (the path to your fuv-settings.json)"; exit 1; }
  SETTINGS_ARG="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
fi
cd "$(dirname "$0")"
PW_VERSION=1.62.1

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || { echo "Needs Python 3.9+"; exit 1; }
command -v gcloud >/dev/null \
  || { echo "Needs the Google Cloud CLI (gcloud): https://cloud.google.com/sdk/docs/install"; exit 1; }

mkdir -p ~/.local/bin ~/.local/share/fuv-gemini/notes ~/.local/share/fuv-gemini/lib ~/.config/gcloud
rm -rf ~/.local/share/fuv-gemini/lib/fuv_gemini
cp -r fuv_gemini ~/.local/share/fuv-gemini/lib/
find ~/.local/share/fuv-gemini/lib -name __pycache__ -prune -exec rm -rf {} +
install -m 755 bin/fuv-gemini ~/.local/bin/fuv-gemini
install -m 644 check-page.js ~/.local/share/fuv-gemini/check-page.js
echo "installed: ~/.local/bin/fuv-gemini"

# Page checks (optional): Node 18+ and Playwright's Chromium.
if command -v node >/dev/null && [ "${SKIP_PAGE_CHECKS:-0}" != 1 ]; then
  ( cd ~/.local/share/fuv-gemini \
    && { [ -f package.json ] || npm init -y >/dev/null; } \
    && npm install --silent "playwright@$PW_VERSION" \
    && npx --yes "playwright@$PW_VERSION" install chromium ) \
    && echo "page checks: on" || echo "page checks: Playwright install failed (jobs still work, checks off)"
else
  echo "page checks: off (no node found; install Node 18+ and rerun to turn them on)"
fi

# The sign-in settings are not in the repo: they come from FUV's sign-in address, or a privately shared fuv-settings.json.
# With neither, setup asks the person for the address (or, with nobody at a terminal, says what to do and fails).
if [ -n "$SETTINGS_ARG" ]; then ~/.local/bin/fuv-gemini setup "$SETTINGS_ARG" || exit 1
else ~/.local/bin/fuv-gemini setup || exit 1; fi      # reads fuv-settings.json in this folder when it is there

case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH." ;; esac
cat <<'MSG'

Next:
  1. Sign in with YOUR FUV account:
       ~/.local/bin/fuv-gemini login
  2. Test:   fuv-gemini "say hi in five words"
  3. Add to Claude Code:
       claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp
MSG
