#!/usr/bin/env bash
# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
# Runs the TestKit functional tests in Docker (never on the host).
# Usage: docker/run-tests.sh <image> [gradle versions the TestKit builds run on, comma separated]
#   e.g. docker/run-tests.sh gradle:7.6.3-jdk17 current,8.5     docker/run-tests.sh gradle:7.6.3-jdk8 6.8.3,7.6.3
# The plugin itself is compiled with --release 8, so one artifact covers all of them.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="${1:?image}"; VERSIONS="${2:-current}"
VOL="lts-gradle-plugin-cache-$$"
docker volume create "$VOL" >/dev/null
trap 'docker volume rm -f "$VOL" >/dev/null 2>&1 || true' EXIT
# copy the sources into the container so the host tree stays free of build output
docker run --rm --memory=6g --cpus=4 -v "$HERE":/src:ro -v "$VOL":/home/gradle/.gradle -e GRADLE_USER_HOME=/home/gradle/.gradle \
  -u root "$IMAGE" bash -c 'rm -rf /w && mkdir /w && cp -r /src/. /w/ && cd /w && rm -rf build .gradle &&
  gradle --no-daemon --console=plain test -Dltsboot.test.gradleVersions='"$VERSIONS"' --rerun-tasks'
