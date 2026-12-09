#!/usr/bin/env bash
set -euo pipefail

usage='Usage: bash deploy/update.sh [--bundle FILE] [--venv DIRECTORY]'
bundle=
venv=
while [[ $# -gt 0 ]]; do
    case $1 in
        --help)
            printf '%s\n' "$usage"
            exit 0
            ;;
        --bundle|--venv)
            if [[ $# -lt 2 || -z $2 || $2 == --* ]]; then
                printf '%s requires a path.\n%s\n' "$1" "$usage" >&2
                exit 2
            fi
            if [[ $1 == --bundle ]]; then
                bundle=$2
            else
                venv=$2
            fi
            shift 2
            ;;
        *)
            printf 'Unknown option: %s\n%s\n' "$1" "$usage" >&2
            exit 2
            ;;
    esac
done

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ $(git -C "$repo" branch --show-current) != main ]]; then
    printf 'The Prism checkout must be on main before updating.\n' >&2
    exit 1
fi

if [[ -n $bundle ]]; then
    bundle_dir=$(cd -- "$(dirname -- "$bundle")" && pwd -P)
    source_ref="$bundle_dir/$(basename -- "$bundle")"
    git -C "$repo" bundle verify "$source_ref"
else
    remote=$(git -C "$repo" config --get branch.main.remote || true)
    source_ref=${remote:-origin}
fi
if ! git -C "$repo" fetch --no-tags -- "$source_ref" refs/heads/main; then
    if [[ -z $bundle ]]; then
        printf 'Could not fetch main from %s. Check GitHub access or use --bundle.\n' \
            "$source_ref" >&2
    fi
    exit 1
fi

target=$(git -C "$repo" rev-parse FETCH_HEAD)
if ! git -C "$repo" merge-base --is-ancestor HEAD "$target"; then
    printf 'The fetched commit cannot fast-forward this checkout.\n' >&2
    exit 1
fi
git -C "$repo" merge --ff-only "$target"
bash "$repo/deploy/install.sh" "$venv"
printf 'Prism updated to %s. Restart the installed service when the printer is idle.\n' \
    "$(git -C "$repo" rev-parse --short HEAD)"
