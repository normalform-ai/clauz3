#!/usr/bin/env bash
# Run a clauz3 workspace UI for day-to-day testing. Used by `just stable` and
# `just try`; see docs/development/testing-builds.md.
set -euo pipefail

# Whether something accepts connections on 127.0.0.1:$1.
listening() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

# Explain who holds the port and how to stop it; never stop it ourselves.
port_in_use() {
    local port=$1 pids
    echo "Port $port is already in use; not starting another server." >&2
    pids=$(lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | sort -u | paste -sd' ' - || true)
    if [ -n "$pids" ]; then
        echo "It is held by: $(ps -o pid=,command= -p "${pids// /,}" 2>/dev/null || echo "$pids")" >&2
        echo "Stop it with Ctrl-C in its terminal, or: kill $pids" >&2
    else
        echo "Stop the server on that port (Ctrl-C in its terminal), then retry." >&2
    fi
    exit 1
}

stable() {
    local bridges=${1:-}
    local repo=${CLAUZ3_STABLE_REPO:-$HOME/repos/clauz3}
    local dir=${CLAUZ3_STABLE_DIR:-$HOME/repos/stuff}
    local port=${CLAUZ3_STABLE_PORT:-8765}
    local slack=${CLAUZ3_STABLE_SLACK_REPO:-$HOME/repos/clauz3-tools-slack}
    local branch
    branch=$(git -C "$repo" rev-parse --abbrev-ref HEAD)
    if [ "$branch" != main ]; then
        echo "$repo is on '$branch', not main; switch it to main first." >&2
        exit 1
    fi
    if [ -n "$(git -C "$repo" status --porcelain)" ]; then
        echo "$repo has uncommitted changes; commit or discard them first." >&2
        git -C "$repo" status --short >&2
        exit 1
    fi
    if listening "$port"; then
        port_in_use "$port"
    fi
    git -C "$repo" pull --ff-only
    local with=()
    if [ -d "$slack" ]; then
        with=(--with-editable "$slack")
    fi
    uv tool install --no-sources --editable "$repo" ${with[@]+"${with[@]}"} --reinstall
    cd "$dir"
    echo "Serving stable clauz3 ($(git -C "$repo" rev-parse --short HEAD)) in $dir on port $port."
    echo "Stop it with Ctrl-C."
    CLAUZ3_BRIDGES=$bridges exec clauz3 ui --port "$port"
}

try() {
    local target=${1:?usage: just try <branch|PR number|worktree path> [dir]}
    local dir=${2:-}
    local port=${CLAUZ3_TRY_PORT:-8766}
    while listening "$port"; do
        port=$((port + 1))
    done
    if [ -z "$dir" ]; then
        local tmp=${TMPDIR:-/tmp}
        dir=$(mktemp -d "${tmp%/}/clauz3-try.XXXXXX")
    fi
    mkdir -p "$dir"
    local command
    if [ -d "$target" ]; then
        target=$(cd "$target" && pwd)
        command=(uv run --project "$target" clauz3)
    else
        local ref=$target
        if [[ $target =~ ^[0-9]+$ ]]; then
            ref=$(gh pr view "$target" --repo normalform-ai/clauz3 --json headRefOid --jq .headRefOid)
        fi
        command=(uvx --from "git+https://github.com/normalform-ai/clauz3@$ref" clauz3)
    fi
    cd "$dir"
    echo "Trying clauz3 from $target in $dir on port $port (the global install is untouched)."
    echo "Stop it with Ctrl-C, or: kill $$"
    exec "${command[@]}" ui --port "$port"
}

"$@"
