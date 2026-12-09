#!/usr/bin/env bash
# Idempotent host prerequisites for tools/google_takeout.
#
# Safe to run on every fresh machine and on a machine that already has
# everything. It installs the 1Password CLI only when `op` is missing, syncs the
# uv environment, and verifies the real Chrome binary the pipeline drives.
#
# It deliberately does NOT download Playwright's bundled Chromium: Google binds
# a signed-in session to the machine's hardware key, so the profile is seeded by
# hand in the same real google-chrome build that automation later launches.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT="$ROOT/tools/google_takeout"

log() { printf '[google_takeout] %s\n' "$*"; }

log "checking Google Chrome"
if command -v google-chrome >/dev/null 2>&1; then
  log "chrome: $(google-chrome --version 2>/dev/null || echo present)"
elif [ -x /usr/local/bin/google-chrome ] || [ -x /usr/bin/google-chrome ]; then
  log "chrome: /usr/local/bin/google-chrome"
elif command -v chromium >/dev/null 2>&1 || [ -x /usr/local/bin/chromium ]; then
  log "chrome: chromium $(chromium --version 2>/dev/null || echo present)"
else
  cat >&2 <<'MSG'
[google_takeout] Google Chrome is required but was not found.
  Install it, or point the pipeline at a Chrome binary:
    sudo apt-get update && sudo apt-get install -y chromium-browser   # or google-chrome-stable
    export DONNA_CHROME_PATH=/path/to/google-chrome
MSG
  exit 1
fi

if command -v op >/dev/null 2>&1; then
  log "1Password CLI present: $(op --version 2>/dev/null || echo unknown)"
else
  case "$(uname -m)" in
    x86_64 | amd64) deb_arch=amd64 ;;
    aarch64 | arm64) deb_arch=arm64 ;;
    *)
      echo "[google_takeout] unsupported architecture $(uname -m) for the 1Password CLI" >&2
      exit 1
      ;;
  esac
  url="https://downloads.1password.com/linux/debian/${deb_arch}/stable/1password-cli-${deb_arch}-latest.deb"
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  log "installing 1Password CLI from $url"
  curl -fsSL "$url" -o "$tmp/1password-cli.deb"
  if ! sudo dpkg -i "$tmp/1password-cli.deb" >/dev/null 2>&1; then
    sudo apt-get install -f -y
  fi
  command -v op >/dev/null 2>&1 || {
    echo "[google_takeout] the 1Password CLI install did not put op on PATH" >&2
    exit 1
  }
  log "1Password CLI installed: $(op --version 2>/dev/null || echo unknown)"
fi

command -v uv >/dev/null 2>&1 || {
  echo "[google_takeout] uv is required; see tools/README.md" >&2
  exit 1
}
log "syncing the uv environment"
(cd "$PROJECT" && uv sync --quiet)
log "uv environment ready at $PROJECT/.venv"

if [ -z "${OP_SERVICE_ACCOUNT_TOKEN:-}" ]; then
  log "note: OP_SERVICE_ACCOUNT_TOKEN is unset; the seeded-profile mode needs no credential source."
fi
log "ok"
