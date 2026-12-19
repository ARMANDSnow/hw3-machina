#!/bin/zsh
cd -- "${0:A:h}" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v uv >/dev/null; then
    exec uv run --no-project --python 3.12 --with httpx==0.29.0 -m web.live --port 8767
else
    exec python3 -m web.live --port 8767
fi
