#!/usr/bin/env bash
# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
# Containerized runner. Usage: ./relocator.sh [-v hostdir:/containerdir]... [--network N] [--entrypoint E] <relocate|sign|bundle|central-upload|central-status|deploy|fetch> args...
# Mounts: this repo read-only at /opt/lts-relocator, $LTS_RELOCATOR_WORK (default: ./work) at /work.
# Paths in arguments must be container paths (e.g. /work/in, /work/out).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${LTS_RELOCATOR_WORK:-$HERE/work}"; mkdir -p "$WORK"
docker image inspect lts-relocator:local >/dev/null 2>&1 || docker build -q -t lts-relocator:local "$HERE/docker" >/dev/null
EXTRA=()
while [[ $# -gt 0 ]]; do
  case $1 in -v|--network|--entrypoint) EXTRA+=("$1" "$2"); shift 2;; *) break;; esac
done
exec docker run --rm --memory=512m --cpus=2 -v "$HERE":/opt/lts-relocator:ro -v "$WORK":/work \
  -e LTS_DEPLOY_USER -e LTS_DEPLOY_PASSWORD -e LTS_CENTRAL_USER -e LTS_CENTRAL_TOKEN ${EXTRA[@]+"${EXTRA[@]}"} lts-relocator:local "$@"
