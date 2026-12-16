#!/bin/sh
# Runs tests/ inside a ha-glados checkout next to this folder, with its test house.
set -e
here=$(cd "$(dirname "$0")" && pwd)
glados=${GLADOS:-$here/../ha-glados}
links=""
for test in "$here"/tests/test_*.py; do
  link="$glados/tests/test_zz_repo_$(basename "$test")"
  ln -sf "$test" "$link"
  links="$links $link"
done
trap 'rm -f $links' EXIT
cd "$glados" && .venv/bin/python -m pytest -q $links "$@"
