#!/usr/bin/env bash
set -euo pipefail

usage='Usage: bash deploy/install.sh [--render-services | --install-services]
       [--layout FILE --device NAME [--device NAME ...]] [virtualenv-directory]

--render-services  Write reviewable units to the printer account config directory.
--install-services Offer to install each generated unit into /etc/systemd/system.'
render_services=false
service_args=()
venv_path=
while [[ $# -gt 0 ]]; do
    case $1 in
        --help) printf '%s\n' "$usage"; exit 0 ;;
        --render-services) render_services=true; shift ;;
        --install-services)
            render_services=true
            service_args+=(--install)
            shift
            ;;
        --layout|--device)
            if [[ $# -lt 2 || -z $2 || $2 == --* ]]; then
                printf '%s requires a value.\n' "$1" >&2
                exit 2
            fi
            service_args+=("$1=$2")
            shift 2
            ;;
        *)
            if [[ $1 == --* || -n $venv_path ]]; then
                printf '%s\n' "$usage" >&2
                exit 2
            fi
            venv_path=$1
            shift
            ;;
    esac
done
if ! $render_services && [[ ${#service_args[@]} -gt 0 ]]; then
    printf '%s\n' 'Service options require --render-services or --install-services.' >&2
    exit 2
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
venv=${venv_path:-"${XDG_DATA_HOME:-"$HOME/.local/share"}/prism/venv"}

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
if $render_services; then
    "$venv/bin/python" "$repo/deploy/render_services.py" "${service_args[@]}" -- "$venv"
fi
printf 'Prism installed at %s/bin/prism\n' "$(cd -- "$venv" && pwd -P)"
