#!/usr/bin/env bash
# Install fuv-gemini for ONE person (you), on your own computer. See README.md.
set -euo pipefail
# Usage: ./install.sh [path/to/fuv-settings.json]   (a relative path is read from where you ran it)
SETTINGS_ARG=""
NEED_FILE='You need a private file, fuv-settings.json. It tells Google where FUV signs in (the workforce pool and provider)
and which Gemini to use. The Gemini Enterprise link cannot replace it. Ask an FUV student who already uses
fuv-gemini to run "fuv-gemini setup --share" and send you the file.'
case "${1:-}" in
  http://*|https://*) echo "This is a link, not a file: $1"; echo "$NEED_FILE"; exit 1 ;;
esac
if [ -n "${1:-}" ]; then
  [ -f "$1" ] || { echo "No such file: $1"; echo "$NEED_FILE"; exit 1; }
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

# FUV's ids are not in the repo: they come from the privately shared fuv-settings.json.
SETTINGS_FILE="${SETTINGS_ARG:-fuv-settings.json}"
if [ -f "$SETTINGS_FILE" ]; then ~/.local/bin/fuv-gemini setup "$SETTINGS_FILE" || exit 1
elif grep -qs '"project"' ~/.local/share/fuv-gemini/settings.json \
  && [ -f "${CLOUDSDK_CONFIG:-$HOME/.config/gcloud}/fuv-wif-login.json" ]; then echo "FUV settings: already saved"
else
  printf '\nNOT READY: the program is installed, but it cannot sign in or reach Gemini yet.\n%s\nThen run: ./install.sh path/to/fuv-settings.json\n' "$NEED_FILE"
  exit 1
fi

case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH." ;; esac
cat <<'MSG'

Next:
  1. Sign in with YOUR FUV account:
       gcloud auth login --login-config=$HOME/.config/gcloud/fuv-wif-login.json
  2. Test:   fuv-gemini "say hi in five words"
  3. Add to Claude Code:
       claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp
MSG
