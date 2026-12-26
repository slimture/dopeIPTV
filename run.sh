#!/usr/bin/env bash
# The newest dopeIPTV straight from this checkout, on Linux and macOS:
#
#   ./run.sh            fetch what is new, make ready what is missing, start
#   ./run.sh --as-is    the same without fetching
#
# Everything it needs is made inside the checkout: the Python packages in
# .venv, the player in player/target. The player is built again only when its
# source changed. The log is on screen and in .venv/dopeiptv.log.
set -euo pipefail

main() {
    cd "$(dirname "${BASH_SOURCE[0]}")"
    if [ "${1:-}" = "--as-is" ]; then
        shift
    else
        git pull --ff-only
    fi

    if [ ! -x .venv/bin/python ]; then
        local python=""
        for p in python3.14 python3.13 python3.12 python3.11 python3; do
            if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
                python=$p
                break
            fi
        done
        [ -n "$python" ] || { echo "Python 3.11 or newer is needed: https://www.python.org/downloads/" >&2; exit 1; }
        "$python" -m venv .venv
    fi
    if ! cmp -s requirements.txt .venv/requirements.done; then
        .venv/bin/python -m pip install --quiet --upgrade -r requirements.txt
        cp requirements.txt .venv/requirements.done
    fi

    local library=libdopeplayer.so target source
    [ "$(uname)" != Darwin ] || library=libdopeplayer.dylib
    source=$(git rev-parse HEAD:player)
    if [ ! -f "player/target/release/$library" ] || [ "$(cat .venv/player.done 2>/dev/null)" != "$source" ]; then
        echo "Building the player - a few minutes, only when it changed ..."
        if command -v cargo >/dev/null; then
            (cd player && cargo build --release --lib --no-default-features)
        else
            # No Rust here: the one the packages are built with, checked by
            # its SHA-256 and thrown away afterwards.
            rm -rf .venv/player
            .venv/bin/python packaging/own_player.py build .venv/player --any-glibc
            target=$(find .venv/player -name "$library" | head -n 1)
            mkdir -p player/target/release
            cp "$target" "player/target/release/$library"
        fi
        echo "$source" > .venv/player.done
    fi

    export DOPEIPTV_LOG="${DOPEIPTV_LOG:-debug}" DOPEIPTV_LOG_FILE="${DOPEIPTV_LOG_FILE:-$PWD/.venv/dopeiptv.log}"
    # git config dopeiptv.logto user@host:path/to/file - the log goes there over
    # SSH too while the app runs (with a key, never asking for a password). Kept
    # in this clone alone; without it nothing is sent.
    local to tail="" code=0
    to=$(git config --local dopeiptv.logto || true)
    [ -n "$to" ] || exec .venv/bin/python dopeiptv.py "$@"
    (umask 077 && touch "$DOPEIPTV_LOG_FILE")
    (
        trap '' INT             # Ctrl+C ends the app first: its last lines go too
        exec tail -n 0 -F "$DOPEIPTV_LOG_FILE" 2>/dev/null
    ) > >(
        trap '' INT
        ssh -o BatchMode=yes -o ConnectTimeout=5 -- "${to%%:*}" "umask 077; cat > $(printf %q "${to#*:}")" \
            || echo "The log is not sent to ${to%%:*} (the lines above say why)." >&2
    ) &
    tail=$!
    trap : INT
    .venv/bin/python dopeiptv.py "$@" || code=$?
    echo "run.sh: the app ended with code $code" >> "$DOPEIPTV_LOG_FILE"
    sleep 1
    kill "$tail" 2>/dev/null || true
    return "$code"
}

main "$@"
