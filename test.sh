#!/bin/sh
# Runs tests/ inside a ha-glados checkout next to this folder, with its test house.
set -e
here=$(cd "$(dirname "$0")" && pwd)
glados=${GLADOS:-$here/../ha-glados}
link="$glados/tests/test_zz_glados_modules_repo.py"
ln -sf "$here/tests/test_modules.py" "$link"
trap 'rm -f "$link"' EXIT
cd "$glados" && .venv/bin/python -m pytest -q "$link" "$@"
