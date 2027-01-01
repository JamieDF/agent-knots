#!/usr/bin/env bash
#
# agent-knots installer.
#
# Run from inside a cloned checkout:
#   git clone https://github.com/jamiedf/agent-knots.git
#   cd agent-knots
#   ./install.sh                  # standard install
#   ./install.sh --with-containers  # also verify Docker/Podman & pre-build sandbox image
#
# Installs uv if missing, syncs Python dependencies, builds the web
# cockpit frontend (if Node is available), and installs the `agent-knots`
# command globally via `uv tool install`. Safe to re-run.
set -euo pipefail

WITH_CONTAINERS=0
for arg in "$@"; do
    case "$arg" in
        --with-containers) WITH_CONTAINERS=1 ;;
        -h|--help)
            echo "Usage: ./install.sh [--with-containers]"
            echo "  --with-containers   Check Docker/Podman and pre-build the default sandbox image."
            exit 0
            ;;
        *)
            echo "Unknown option: $arg (use --help)" >&2
            exit 1
            ;;
    esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

info() { printf -- '→ %s\n' "$1"; }
ok()   { printf -- '✓ %s\n' "$1"; }
warn() { printf -- '⚠ %s\n' "$1" >&2; }
die()  { printf -- '✗ %s\n' "$1" >&2; exit 1; }

echo "agent-knots install"
echo "===================="
echo ""

# ── uv ────────────────────────────────────────────────────────────────

if ! command -v uv &>/dev/null; then
    info "uv not found — installing (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # Pick up uv on PATH for the rest of this script without a new shell.
    [ -f "$HOME/.local/bin/env" ] && . "$HOME/.local/bin/env"
    export PATH="$HOME/.local/bin:$PATH"
    command -v uv &>/dev/null || die "uv install finished but 'uv' still isn't on PATH. Open a new shell and re-run ./install.sh."
fi
ok "uv found: $(uv --version)"

# ── python dependencies ──────────────────────────────────────────────

info "Installing Python dependencies (uv sync)..."
uv sync
ok "Python dependencies installed"

# ── frontend ─────────────────────────────────────────────────────────

if command -v npm &>/dev/null; then
    info "Building the web cockpit frontend..."
    ( cd frontend && npm ci && npm run build )
    ok "Frontend built"
else
    warn "npm not found — skipping the web cockpit frontend build."
    warn "The web cockpit will fall back to a minimal shell with no setup wizard."
    warn "Install Node.js (https://nodejs.org), then run: cd frontend && npm ci && npm run build"
fi

# ── CLI command ──────────────────────────────────────────────────────

info "Installing the agent-knots command (uv tool install)..."
constraints="$(mktemp)"
trap 'rm -f "$constraints"' EXIT
uv export --frozen --no-dev --no-emit-project --no-hashes --output-file "$constraints"
uv tool install --editable . --reinstall --constraints "$constraints"
rm -f "$constraints"
trap - EXIT
ok "agent-knots command installed"

# ── optional container runtime setup ─────────────────────────────────

if [ "$WITH_CONTAINERS" -eq 1 ]; then
    echo ""
    info "Checking Docker / Podman for container runtime..."
    if command -v docker &>/dev/null && docker info &>/dev/null; then
        ok "Docker detected: $(docker info --format '{{.ServerVersion}}' 2>/dev/null || docker --version)"
        info "Pre-building default agent-knots sandbox image (cached locally)..."
        uv run python -c "
from agent_knots.container import detect_engine, ensure_image, sandbox_dockerfile_path, sandbox_image_tag
info = detect_engine('auto')
df = sandbox_dockerfile_path()
res = ensure_image(info.engine, sandbox_image_tag(), dockerfile=df, context_dir=df.parent)
print(f'Image ready: {res[\"image\"]} (built={res[\"built\"]}, {res[\"duration_s\"]}s)')
"
        ok "Container sandbox image ready"
    elif command -v podman &>/dev/null && podman info &>/dev/null; then
        ok "Podman detected: $(podman --version)"
        info "Pre-building default agent-knots sandbox image (cached locally)..."
        uv run python -c "
from agent_knots.container import detect_engine, ensure_image, sandbox_dockerfile_path, sandbox_image_tag
info = detect_engine('auto')
df = sandbox_dockerfile_path()
res = ensure_image(info.engine, sandbox_image_tag(), dockerfile=df, context_dir=df.parent)
print(f'Image ready: {res[\"image\"]} (built={res[\"built\"]}, {res[\"duration_s\"]}s)')
"
        ok "Container sandbox image ready"
    else
        warn "Neither a running Docker nor Podman daemon was found."
        warn "Install one to use Container runtime, then re-run ./install.sh --with-containers (or build from Settings → Containers):"
        warn "  Ubuntu/Debian: sudo apt-get update && sudo apt-get install -y docker.io && sudo usermod -aG docker \$USER"
        warn "  macOS:         brew install --cask docker   (or: brew install podman)"
    fi
fi

# ── done ─────────────────────────────────────────────────────────────

echo ""
echo "===================="
if command -v agent-knots &>/dev/null; then
    ok "Install complete."
else
    ok "Install complete, but 'agent-knots' isn't on PATH in this shell yet."
    warn 'Add this to your shell profile (~/.bashrc, ~/.zshrc, ...), then open a new shell:'
    warn '  export PATH="$HOME/.local/bin:$PATH"'
fi
echo ""
echo "Next:"
echo "  agent-knots launch"
echo ""
echo "First launch opens a setup wizard to configure your model provider"
echo "(API key, model, base URL) in the browser."
echo ""
echo "To skip the wizard — scripted installs, CI, containers — either:"
echo "  - export AGENT_KNOTS_API_KEY=... AGENT_KNOTS_MODEL=... before launch, or"
echo "  - or configure a provider in the Settings screen after first launch"
if [ "$WITH_CONTAINERS" -eq 0 ]; then
    echo ""
    echo "Optional: pre-build the Docker/Podman sandbox image up front with:"
    echo "  ./install.sh --with-containers"
fi
