#!/usr/bin/env bash
# Run the optimizer in its venv (see requirements.txt). NixOS: the PyPI wheels
# (numpy, torch) need libstdc++ from nix-ld; convert.py runs are launched
# without it, on the system python.
set -euo pipefail
cd "$(dirname "$0")/../.."
export LD_LIBRARY_PATH=${NIX_LD_LIBRARY_PATH:-/run/current-system/sw/share/nix-ld/lib}
# Low priority for the optimizer and everything it starts (runs, Vivado, xsim),
# and few threads for model fitting, so the desktop and the llama-server stay responsive.
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
exec nice -n 10 .venv-opt/bin/python custom_harness/experiments/optimize.py "$@"
