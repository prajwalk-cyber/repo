#!/usr/bin/env bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

export PATH="$HOME/.local/bin:$PATH"

if [ -d "$DIR/.venv" ]; then
    source "$DIR/.venv/bin/activate"
fi

exec python3 tunnel.py "$@"
