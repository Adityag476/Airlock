#!/usr/bin/env bash
# Airlock — full demo story (certify -> with -> without -> false-positive -> tamper)
set -e
cd "$(dirname "$0")"
python3 -m airlock.cli demo "$@"
