#!/bin/bash
# Launch from Terminal with: bash run_macos.command [optional-source.csv]
set -euo pipefail

installer_file=""
finish() {
    launch_status=$?
    if [[ -n "$installer_file" ]]; then
        rm -f -- "$installer_file" || true
    fi
    if [[ "$launch_status" -ne 0 ]]; then
        printf '\nCould not start MCC Staging Workbench. See the error above.\n' >&2
        if [[ -t 0 ]]; then
            read -r -p "Press Return to close this window..." launch_ack || true
        fi
    fi
    exit "$launch_status"
}
trap finish EXIT

if [[ "$(uname -s)" != "Darwin" ]]; then
    printf 'This launcher is for macOS.\n' >&2
    exit 1
fi

# Resolve a relative CSV argument before switching to the project directory.
if [[ $# -gt 0 && "$1" != /* && "$1" != -* ]]; then
    set -- "$PWD/$1" "${@:2}"
fi
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd -- "$project_dir"
for required_file in main.py pyproject.toml uv.lock; do
    if [[ ! -f "$required_file" ]]; then
        printf 'Missing %s. Keep this launcher inside the complete project folder.\n' "$required_file" >&2
        exit 1
    fi
done

uv_bin="$(command -v uv || true)"
if [[ -z "$uv_bin" ]]; then
    # Finder may start Terminal without the PATH from the user's shell profile.
    for candidate in "${UV_INSTALL_DIR:-$HOME/.local/bin}/uv" \
        "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" \
        /opt/homebrew/bin/uv /usr/local/bin/uv; do
        if [[ -x "$candidate" ]]; then
            uv_bin="$candidate"
            break
        fi
    done
fi

if [[ -z "$uv_bin" ]]; then
    printf 'Installing uv from astral.sh...\n'
    installer_file="$(mktemp "${TMPDIR:-/tmp}/mcc-uv-installer.XXXXXX")"
    curl --fail --location --silent --show-error \
        https://astral.sh/uv/install.sh --output "$installer_file"
    env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 /bin/sh "$installer_file"
    uv_bin="$HOME/.local/bin/uv"
    if [[ ! -x "$uv_bin" ]]; then
        printf 'uv installation did not create the expected executable: %s\n' "$uv_bin" >&2
        exit 1
    fi
fi

printf 'Preparing Python and app dependencies, then starting MCC Staging Workbench...\n'
"$uv_bin" run --locked --no-dev python main.py "$@"
