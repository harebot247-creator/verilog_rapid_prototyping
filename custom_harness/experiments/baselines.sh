#!/usr/bin/env bash
# Claude Code, Qwen Code and Codex on the local model, on --slots reserved
# llama-server slots (see baselines.py). Runs alongside optimize.sh, which takes
# every slot left. Example:  custom_harness/experiments/baselines.sh --slots 6
set -euo pipefail
cd "$(dirname "$0")/../.."
# Low priority, like optimize.sh, so the desktop and the llama-server stay responsive.
exec nice -n 10 python3 custom_harness/experiments/baselines.py "$@"
