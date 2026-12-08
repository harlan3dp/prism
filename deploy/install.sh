#!/usr/bin/env bash
set -euo pipefail

usage='Usage: bash deploy/install.sh [virtualenv-directory]'
if [[ $# -gt 1 ]]; then
    printf '%s\n' "$usage" >&2
    exit 2
fi
if [[ ${1:-} == --help ]]; then
    printf '%s\n' "$usage"
    exit 0
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
venv=${1:-"${XDG_DATA_HOME:-"$HOME/.local/share"}/prism/venv"}

if [[ ! -e "$venv" && ! -L "$venv" ]]; then
    python=${PYTHON:-python3}
    "$python" -c '
import sys

if sys.version_info < (3, 11):
    sys.exit("Prism requires Python 3.11 or later.")
'
    "$python" -m venv -- "$venv"
fi

if [[ ! -f "$venv/pyvenv.cfg" || ! -x "$venv/bin/python" ]]; then
    printf 'Expected a Python virtual environment at %s\n' "$venv" >&2
    exit 1
fi

"$venv/bin/python" -c '
import sys

if sys.prefix == sys.base_prefix or sys.version_info < (3, 11):
    sys.exit("Prism requires a virtual environment with Python 3.11 or later.")
'
"$venv/bin/python" -m pip install --editable "${repo}[moonraker]"
"$venv/bin/python" -m pip check
printf 'Prism installed at %s/bin/prism\n' "$(cd -- "$venv" && pwd -P)"
