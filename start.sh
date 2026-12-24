#!/bin/sh
# Starts the program. The first start downloads what it needs into this folder; nothing is installed in the system.
set -eu
cd "$(dirname "$0")"
export UV_UNMANAGED_INSTALL="$PWD/.tools" UV_PYTHON_INSTALL_DIR="$PWD/.tools/python" UV_CACHE_DIR="$PWD/.tools/cache"
if [ ! -x .tools/uv ]; then
  echo "The first start takes a few minutes: Python and the libraries are being downloaded."
  curl -LsSf https://astral.sh/uv/0.13.13/install.sh | sh
fi
exec .tools/uv run --quiet --frozen --no-dev --python 3.12 weyvox-phone-agent "$@"
