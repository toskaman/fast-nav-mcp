#!/usr/bin/env sh
# One-command macOS / Linux POSIX installer for FastNavMCP + Cross-Agent Token Shield.
# Usage:
#   ./install.sh                  # Build, install to ~/.local/bin, sync installed agents, verify
#   ./install.sh --all-agents     # Also initialize configs for agents not yet installed
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
INSTALL_DIR="${HOME}/.local/bin"
INSTALL_BIN="${INSTALL_DIR}/fast-nav-mcp"
ONLY_INSTALLED_FLAG="--only-installed"

for arg in "$@"; do
    case "$arg" in
        --all-agents)
            ONLY_INSTALLED_FLAG=""
            ;;
        -h|--help)
            printf "Usage: %s [--all-agents]\n" "$0"
            printf "  --all-agents   Configure all supported agent paths even if not yet installed.\n"
            exit 0
            ;;
        *)
            printf "Unknown argument: %s\n" "$arg" >&2
            exit 2
            ;;
    esac
done

# 1. Check prerequisites
if ! command -v cargo >/dev/null 2>&1; then
    printf "[ERROR] cargo not found. Install Rust from https://rustup.rs/ and re-run.\n" >&2
    exit 1
fi

PYTHON_BIN=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    printf "[ERROR] Python 3.11+ is required but was not found on PATH.\n" >&2
    exit 1
fi

# 2. Build release binary
printf "==> Building fast-nav-mcp (release, --locked)...\n"
(cd "$SCRIPT_DIR" && cargo build --release --locked)

BUILT_BIN="${SCRIPT_DIR}/target/release/fast-nav-mcp"
if [ ! -f "$BUILT_BIN" ]; then
    printf "[ERROR] Expected binary not found at %s\n" "$BUILT_BIN" >&2
    exit 1
fi

# 3. Install binary to ~/.local/bin/fast-nav-mcp
printf "==> Installing binary to %s...\n" "$INSTALL_BIN"
mkdir -p "$INSTALL_DIR"
cp "$BUILT_BIN" "${INSTALL_BIN}.tmp"
chmod 755 "${INSTALL_BIN}.tmp"
mv -f "${INSTALL_BIN}.tmp" "$INSTALL_BIN"

printf "[OK] %s (%s)\n" "$("$INSTALL_BIN" --version)" "$("$INSTALL_BIN" --schema-stats)"

case ":${PATH}:" in
    *":${INSTALL_DIR}:"*) ;;
    *)
        printf "[NOTE] %s is not in your PATH. Add it to your shell profile if you want to invoke fast-nav-mcp directly.\n" "$INSTALL_DIR"
        ;;
esac

# 4. Sync agents & verify
printf "==> Synchronizing agents, rules, skills, and fail-open Claude hooks...\n"
if [ -n "$ONLY_INSTALLED_FLAG" ]; then
    "$PYTHON_BIN" "${SCRIPT_DIR}/scripts/sync_agents.py" --apply "$ONLY_INSTALLED_FLAG" --binary "$INSTALL_BIN"
    printf "==> Verifying installation...\n"
    "$PYTHON_BIN" "${SCRIPT_DIR}/scripts/sync_agents.py" --verify "$ONLY_INSTALLED_FLAG" --binary "$INSTALL_BIN"
else
    "$PYTHON_BIN" "${SCRIPT_DIR}/scripts/sync_agents.py" --apply --binary "$INSTALL_BIN"
    printf "==> Verifying installation...\n"
    "$PYTHON_BIN" "${SCRIPT_DIR}/scripts/sync_agents.py" --verify --binary "$INSTALL_BIN"
fi

printf "[OK] FastNavMCP installed and verified! Restart your AI editor/CLI to activate.\n"
