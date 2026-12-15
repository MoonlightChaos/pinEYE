#!/bin/sh
# Start a repository-local PinEye workbench on Linux or macOS.
set -eu
root_dir=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
cd "$root_dir"
version=1.0.0
case "$#:${1:-}" in
    0:) mode=start ;;
    1:--check) mode=check ;;
    1:--help|1:-h) echo "Usage: ./start.sh [--check]"; exit 0 ;;
    *) echo "Usage: ./start.sh [--check]" >&2; exit 2 ;;
esac

env_python="$root_dir/.venv/bin/python"
if [ -x "$env_python" ] && ! [ -f "$root_dir/.venv/pyvenv.cfg" ]; then
    echo ".venv contains an interpreter without a virtual-environment configuration." >&2
    exit 2
fi
release="pineye-$version-py3-none-any.whl"
package=""
for candidate in "$root_dir/$release" "$root_dir/dist/$release"; do
    if [ -f "$candidate" ]; then package=$candidate; break; fi
done
if [ -z "$package" ] && [ -f "$root_dir/pyproject.toml" ]; then package=$root_dir; fi

check_installed='import sys, pineye, yaml; from importlib.metadata import version; sys.exit(not (sys.version_info >= (3, 10) and pineye.__version__ == version("pineye") == sys.argv[1]))'
if ! [ -x "$env_python" ] || ! "$env_python" -I -X utf8 -B -c "$check_installed" "$version" 2>/dev/null; then
    base_python=""
    for candidate in "$env_python" python3 python; do
        if "$candidate" -I -X utf8 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
            base_python=$candidate
            break
        fi
    done
    if [ -z "$base_python" ]; then echo "PinEye requires Python 3.10 or newer." >&2; exit 2; fi
    if [ -z "$package" ]; then echo "Missing $release or a PinEye source checkout." >&2; exit 2; fi
    if [ "$mode" = check ]; then
        module_path=$package
        if [ "$package" = "$root_dir" ]; then module_path="$root_dir/src"; fi
        echo "Checking the supplied release with $base_python (no install)."
        exec "$base_python" -I -X utf8 -B -c '
import sys, tempfile, zipfile
module_path = sys.argv[1]
if module_path.endswith(".whl"):
    staging = tempfile.TemporaryDirectory()
    with zipfile.ZipFile(module_path) as wheel:
        wheel.extractall(staging.name)
    module_path = staging.name
sys.path.insert(0, module_path)
try:
    import pineye, yaml
except ImportError as exc:
    sys.exit(f"Diagnostic dependency unavailable: {exc}. Run ./start.sh to install it locally.")
if pineye.__version__ != sys.argv[2]:
    sys.exit(f"Expected PinEye {sys.argv[2]}, found {pineye.__version__}.")
from pineye.cli import main
sys.exit(main(["doctor"]))' "$module_path" "$version"
    fi
    if ! [ -x "$env_python" ]; then
        "$base_python" -m venv "$root_dir/.venv"
    fi
    set -- --find-links "$root_dir"
    if [ -d "$root_dir/dist" ]; then set -- "$@" --find-links "$root_dir/dist"; fi
    "$env_python" -I -X utf8 -m pip install --disable-pip-version-check "$@" "$package"
    "$env_python" -I -X utf8 -c "$check_installed" "$version" || { echo "Installed PinEye version check failed." >&2; exit 2; }
fi

"$env_python" -I -X utf8 -B -m pineye doctor
if [ "$mode" = start ]; then exec "$env_python" -I -X utf8 -B -m pineye serve --open; fi
